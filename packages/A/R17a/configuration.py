"""只读配置与来源复查。此处没有宿主启动、模型调用或上传入口。"""
from copy import deepcopy
from hashlib import sha256
import json
from math import hypot, isfinite
import os
import re
from secrets import token_hex

import rfc8785
from jsonschema import Draft202012Validator

from packages.A.R02b.compiler import REGISTRY, SCHEMAS, clean, digest, validate
from packages.A.R16b.projects import ProjectError
from packages.A.R16c.archive import check_rights, read_scope
from packages.A.R16f.adapters import prepare, profile


def _current_sources(archive, pid, view, *, active):
    """只读一个短快照，避免读文件、重建配置期间持有数据库事务。"""
    ws = archive.ws
    with ws.store.engine.connect() as db:
        # SQLite 默认不会为 SELECT 自动开始事务。归属及两份登记须在同一快照核对。
        db.exec_driver_sql("BEGIN")
        return _sources_in(db, archive, pid, view, active=active)


def _sources_in(db, archive, pid, view, *, active):
    project = archive.ws._row(db, pid)
    if active and project["status"] != "active":
        raise ProjectError("PROJECT_ARCHIVED")
    if view is None:
        return None
    original = archive._get(db, pid, view["asset_id"])
    normalized = archive._get(db, pid, view["normalization"]["asset_id"])
    check_rights(original["rights"])
    check_rights(normalized["rights"])
    return original, normalized


def _check_camera(view, error):
    camera = view["camera"]
    if not camera or view["projection"] not in ("orthographic", "perspective"):
        raise ProjectError(error)

    def scaled(vector):
        # 先按最大分量缩放，避免求叉积时因单位过大或过小丢失方向。
        scale = max(map(abs, vector))
        if not scale or not isfinite(scale):
            raise ProjectError(error)
        return [x / scale for x in vector]

    direction = scaled([b - a for a, b in zip(camera["position"], camera["target"], strict=True)])
    up = scaled(camera["up"])
    normal = [direction[i-2] * up[i-1] - direction[i-1] * up[i-2] for i in range(3)]
    if hypot(*normal) <= 1e-9 * hypot(*direction) * hypot(*up):
        raise ProjectError(error)


def _check_transform(view, original_size, orientation, error):
    """裁切采用 EXIF 转正后的坐标。只用快照字段，保存和历史查询共用规则。"""
    norm = view["normalization"]
    crop, size, offset = norm["crop"], norm["scaled_size"], norm["offset"]
    w, h = original_size["width"], original_size["height"]
    if (orientation or 1) >= 5:
        w, h = h, w
    sx, sy = size["width"] / crop["width"], size["height"] / crop["height"]
    if (crop["x"] + crop["width"] > w or crop["y"] + crop["height"] > h
            or offset["x"] + size["width"] > norm["target_size"]["width"]
            or offset["y"] + size["height"] > norm["target_size"]["height"]
            or abs(sx - sy) * min(crop["width"], crop["height"]) > 1):
        raise ProjectError(error)
    points, mapped = set(), set()
    for anchor in view["anchors"]:
        x, y = anchor["source"]
        u, v = anchor["normalized"]
        dx, dy = x - crop["x"], y - crop["y"]
        if not (0 <= dx <= crop["width"] and 0 <= dy <= crop["height"]
                and offset["x"] <= u <= offset["x"] + size["width"]
                and offset["y"] <= v <= offset["y"] + size["height"]
                and abs(dx * sx + offset["x"] - u) <= 1
                and abs(dy * sy + offset["y"] - v) <= 1):
            raise ProjectError(error)
        points.add((x, y))
        mapped.add((u, v))
    # 容差只用于比较投影误差，不能让定位点落入留边或使四点退化。
    for positions in (points, mapped):
        if len(positions) < 4 or min(len(set(axis)) for axis in zip(*positions)) < 2:
            raise ProjectError(error)


def _verified(proof):
    ref = proof["registration_ref"]
    return proof["status"] == "verified" and isinstance(ref, str) and bool(clean(ref))


def inspect_source(archive, pid, registered, brief):
    """registered 必须来自独立登记索引，不能由浏览器提供或自行升级核验状态。"""
    live = registered
    registered = deepcopy(live)
    validate(registered, "source_view")
    if registered["project_id"] != pid or brief["project_id"] != pid:
        raise ProjectError("PROJECT_MISMATCH")
    auth = registered["verification"]
    if not _verified(auth):
        raise ProjectError("APPROVAL_MISSING")
    if registered["host"]["kind"] not in ("rhino", "sketchup"):
        raise ProjectError("HOST_MISSING")
    if (brief["source_view_id"] not in (None, registered["source_view_id"])
            or brief["view"] != registered["view_type"]
            or brief["projection"] != registered["projection"]):
        raise ProjectError("SOURCE_MISMATCH")
    image, data = archive.read(pid, registered["asset_id"])
    if (image["role"] != "original" or image["project_id"] != pid
            or image["asset_id"] != registered["asset_id"]):
        raise ProjectError("SOURCE_MISMATCH")
    if sha256(data).hexdigest() != image["sha256"] or image["sha256"] != auth["registered_sha256"]:
        raise ProjectError("DIGEST_MISMATCH")
    _check_camera(registered, "PARAMETER_INVALID")
    norm = registered["normalization"]
    target, _ = archive.read(pid, norm["asset_id"])
    if (target["role"] != "normalized" or target["origin"].get("parent_asset_id") != image["asset_id"]
            or target["pixel_size"] != norm["target_size"] or (target["exif_orientation"] or 1) != 1):
        raise ProjectError("TRANSFORM_INVALID")
    _check_transform(registered, image["pixel_size"], image["exif_orientation"], "TRANSFORM_INVALID")
    # 归档项目允许复核已有来源，但文件读取期间被撤销或换版的登记不得返回。
    if _current_sources(archive, pid, registered, active=False) != (image, target):
        raise ProjectError("VERSION_STALE")
    _same_view(registered, live)
    return dict(view=registered, original_sha256=image["sha256"],
                original_size=image["pixel_size"], orientation=image["exif_orientation"],
                normalized_sha256=target["sha256"], normalization_checked=True, executable=False)


def _same_view(expected, current):
    try:
        if digest(current) != digest(expected):
            raise ProjectError("VERSION_STALE")
    except (ValueError, TypeError, OverflowError, RecursionError, rfc8785.CanonicalizationError) as exc:
        raise ProjectError("PARAMETER_INVALID") from exc


_REQUEST = Draft202012Validator(
    {"$ref": SCHEMAS["run"]["$id"] + "#/properties/request"}, registry=REGISTRY,
)


_ORIGINAL_SIZE = Draft202012Validator(
    {"$ref": SCHEMAS["asset"]["$id"] + "#/properties/pixel_size"}, registry=REGISTRY,
)


def _check_stored_reference(ref, pid):
    """只比较同一快照内的原图、归一图与登记，不访问当前素材或重做授权。"""
    view = ref["view"]
    validate(view, "source_view")
    size, orientation = ref["original_size"], ref["orientation"]
    if (view["host"]["kind"] not in ("rhino", "sketchup") or not _verified(view["verification"])
            or view["project_id"] != pid or ref["normalization_checked"] is not True
            or ref["executable"] is not False or not _ORIGINAL_SIZE.is_valid(size)
            or (orientation is not None and (type(orientation) is not int or not 1 <= orientation <= 8))
            or not re.fullmatch("[a-f0-9]{64}", ref["normalized_sha256"])
            or not re.fullmatch("[a-f0-9]{64}", ref["original_sha256"])
            or ref["original_sha256"] != view["verification"]["registered_sha256"]):
        raise ProjectError("STATE_INCONSISTENT")
    _check_camera(view, "STATE_INCONSISTENT")
    _check_transform(view, size, orientation, "STATE_INCONSISTENT")


def _decode_snapshot(raw):
    """历史与中断恢复也要检查存储格式，不能依赖执行前才发生的重建。"""
    try:
        item = json.loads(raw)
        # 保存只产生规范字节。重复键即使被解析器合并，也无法还原为原字节。
        if (rfc8785.dumps(item) != raw or not isinstance(item, dict)
                or type(item["schema_version"]) is not int or item["schema_version"] != 1
                or item["mode"] != "simulated" or not isinstance(item["project_id"], str)
                or not re.fullmatch("[a-f0-9]{64}", item["template_sha256"])):
            raise ProjectError("STATE_INCONSISTENT")
        cap, req = item["capability"], item["request"]
        validate(cap, "capability")
        if (not _REQUEST.is_valid(req) or not req["brief"]
                or req["capability_id"] != cap["capability_id"] or cap["mode"] != item["mode"]):
            raise ProjectError("STATE_INCONSISTENT")
        ref = item["reference"]
        if ref is not None:
            _check_stored_reference(ref, item["project_id"])
        if req["task"] == "image_to_image":
            # 中断确认只读快照，不能依赖下一次 load 才核对请求与来源。
            if (ref is None or req["source_view_id"] != ref["view"]["source_view_id"]
                    or req["input_asset_id"] != ref["view"]["normalization"]["asset_id"]):
                raise ProjectError("STATE_INCONSISTENT")
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError,
            rfc8785.CanonicalizationError) as exc:
        raise ProjectError("STATE_INCONSISTENT") from exc
    return item


class Configurations:
    """以内容摘要寻址，保留提示、显式参数、默认参数和可选设计参考。"""
    def __init__(self, archive, templates, registry=None):
        self.archive = archive
        self.templates = templates
        self.registry = registry

    def _recheck_view(self, pid, view):
        if self.registry is None:
            raise ProjectError("APPROVAL_MISSING")
        current = self.registry(pid, view["source_view_id"])
        if not current:
            raise ProjectError("REF_MISSING")
        _same_view(view, current)

    def build(self, pid, brief_id, version, capability_id, options, view_id=None):
        if (type(version) is not int or not 1 <= version <= 2**53 - 1
                or not isinstance(options, dict)
                or not all(isinstance(k, str) and k.strip() for k in options)):
            raise ProjectError("PARAMETER_INVALID")
        snap = self.templates.load(pid, brief_id, version, capability_id)
        cap = profile(capability_id)
        request = prepare(capability_id, snap, options)
        reference = None
        if view_id is not None:
            if self.registry is None:
                raise ProjectError("APPROVAL_MISSING")
            registered = self.registry(pid, view_id)
            if not registered or registered.get("source_view_id") != view_id:
                raise ProjectError("REF_MISSING")
            reference = inspect_source(self.archive, pid, registered, snap["brief"])
            self._recheck_view(pid, reference["view"])
        return dict(project_id=pid, capability=cap, request=request,
                    template_sha256=snap["snapshot_sha256"], reference=reference,
                    mode="simulated", schema_version=1)

    def save(self, pid, *args, **kwargs):
        item = self.build(pid, *args, **kwargs)
        key = digest(item)
        folder = self.archive.ws.scope(pid, "tasks")
        final = folder / (key + ".json")
        tmp = folder / (token_hex(16) + ".pending")
        view = item["reference"]["view"] if item["reference"] else None
        before = _current_sources(self.archive, pid, view, active=True)
        with tmp.open("xb") as f:
            try:
                f.write(rfc8785.dumps(item))
                f.flush()
                os.fsync(f.fileno())
            except BaseException:
                f.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            # 在写锁外重新读取素材并核对配置，不让大文件读取阻塞其他写入。
            self._replay(pid, key, item, published=False)
            with self.archive.ws.store.engine.begin() as db:
                db.exec_driver_sql("BEGIN IMMEDIATE")
                current = _sources_in(db, self.archive, pid, view, active=True)
                if current != before:
                    raise ProjectError("VERSION_STALE")
                try:
                    os.link(tmp, final)
                except FileExistsError:
                    created = False
                else:
                    created = True
                try:
                    self._stored(pid, key)
                    # 链接和校验过程中仍可能自然到期。写锁保持两条登记不变。
                    for asset in current or ():
                        check_rights(asset["rights"])
                except BaseException:
                    # 仅撤回自己创建且仍指向本次临时文件的链接。
                    if created and final.exists() and os.path.samestat(tmp.lstat(), final.lstat()):
                        final.unlink()
                    raise
        finally:
            tmp.unlink(missing_ok=True)
        return key

    def _stored(self, pid, key):
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
            raise ProjectError("REF_MISSING")
        path = read_scope(self.archive.ws, pid, "tasks") / (key + ".json")
        if not path.is_file() or path.is_symlink() or path.resolve() != path:
            raise ProjectError("REF_MISSING")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != key:
            raise ProjectError("DIGEST_MISMATCH")
        item = _decode_snapshot(raw)
        if item["project_id"] != pid:
            raise ProjectError("PROJECT_MISMATCH")
        return item

    def history(self, pid, key):
        """仅显示原记录。不给出源图或可执行请求，也不代替 load 的当前资格复核。"""
        item = self._stored(pid, key)
        request = item["request"]
        return dict(mode=item["mode"], executable=False, brief=request["brief"],
                    prompt=request["prompt"], settings=request["settings"],
                    adapter=item["capability"]["adapter"], capability_id=request["capability_id"])

    def load(self, pid, key):
        if self.archive.ws.open(pid)["status"] != "active":
            raise ProjectError("PROJECT_ARCHIVED")
        # _stored 通过 read_scope 复核项目归属与任务目录。回放无需申请写目录。
        return self._replay(pid, key, self._stored(pid, key), published=True)

    def _replay(self, pid, key, item, *, published):
        req = item["request"]
        brief = req["brief"]
        view = item["reference"]["view"] if item["reference"] else None
        view_id = view["source_view_id"] if view else None
        before = _current_sources(self.archive, pid, view, active=True)
        options = {s["name"]: s["value"] for s in req["settings"] if s["source"] == "explicit"}
        rebuilt = self.build(pid, brief["design_brief_id"], brief["version"],
                             req["capability_id"], options, view_id)
        if digest(rebuilt) != key:
            raise ProjectError("VERSION_STALE")
        if view is not None:
            self._recheck_view(pid, view)
        # 重建可能耗时。回放已有配置时再次读盘，随后复核来源授权。
        # 首次保存尚未建立最终链接，由 save 在写锁内读回。
        if published:
            self._stored(pid, key)
        if _current_sources(self.archive, pid, view, active=True) != before:
            raise ProjectError("VERSION_STALE")
        return item
