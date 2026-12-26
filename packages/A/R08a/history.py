"""同项目的设计决策树。父版是设计依据，不能替代运行时的真实模型输入。"""
import json
from pathlib import Path
import re
from unicodedata import category, normalize

from packages.A.R02b.compiler import digest
from packages.A.R04c.workflow import MIGRATIONS as WORKFLOW
from packages.A.R16b.projects import ProjectError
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
        if (run["project_id"] != pid or run["run_id"] != rid or run["request"] != req
                or item["mode"] != "simulated" or config["mode"] != "simulated"):
            raise ProjectError("SOURCE_MISMATCH")
        number, result = run["effective_attempt_no"], item["result"]
        if (run["status"] != "succeeded" or type(number) is not int
                or number != len(run["attempts"]) or number < 1
                or run["attempts"][-1]["attempt_no"] != number
                or run["attempts"][-1]["status"] != "succeeded"
                or not result or result["status"] != "valid" or not result["simulated"]
                or result["project_id"] != pid or result["run_id"] != rid
                or result["attempt_no"] != number or not item["output"]
                or result["asset_id"] != item["output"]["asset_id"]):
            raise ProjectError("STATE_INCONSISTENT")
        view = self.flow.archive.view(pid, req["source_view_id"])
        ref = config["reference"]
        if (ref["view"] != view or view["normalization"]["asset_id"] != req["input_asset_id"]):
            raise ProjectError("SOURCE_MISMATCH")
        original, _ = self.flow.archive.read(pid, view["asset_id"])
        normal, _ = self.flow.archive.read(pid, req["input_asset_id"])
        output, _ = self.flow.archive.read(pid, result["asset_id"])
        if (original["role"] != "original" or original["sha256"] != ref["original_sha256"]
                or normal["role"] != "normalized" or normal["sha256"] != ref["normalized_sha256"]
                or normal["origin"]["parent_asset_id"] != view["asset_id"]
                or output != item["output"] or output["role"] != "output"
                or output["origin"]["run_id"] != rid or output["origin"]["attempt_no"] != number):
            raise ProjectError("SOURCE_MISMATCH")
        if rights is not None:
            rights.extend(row["rights"] for row in (original, normal, output))
        return dict(configuration=key, run_id=rid, attempt_no=number, result_id=result["result_id"],
                    asset_id=output["asset_id"], sha256=output["sha256"], simulated=True,
                    source_view_id=view["source_view_id"], original_id=view["asset_id"],
                    settings=req["settings"], brief=req["brief"], model=config["capability"]["model"])

    def _trace(self, db, pid, version):
        result, seen, rights = [], set(), []
        while True:
            if not isinstance(version, str) or not re.fullmatch("[0-9a-f]{64}", version):
                raise ProjectError("REF_MISSING")
            if version in seen:
                raise ProjectError("STATE_INCONSISTENT")
            seen.add(version)
            raw = db.exec_driver_sql(
                "SELECT record FROM iterations WHERE project_id=? AND version_id=?", (pid, version)
            ).scalar()
            if raw is None:
                raise ProjectError("REF_MISSING")
            try:
                data = json.loads(raw)
                if digest(data) != version or data["project_id"] != pid:
                    raise ProjectError("DIGEST_MISMATCH")
                node = data["candidate"]
                if self._candidate(pid, node["configuration"], node["run_id"], rights) != node:
                    raise ProjectError("SOURCE_MISMATCH")
                result.append(dict(data, version_id=version))
                version = data["parent"]
            except (KeyError, TypeError, ValueError) as exc:
                raise ProjectError("DIGEST_MISMATCH") from exc
            if version is None:
                break
        for permission in rights:
            check_rights(permission)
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

    def save(self, pid, key, rid, *, parent=None, reason, comment, decision):
        if decision not in ("keep", "reject", "revise"):
            raise ProjectError("PARAMETER_INVALID")
        data = dict(schema=1, project_id=pid, parent=parent, decision=decision,
                    reason=_text(reason), comment=_text(comment))
        with Jobs(self.ws).transaction(pid) as db:
            if parent is not None:
                self._trace(db, pid, parent)
            self.flow.configs.load(pid, key)
            data["candidate"] = self._candidate(pid, key, rid)
            version = digest(data)
            # 同一决策重复提交返回原号。旧记录损坏时不能用再次提交覆盖。
            db.exec_driver_sql(
                "INSERT INTO iterations(project_id,version_id,record) VALUES(?,?,?) "
                "ON CONFLICT(project_id,version_id) DO NOTHING",
                (pid, version, json.dumps(data, ensure_ascii=False)))
            stored = db.exec_driver_sql(
                "SELECT record FROM iterations WHERE project_id=? AND version_id=?", (pid, version)
            ).scalar_one()
            try:
                saved = json.loads(stored)
                if saved != data or digest(saved) != version:
                    raise ProjectError("DIGEST_MISMATCH")
            except ValueError as exc:
                raise ProjectError("DIGEST_MISMATCH") from exc
        return version

    def tree(self, pid):
        """仅返回版本、父版和取舍。看图或读参数需 trace 再次核对全链授权。"""
        read_scope(self.ws, pid, "tasks")
        rows, known = [], set()
        with self.ws.store.engine.connect() as db:
            for vid, raw in db.exec_driver_sql(
                    "SELECT version_id,record FROM iterations WHERE project_id=? ORDER BY rowid", (pid,)):
                try:
                    data = json.loads(raw)
                    if digest(data) != vid or data["project_id"] != pid:
                        raise ProjectError("DIGEST_MISMATCH")
                    if data["parent"] is not None and data["parent"] not in known:
                        raise ProjectError("REF_MISSING")
                    known.add(vid)
                    rows.append(dict(version_id=vid, parent=data["parent"], decision=data["decision"]))
                except (KeyError, TypeError, ValueError) as exc:
                    raise ProjectError("DIGEST_MISMATCH") from exc
        return rows
