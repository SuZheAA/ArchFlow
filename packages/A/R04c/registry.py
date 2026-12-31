"""只接受后台独立台账和 R04a/b 的原件。浏览器不能提交核验状态。"""
import json
import os
from pathlib import Path

from packages.A.R02b.compiler import clean, digest, validate
from packages.A.R16b.projects import ProjectError, timestamp
from packages.A.R16c.archive import Archive, check_rights, read_scope
from packages.A.R16e.jobs import Jobs, uid
from packages.B.R04a import common, rhino
from packages.B.R04b import sketchup

MIGRATIONS = Path(__file__).resolve().parent / "migrations"
ADAPTERS = {"rhino": rhino.adapt, "sketchup": sketchup.adapt}


def _view_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("视图登记存在重复字段")
    return fields


def _registration_error(view):
    """写入和重开沿用同一组业务前提，通用视图契约还允许未完成的导出。"""
    verification = view["verification"]
    ref = verification["registration_ref"]
    if verification["status"] != "verified" or not isinstance(ref, str) or not clean(ref):
        return "APPROVAL_MISSING"
    if view["variant_id"] is not None or view["view_type"] == "unknown":
        return "REF_MISSING"
    return None


class AssetDigestMismatch(ProjectError):
    """仅标识归档层读取的具体资产，区别于视图登记或配置摘要错误。"""
    def __init__(self, aid):
        super().__init__("DIGEST_MISMATCH")
        self.asset_id = aid


class SourceArchive(Archive):
    def _get(self, db, pid, aid):
        row = super()._get(db, pid, aid)
        # 资产契约分别校验角色和来源，读取时还必须校验两者的对应关系。
        origins = {"original": "upload", "normalized": "derived", "output": "run_output"}
        if row["role"] in origins and row["origin"]["type"] != origins[row["role"]]:
            raise ProjectError("SOURCE_MISMATCH")
        return row

    def view(self, pid, vid):
        read_scope(self.ws, pid, "files")
        with self.ws.store.engine.connect() as db:
            return self._view(db, pid, vid)

    @staticmethod
    def _view(db, pid, vid):
        row = db.exec_driver_sql(
            "SELECT record,sha256 FROM source_views WHERE project_id=? AND view_id=?",
            (pid, vid)).first()
        if not row:
            raise ProjectError("REF_MISSING")
        try:
            # 保留原始登记的文本类型，避免解析时只留下同名字段的最后一个值。
            if type(row[0]) is not str:
                raise ValueError("视图登记必须是文本")
            record = json.loads(row[0], object_pairs_hook=_view_fields)
            if (digest(record) != row[1] or record["project_id"] != pid
                    or record["source_view_id"] != vid):
                raise ProjectError("DIGEST_MISMATCH")
            validate(record, "source_view")
        except (KeyError, ValueError, TypeError, RecursionError) as exc:
            raise ProjectError("STATE_INCONSISTENT") from exc
        if _registration_error(record):
            raise ProjectError("STATE_INCONSISTENT")
        return record

    @staticmethod
    def _check_receipts(attempts):
        """同次重送只留痕，不能把同一回执归给不同尝试。"""
        seen = set()
        for number, attempt in enumerate(attempts, 1):
            # 胜出前只能有失败的尝试。已有回执本身不能证明该尝试已失败。
            if number < len(attempts) and attempt["status"] != "failed":
                raise ProjectError("STATE_INCONSISTENT")
            current = {attempt["receipt_id"], *attempt["late_receipt_ids"]}
            if any(not receipt or not receipt.strip() for receipt in current) or seen & current:
                raise ProjectError("STATE_INCONSISTENT")
            seen.update(current)

    @staticmethod
    def _check_output_types(asset):
        # 字典相等仍可能把小数或布尔值认作整数。任务副本和归档登记分别检查。
        size = asset["pixel_size"]
        values = (asset["origin"]["attempt_no"], asset["byte_length"], size["width"], size["height"])
        if any(type(value) is not int or value <= 0 for value in values):
            raise ProjectError("SOURCE_MISMATCH")
        orientation = asset.get("exif_orientation")
        if orientation is not None and type(orientation) is not int:
            raise ProjectError("SOURCE_MISMATCH")

    @staticmethod
    def _winner(pid, output, item):
        """仅接受本地模拟图生图的有效胜出结果。迟到回执不改变胜出身份。"""
        try:
            run, result = item["run"], item["result"]
            validate(run, "run")
            validate(result, "result")
            SourceArchive._check_receipts(run["attempts"])
            SourceArchive._check_output_types(output)
            SourceArchive._check_output_types(item["output"])
            origin = output["origin"]
            number = run["effective_attempt_no"]
            attempt = run["attempts"][-1]
            if (item["mode"] != "simulated" or run["request"]["task"] != "image_to_image"
                    or run["project_id"] != pid or run["run_id"] != origin["run_id"]
                    or run["status"] != "succeeded" or attempt["status"] != "succeeded"
                    or type(number) is not int or number != len(run["attempts"])
                    or number != attempt["attempt_no"] or number != origin["attempt_no"]
                    or result["status"] != "valid" or result["simulated"] is not True
                    or result["project_id"] != pid or result["run_id"] != run["run_id"]
                    or type(result["attempt_no"]) is not int or result["attempt_no"] != number
                    or result["asset_id"] != output["asset_id"] or item["output"] != output):
                raise ProjectError("SOURCE_MISMATCH")
            return run["request_sha256"], attempt["attempt_id"], attempt["receipt_id"], result
        except (KeyError, ValueError, TypeError, IndexError, RecursionError) as exc:
            raise ProjectError("STATE_INCONSISTENT") from exc

    def register(self, pid, aid, host, description, registration, anchors):
        if host not in ADAPTERS or not registration:
            raise ProjectError("APPROVAL_MISSING")
        image, raw = self.read(pid, aid)
        if image["role"] != "original":
            raise ProjectError("SOURCE_MISMATCH")
        ids = dict(source_view_id=uid("viw"), normalized_asset_id=uid("ast"), created_at=timestamp())
        try:
            adapted = ADAPTERS[host](image, raw, description, registration, anchors, ids,
                                      dict(width=1024, height=1024))
        except common.Refused as error:
            raise ProjectError(error.error["code"]) from error
        view = adapted["source_view"]
        if adapted["errors"]:
            raise ProjectError(adapted["errors"][0]["code"])
        if adapted["pending"]:
            raise ProjectError("APPROVAL_MISSING")
        error = _registration_error(view)
        if error:
            raise ProjectError(error)
        derived = adapted["normalized_asset"]
        dst = self.ws.scope(pid, "files") / derived["asset_id"]
        created = False
        try:
            with self.ws.store.engine.begin() as db:
                db.exec_driver_sql("BEGIN IMMEDIATE")
                self.ws.scope(pid, "files")
                current = self._get(db, pid, aid)
                check_rights(current["rights"])
                if digest(current) != digest(image):
                    raise ProjectError("VERSION_STALE")
                with dst.open("xb") as f:
                    created = True
                    f.write(adapted["normalized_png"])
                    f.flush()
                    os.fsync(f.fileno())
                db.exec_driver_sql("INSERT INTO assets(project_id,asset_id,record) VALUES(?,?,?)",
                                   (pid, derived["asset_id"], json.dumps(derived)))
                db.exec_driver_sql("INSERT INTO source_views VALUES(?,?,?,?)",
                                   (pid, view["source_view_id"], json.dumps(view), digest(view)))
                # 归一图刷盘和视图登记期间，使用期可能届满。仍在同一写锁内。
                check_rights(current["rights"])
                check_rights(derived["rights"])
        except Exception:
            if created:
                dst.unlink(missing_ok=True)
            raise
        return view

    def read(self, pid, aid):
        try:
            row, data = super().read(pid, aid)
        except ProjectError as exc:
            if str(exc) == "DIGEST_MISMATCH":
                raise AssetDigestMismatch(aid) from exc
            raise
        if row["role"] == "original":
            return row, data
        winner = view = None
        if row["role"] == "output":
            item = Jobs(self.ws).read(pid, row["origin"]["run_id"])
            winner = self._winner(pid, row, item)
            request = item["run"]["request"]
            view = self.view(pid, request["source_view_id"])
            if (_registration_error(view)
                    or view["normalization"]["asset_id"] != request["input_asset_id"]):
                raise ProjectError("SOURCE_MISMATCH")
            row_norm, _ = super().read(pid, request["input_asset_id"])
            if (row_norm["role"] != "normalized"
                    or row_norm["origin"]["parent_asset_id"] != view["asset_id"]):
                raise ProjectError("SOURCE_MISMATCH")
        else:
            row_norm = row
        if row_norm["role"] != "normalized":
            raise ProjectError("SOURCE_MISMATCH")
        original, _ = super().read(pid, row_norm["origin"]["parent_asset_id"])
        if original["role"] != "original":
            raise ProjectError("SOURCE_MISMATCH")
        chain = [original, row_norm]
        if row["role"] == "output":
            if original["sha256"] != view["verification"]["registered_sha256"]:
                raise ProjectError("DIGEST_MISMATCH")
            chain.append(row)
        self._confirm_chain(pid, chain, view, winner)
        return row, data

    def _confirm_chain(self, pid, chain, view, winner):
        """读父图期间，先前已读的标准图或输出可能被撤权。用同一快照检查整条链。"""
        read_scope(self.ws, pid, "files")
        with self.ws.store.engine.connect() as db:
            # SQLite 默认不会为 SELECT 自动发 BEGIN。只在最后读登记时持有快照。
            db.exec_driver_sql("BEGIN")
            current = [self._get(db, pid, item["asset_id"]) for item in chain]
            if winner is not None:
                output = chain[-1]
                rid = output["origin"]["run_id"]
                latest = Jobs(self.ws)._get(db, pid, rid)
                if (self._winner(pid, output, latest) != winner
                        or self._view(db, pid, view["source_view_id"]) != view):
                    raise ProjectError("VERSION_STALE")
        for item in current:
            check_rights(item["rights"])
        if winner is not None:
            self._check_output_types(current[-1])
        if current != chain:
            raise ProjectError("VERSION_STALE")
