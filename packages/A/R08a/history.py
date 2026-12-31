"""同项目的设计决策树。父版是设计依据，不能替代运行时的真实模型输入。"""
from datetime import datetime
import json
from pathlib import Path
import re
from unicodedata import category, normalize

from packages.A.R02b.compiler import digest
from packages.A.R04c.workflow import MIGRATIONS as WORKFLOW
from packages.A.R16b.projects import ProjectError, timestamp
from packages.A.R16c.archive import check_rights, read_scope
from packages.A.R16e.jobs import Jobs

MIGRATIONS = [*WORKFLOW, Path(__file__).resolve().parent / "migrations"]


def _text(value):
    if not isinstance(value, str):
        raise ProjectError("PARAMETER_INVALID")
    text = normalize("NFC", value.strip())
    if not 1 <= len(text) <= 1000 or any(category(c) in {"Cc", "Cs", "Cf"} for c in text):
        raise ProjectError("PARAMETER_INVALID")
    return text


def _time_columns(db):
    """只有明确的 0006 旧库使用无时间的兼容路径，不自动迁移。"""
    columns = {row[1] for row in db.exec_driver_sql("PRAGMA table_info(iterations)")}
    stamps = {"recorded_at", "recorded_sha256"}
    if stamps <= columns:
        return True
    if not stamps.intersection(columns) and db.exec_driver_sql(
            "SELECT version_num FROM alembic_version").scalars().all() == ["0006"]:
        return False
    raise ProjectError("STATE_INCONSISTENT")


def _recorded(pid, version, value, checksum):
    # 旧记录不回填，不从运行时间推测用户作出取舍的时间。
    if value is None and checksum is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z", value):
        raise ProjectError("DIGEST_MISMATCH")
    try:
        datetime.fromisoformat(value)
    except ValueError as exc:
        raise ProjectError("DIGEST_MISMATCH") from exc
    if digest(dict(project_id=pid, version_id=version, recorded_at=value)) != checksum:
        raise ProjectError("DIGEST_MISMATCH")
    return value


def _select(has_time):
    if has_time:
        return "SELECT version_id,record,recorded_at,recorded_sha256 FROM iterations"
    return "SELECT version_id,record,NULL,NULL FROM iterations"


def _decision(pid, parent, decision, reason, comment):
    if decision not in ("keep", "reject", "revise"):
        raise ProjectError("PARAMETER_INVALID")
    return dict(schema=1, project_id=pid, parent=parent, decision=decision,
                reason=_text(reason), comment=_text(comment))


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


class _InvalidCandidate(ProjectError):
    """区分候选记录不合格与父版、取舍或时间损坏，保留原预检分类。"""


def _check_inputs(record):
    """任务、配置和候选分别核对。整数和等值小数可能具有相同的规范摘要。"""
    brief, settings = record.get("brief"), record.get("settings")
    if (not isinstance(brief, dict) or set(brief) != {"design_brief_id", "version"}
            or not isinstance(brief["design_brief_id"], str) or not brief["design_brief_id"]
            or type(brief["version"]) is not int or not 1 <= brief["version"] < 2**53):
        raise _InvalidCandidate("DIGEST_MISMATCH")
    if not isinstance(settings, list) or len(settings) != 1:
        raise _InvalidCandidate("DIGEST_MISMATCH")
    seed = settings[0]
    if (not isinstance(seed, dict) or set(seed) != {"name", "source", "value"}
            or seed["name"] != "seed" or seed["source"] != "explicit"
            or type(seed["value"]) is not int or not 0 <= seed["value"] < 2**32):
        raise _InvalidCandidate("DIGEST_MISMATCH")


def _check_candidate(node):
    # schema 1 仅接收 R04c 的离线图生图。Python 相等比较会把 True、1 和 1.0 视作相同。
    ids = {"configuration", "run_id", "result_id", "asset_id", "sha256", "source_view_id", "original_id"}
    fields = ids | {"attempt_no", "simulated", "settings", "brief", "model"}
    if (set(node) != fields or any(not isinstance(node[k], str) or not node[k] for k in ids)
            or node["simulated"] is not True
            or type(node["attempt_no"]) is not int or node["attempt_no"] < 1):
        raise _InvalidCandidate("DIGEST_MISMATCH")

    _check_inputs(node)
    model = node["model"]

    def model_text(s):
        return isinstance(s, str) and 1 <= len(s) <= 200

    if (not isinstance(model, dict) or set(model) != {"model_id", "revision"}
            or not model_text(model["model_id"])
            or (model["revision"] is not None and not model_text(model["revision"]))):
        raise _InvalidCandidate("DIGEST_MISMATCH")


def _version_record(raw, pid, version):
    """先检查原始文本，避免重复字段在计算版本摘要前被静默覆盖。"""
    try:
        if type(raw) is not str:
            raise ValueError
        data = json.loads(raw, object_pairs_hook=_unique)
        if digest(data) != version or type(data["schema"]) is not int:
            raise ValueError
        expected = _decision(pid, data["parent"], data["decision"], data["reason"], data["comment"])
        if data != dict(expected, candidate=data["candidate"]) or not isinstance(data["candidate"], dict):
            raise ValueError
    except (ProjectError, KeyError, TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise ProjectError("DIGEST_MISMATCH") from exc
    _check_candidate(data["candidate"])
    return data


def _lookup_decision(pid, attempt_no, parent, decision, reason, comment):
    if type(attempt_no) is not int or attempt_no < 1:
        raise ProjectError("PARAMETER_INVALID")
    if parent is not None and (not isinstance(parent, str) or not re.fullmatch("[0-9a-f]{64}", parent)):
        raise ProjectError("PARAMETER_INVALID")
    return _decision(pid, parent, decision, reason, comment)


class History:
    def __init__(self, flow):
        self.flow = flow
        self.ws = flow.archive.ws

    def _candidate(self, pid, key, rid, rights=None):
        try:
            return self._checked_candidate(pid, key, rid, rights)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
            raise ProjectError("STATE_INCONSISTENT") from exc

    def _checked_candidate(self, pid, key, rid, rights):
        # 历史不重新编译提示，不调用 submit、retry 或 execute。
        if not isinstance(rid, str) or not re.fullmatch(r"run_[0-9a-f]{24}", rid):
            raise ProjectError("REF_MISSING")
        config = self.flow.configs._stored(pid, key)
        req = config["request"]
        item = Jobs(self.ws).read(pid, rid)
        run = item["run"]
        _check_inputs(req)
        _check_inputs(run["request"])
        if (run["project_id"] != pid or run["run_id"] != rid or run["request"] != req
                or item["mode"] != "simulated" or config["mode"] != "simulated"):
            raise ProjectError("SOURCE_MISMATCH")
        number, result = run["effective_attempt_no"], item["result"]
        if (run["status"] != "succeeded" or type(number) is not int
                or number != len(run["attempts"]) or number < 1
                or run["attempts"][-1]["attempt_no"] != number
                or run["attempts"][-1]["status"] != "succeeded"
                or not result or result["status"] != "valid" or result["simulated"] is not True
                or result["project_id"] != pid or result["run_id"] != rid
                or type(result["attempt_no"]) is not int or result["attempt_no"] != number
                or not item["output"] or type(item["output"]["origin"]["attempt_no"]) is not int
                or item["output"]["origin"]["attempt_no"] != number
                or result["asset_id"] != item["output"]["asset_id"]):
            raise ProjectError("STATE_INCONSISTENT")
        view = self.flow.archive.view(pid, req["source_view_id"])
        ref = config["reference"]
        if (ref["view"] != view or view["normalization"]["asset_id"] != req["input_asset_id"]):
            raise ProjectError("SOURCE_MISMATCH")
        original, _ = self.flow.archive.read(pid, view["asset_id"])
        normal, _ = self.flow.archive.read(pid, req["input_asset_id"])
        output, _ = self.flow.archive.read(pid, result["asset_id"])
        # 字节摘要不覆盖资产登记中的尺寸与方向。按每一版自己的快照检查，不能借用叶子的视图。
        if (original["role"] != "original" or original["sha256"] != ref["original_sha256"]
                or original["pixel_size"] != ref["original_size"]
                or original["exif_orientation"] != ref["orientation"]
                or normal["pixel_size"] != view["normalization"]["target_size"]
                or normal["exif_orientation"] not in (None, 1)
                or normal["role"] != "normalized" or normal["sha256"] != ref["normalized_sha256"]
                or normal["origin"]["parent_asset_id"] != view["asset_id"]
                or output != item["output"] or output["role"] != "output"
                or output["origin"]["run_id"] != rid or type(output["origin"]["attempt_no"]) is not int
                or output["origin"]["attempt_no"] != number):
            raise ProjectError("SOURCE_MISMATCH")
        if rights is not None:
            rights.extend(row["rights"] for row in (original, normal, output))
        return dict(configuration=key, run_id=rid, attempt_no=number, result_id=result["result_id"],
                    asset_id=output["asset_id"], sha256=output["sha256"], simulated=True,
                    source_view_id=view["source_view_id"], original_id=view["asset_id"],
                    settings=req["settings"], brief=req["brief"], model=config["capability"]["model"])

    def _recheck_configs(self, pid, chain, *extra):
        # 与 SQLite 分开存放的配置文件不受写锁或 data_version 保护。
        keys = {entry["candidate"]["configuration"] for entry in chain}
        keys.update(extra)
        for key in sorted(keys):
            self.flow.configs._stored(pid, key)

    def _trace(self, db, pid, version, *, pending_rights=None):
        result, seen, rights = [], set(), []
        select = _select(_time_columns(db))
        while True:
            if not isinstance(version, str) or not re.fullmatch("[0-9a-f]{64}", version):
                raise ProjectError("REF_MISSING")
            if version in seen:
                raise ProjectError("STATE_INCONSISTENT")
            seen.add(version)
            row = db.exec_driver_sql(
                select + " WHERE project_id=? AND version_id=?", (pid, version)
            ).first()
            if row is None:
                raise ProjectError("REF_MISSING")
            _, raw, when, checksum = row
            recorded = _recorded(pid, version, when, checksum)
            try:
                data = _version_record(raw, pid, version)
                node = data["candidate"]
                if self._candidate(pid, node["configuration"], node["run_id"], rights) != node:
                    raise ProjectError("SOURCE_MISMATCH")
                result.append(dict(data, version_id=version, recorded_at=recorded))
                version = data["parent"]
            except (KeyError, TypeError, ValueError) as exc:
                raise ProjectError("DIGEST_MISMATCH") from exc
            if version is None:
                break
        if pending_rights is None:
            self._recheck_configs(pid, result)
        for permission in rights:
            check_rights(permission)
        if pending_rights is not None:
            pending_rights.extend(rights)
        return list(reversed(result))

    def trace(self, pid, version):
        read_scope(self.ws, pid, "tasks")
        with self.ws.store.engine.connect() as db:
            # 多连接读取期间可能有撤权提交。用同一连接检测变动，重读一次，
            # 持续有并发写入时拒绝返回混合快照，不占用长写锁。
            for _ in range(2):
                prior = db.exec_driver_sql("PRAGMA data_version").scalar_one()
                result = self._trace(db, pid, version)
                if db.exec_driver_sql("PRAGMA data_version").scalar_one() == prior:
                    return result
            raise ProjectError("VERSION_STALE")

    def locate(self, pid, key, rid, *, attempt_no, parent, reason, comment, decision):
        """按原决定找回版本号。未核实则抛错，绝不补写或退回到最近版本。"""
        read_scope(self.ws, pid, "tasks")
        data = _lookup_decision(pid, attempt_no, parent, decision, reason, comment)
        candidate = self._candidate(pid, key, rid)
        if candidate["attempt_no"] != attempt_no:
            raise ProjectError("SOURCE_MISMATCH")
        version = digest(dict(data, candidate=candidate))
        # 推导出的摘要只用于查找。仍须检查持久化记录、时间、权限和完整父链。
        return self.trace(pid, version)[-1]["version_id"]

    def save(self, pid, key, rid, *, parent=None, reason, comment, decision):
        data = _decision(pid, parent, decision, reason, comment)
        with Jobs(self.ws).transaction(pid) as db:
            rights = []
            ancestors = []
            if parent is not None:
                ancestors = self._trace(db, pid, parent, pending_rights=rights)
            self.flow.configs.load(pid, key)
            data["candidate"] = self._candidate(pid, key, rid, rights)
            version = digest(data)
            # 同一决策重复提交返回原号。旧记录损坏时不能用再次提交覆盖。
            has_time = _time_columns(db)
            query = _select(has_time) + " WHERE project_id=? AND version_id=?"
            row = db.exec_driver_sql(query, (pid, version)).first()
            if row is None:
                # Jobs.transaction 已取得写锁。只在首次插入时取时间，重交不触碰原记录。
                values = (pid, version, json.dumps(data, ensure_ascii=False))
                if has_time:
                    when = timestamp()
                    checksum = digest(dict(project_id=pid, version_id=version, recorded_at=when))
                    db.exec_driver_sql(
                        "INSERT INTO iterations(project_id,version_id,record,recorded_at,recorded_sha256) "
                        "VALUES(?,?,?,?,?)", (*values, when, checksum))
                else:
                    db.exec_driver_sql("INSERT INTO iterations(project_id,version_id,record) VALUES(?,?,?)", values)
                row = db.exec_driver_sql(query, (pid, version)).one()
            _, stored, when, checksum = row
            _recorded(pid, version, when, checksum)
            if _version_record(stored, pid, version) != data:
                raise ProjectError("DIGEST_MISMATCH")
            self._recheck_configs(pid, ancestors, key)
            # 写锁阻止并发撤权提交，但不能阻止自然到期。首次保存和幂等重交都复核整条链。
            for permission in rights:
                check_rights(permission)
        return version

    def tree(self, pid):
        """仅返回版本、父版、取舍和首次保存时间。看图或读参数需 trace 再次核对全链授权。"""
        read_scope(self.ws, pid, "tasks")
        rows, known = [], set()
        with self.ws.store.engine.connect() as db:
            for vid, raw, when, checksum in db.exec_driver_sql(
                    _select(_time_columns(db)) + " WHERE project_id=? ORDER BY rowid", (pid,)):
                recorded = _recorded(pid, vid, when, checksum)
                data = _version_record(raw, pid, vid)
                if data["parent"] is not None and data["parent"] not in known:
                    raise ProjectError("REF_MISSING")
                known.add(vid)
                rows.append(dict(version_id=vid, parent=data["parent"], decision=data["decision"],
                                 recorded_at=recorded))
        return rows
