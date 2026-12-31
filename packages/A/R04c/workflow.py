"""本地离线图生图模拟，固定配置重放，禁止模型和外部访问。"""
from contextlib import contextmanager
from io import BytesIO
import json

from PIL import Image, ImageDraw, ImageOps

from packages.A.R02b.compiler import digest, validate
from packages.A.R16b.projects import ProjectError
from packages.A.R16c.archive import MIGRATIONS as FILES, check_rights
from packages.A.R16e.jobs import Jobs, failure, uid, MIGRATIONS as RUNS
from packages.A.R16f.adapters import LINE, profile
from packages.A.R16g.templates import Templates, MIGRATIONS as BRIEFS
from packages.A.R17a.configuration import Configurations, inspect_source
from .registry import AssetDigestMismatch, SourceArchive, MIGRATIONS as VIEWS

MIGRATIONS = [FILES, RUNS, BRIEFS, VIEWS]
CID = "cap_localimage01"


def capability():
    cap = profile(LINE)
    cap.update(capability_id=CID, tasks=["image_to_image"],
               adapter=dict(name="image-proof", version="1.0"),
               model=dict(model_id="simulation-image", revision=None),
               evidence=dict(level="documented", ref="R04c 离线像素模拟",
                             checked_at="2026-12-26T14:00:00Z"))
    cap["fields"] = [f for f in cap["fields"] if f["name"] == "seed"]
    validate(cap, "capability")
    return cap


class ImageConfigurations(Configurations):
    def build(self, pid, brief_id, version, capability_id, options, view_id=None):
        if (capability_id != CID or not view_id or type(version) is not int
                or not 1 <= version < 2**53 or type(options) is not dict or set(options) != {"seed"}
                or type(options["seed"]) is not int or not 0 <= options["seed"] < 2**32):
            raise ProjectError("PARAMETER_INVALID")
        snap = self.templates.load(pid, brief_id, version, CID)
        cap = capability()
        if snap["versions"]["capability"] != [CID, digest(cap)] or snap["prompt"]["negative"] is not None:
            raise ProjectError("VERSION_STALE")
        view = self.registry(pid, view_id)
        source = inspect_source(self.archive, pid, view, snap["brief"])
        # 配置读取器可以保留旧登记。核实图像后，再从当前项目读回完整视图。
        if digest(self.archive.view(pid, view_id)) != digest(source["view"]):
            raise ProjectError("SOURCE_MISMATCH")
        request = dict(task="image_to_image", capability_id=CID, source_view_id=view_id,
                       input_asset_id=view["normalization"]["asset_id"], parent_result_id=None,
                       controls=[], prompt=snap["prompt"],
                       brief=dict(design_brief_id=brief_id, version=version),
                       settings=[dict(name="seed", value=options["seed"], source="explicit")])
        return dict(project_id=pid, capability=cap, request=request,
                    template_sha256=snap["snapshot_sha256"], reference=source,
                    mode="simulated", schema_version=1)


def simulate(raw, request):
    """把标准图映射为双色校样并打模拟标记，不解释提示的语义。"""
    key = digest(request)
    with Image.open(BytesIO(raw), formats=["PNG"]) as src:
        if src.size != (1024, 1024):
            raise ProjectError("TRANSFORM_INVALID")
        image = ImageOps.colorize(src.convert("L"), "#" + key[:6], "#f7efdf")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 395, 44), fill="#ffffff")
    draw.text((10, 7), "SIMULATION / IMAGE PROOF", fill="#172932", font_size=23)
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _check_binding(run, request):
    """规范摘要不能区分整数和等值小数。分别核对任务与配置中的离散参数。"""
    try:
        for source in (request, run["request"]):
            version = source["brief"]["version"]
            settings = source["settings"]
            if (type(version) is not int or not 1 <= version < 2**53
                    or type(settings) is not list or len(settings) != 1
                    or settings[0]["name"] != "seed" or settings[0]["source"] != "explicit"
                    or type(settings[0]["value"]) is not int or not 0 <= settings[0]["value"] < 2**32):
                raise ProjectError("SOURCE_MISMATCH")
        if run["request_sha256"] != digest(request):
            raise ProjectError("SOURCE_MISMATCH")
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise ProjectError("STATE_INCONSISTENT") from exc


class _BoundJobs(Jobs):
    """每次写入持有 SQLite 写锁后再复核授权。禁止借旧任务重试不同的配置。"""
    def __init__(self, configs, key, request):
        super().__init__(configs.archive.ws, simulated=[capability()])
        self.configs, self.key, self.request = configs, key, request

    @contextmanager
    def transaction(self, pid):
        with super().transaction(pid) as db:
            item = self.configs.load(pid, self.key)
            if digest(item["request"]) != digest(self.request):
                raise ProjectError("VERSION_STALE")
            yield db
            # 配置文件独立于数据库。提交前重新核对，失败时沿用父事务回滚。
            self.configs._stored(pid, self.key)
            # BEGIN IMMEDIATE 阻止其他写入，但处理回执和落盘时使用期仍可能结束。
            # 在父事务提交前复核两份授权，异常沿用其回滚和未提交文件清理。
            archive = self.configs.archive
            normalized = archive._get(db, pid, self.request["input_asset_id"])
            original = archive._get(db, pid, normalized["origin"]["parent_asset_id"])
            check_rights(original["rights"])
            check_rights(normalized["rights"])

    def _get(self, db, pid, rid):
        item = super()._get(db, pid, rid)
        _check_binding(item["run"], self.request)
        return item

    def _writable(self, item):
        # 同一幂等键的重交不经过 _get，也必须在写锁内复核。
        _check_binding(item["run"], self.request)
        super()._writable(item)

    def _store_output(self, db, run, png):
        row, result = super()._store_output(db, run, png)
        source = self.configs.archive._get(db, run["project_id"], self.request["input_asset_id"])
        if row["pixel_size"] != source["pixel_size"]:
            raise ProjectError("TRANSFORM_INVALID")
        row["rights"] = dict(source["rights"], external_processing="denied")
        validate(row, "asset")
        db.exec_driver_sql("UPDATE assets SET record=? WHERE project_id=? AND asset_id=?",
                           (json.dumps(row), row["project_id"], row["asset_id"]))
        return row, result


def _closing_capability(flow, config):
    """只给失败回执使用。无论是否换号，都要核对原配置和原模板。"""
    current = capability()
    q = config["request"]
    cid = q["capability_id"]
    # 编号相同也不能跳过声明、模板和提示复核。这里只加载原模板，不读取图片。
    expected = dict(current, capability_id=cid)
    if (config["mode"] != "simulated" or q["task"] != "image_to_image"
            or digest(config["capability"]) != digest(expected)):
        raise ProjectError("SOURCE_MISMATCH")
    ref = q["brief"]
    snap = flow.templates.load(config["project_id"], ref["design_brief_id"], ref["version"], cid)
    if (snap["versions"]["capability"] != [cid, digest(expected)]
            or snap["snapshot_sha256"] != config["template_sha256"] or snap["prompt"] != q["prompt"]):
        raise ProjectError("VERSION_STALE")
    return expected


class Workflow:
    """独立模拟项目库。使用调用方明确选定的提示版本和已登记视图。"""
    def __init__(self, workspace):
        self.archive = SourceArchive(workspace)
        self.templates = Templates(workspace, [capability()])
        self.configs = ImageConfigurations(self.archive, self.templates, self.archive.view)

    def configure(self, pid, bid, version, vid, seed):
        return self.configs.save(pid, bid, version, CID, {"seed": seed}, vid)

    def _bound(self, pid, key):
        request = self.configs.load(pid, key)["request"]
        return _BoundJobs(self.configs, key, request)

    def submit(self, pid, key, idem):
        if not isinstance(idem, str) or not idem.strip():
            raise ProjectError("PARAMETER_INVALID")
        jobs = self._bound(pid, key)
        return jobs.submit(pid, idem, jobs.request)

    def retry(self, pid, key, rid, expected):
        if type(expected) is not int or expected < 1:
            raise ProjectError("PARAMETER_INVALID")
        return self._bound(pid, key).retry(pid, rid, expected)

    def execute(self, pid, key, rid, number):
        self.archive.ws.store.require_write()
        # 先绑定已存请求和尝试，错误调用不得把别人的任务标成失败。
        config = self.configs._stored(pid, key)
        request = config["request"]
        jobs = _BoundJobs(self.configs, key, request)
        run = jobs.read(pid, rid)["run"]
        if type(number) is not int or run["status"] != "running" or len(run["attempts"]) != number:
            raise ProjectError("STATE_INCONSISTENT")
        stage = "load"
        try:
            if request["capability_id"] != CID:
                raise ProjectError("VERSION_STALE")
            self.configs.load(pid, key)
            _, data = self.archive.read(pid, request["input_asset_id"])
            stage = "inference"
            png = simulate(data, request)
            stage = "decode"
            with Image.open(BytesIO(png), formats=["PNG"]) as result:
                if result.size != (1024, 1024) or result.is_animated:
                    raise ProjectError("TRANSFORM_INVALID")
                result.load()
            stage = "store"
            seed = request["settings"][0]["value"]
            return jobs.receive(pid, rid, number, uid("receipt"), png=png,
                                settings=[dict(name="seed", value=seed, known=True)])
        except Exception as exc:
            # 已核实归属与当前尝试。插件可抛出任意普通异常，回执只写固定错误码和阶段。
            # 不拦截进程退出、键盘中断等 BaseException。
            # 不再读取输入或写结果。独立事务仍核对项目、尝试号及迟到回执。
            error = _failure(exc, stage)
            if (stage in ("load", "store") and isinstance(exc, AssetDigestMismatch)
                    and exc.asset_id == request["input_asset_id"]):
                # 只允许请求新的尝试。retry 在写锁内按原配置重新核查文件与授权。
                error["retryable"] = True
                error["message"] = "标准图无法核验，请恢复与登记摘要一致的文件后再重试"
            class Failed(Jobs):
                def _writable(ledger, item):
                    _check_binding(item["run"], request)
                    cap = _closing_capability(self, config)
                    Jobs(ledger.ws, simulated=[cap])._writable(item)

            failed = Failed(self.archive.ws).receive(pid, rid, number, uid("receipt"), error=error)
            if isinstance(exc, ProjectError) and str(exc) != "TRANSFORM_INVALID":
                raise
            return failed


def _failure(exc, stage):
    reasons = {
        "AUTH_DENIED": "输入授权失效",
        "DIGEST_MISMATCH": "文件或登记摘要不一致",
        "REF_MISSING": "引用缺失",
        "VERSION_STALE": "绑定版本已变更",
        "SOURCE_MISMATCH": "来源不一致",
        "TRANSFORM_INVALID": "图像尺寸或帧数无效",
    }
    if isinstance(exc, MemoryError):
        error = failure("OUT_OF_MEMORY", "本机模拟内存不足")
    elif isinstance(exc, Image.DecompressionBombError):
        error = failure("TRANSFORM_INVALID", "图像解码超出安全上限")
    elif isinstance(exc, ProjectError) and str(exc) in reasons:
        error = failure(str(exc), reasons[str(exc)])
        error["retryable"] = str(exc) == "TRANSFORM_INVALID"
    elif stage == "store":
        error = failure("STORAGE_FAILED", "模拟结果写入失败")
    elif stage == "decode":
        error = failure("ASSET_CORRUPT", "模拟输出无法解码")
    elif stage == "load":
        error = failure("ASSET_CORRUPT", "无法读取已登记的输入")
    else:
        error = failure("INTERRUPTED", "本机模拟计算中断")
    error["stage"] = stage
    return error
