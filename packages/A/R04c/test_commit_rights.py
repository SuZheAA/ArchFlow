"""在图生图事务末尾推进测试时钟，验证模拟任务与文件一起回滚。"""
from datetime import datetime
import json

import pytest
from sqlalchemy import event

from packages.A.R16b.projects import ProjectError, Projects
from packages.A.R16c import archive
from packages.A.R16e.jobs import Jobs
from packages.A.R04c import workflow as w
from packages.A.R04c.test_workflow import project, ready


@pytest.mark.parametrize("case,role", [("RH-P", "original"), ("SU-O", "normalized")])
@pytest.mark.parametrize("step", ["submit", "repeat", "retry", "execute"])
def test_expiry_at_transaction_exit(tmp_path, monkeypatch, step, case, role):
    flow, pid = project(tmp_path)
    view, _, key = ready(flow, pid, case)
    ws = flow.archive.ws
    aid = (view if role == "original" else view["normalization"])["asset_id"]
    # 分别缩短原件或标准图使用期，另一件在测试时钟跨界后仍有效。
    deadline = "2035-12-31T00:00:00Z"
    with ws.store.engine.begin() as db:
        asset = flow.archive._get(db, pid, aid)
        asset["rights"]["expires_at"] = deadline
        db.exec_driver_sql("UPDATE assets SET record=? WHERE project_id=? AND asset_id=?",
                           (json.dumps(asset), pid, aid))

    if step != "submit":
        before, _ = flow.submit(pid, key, "once")
        rid = before["run"]["run_id"]
    if step == "retry":
        with monkeypatch.context() as patch:
            patch.setattr(w, "simulate", lambda *_: b"invalid")
            before = flow.execute(pid, key, rid, 1)
        assert before["run"]["attempts"][0]["error"]["retryable"]
    files = ws.scope(pid, "files")
    snapshot = set(files.iterdir())
    assets = flow.archive.list(pid)
    assert len(assets) == 2

    class Clock(datetime):
        expired = False

        @classmethod
        def now(cls, tz=None):
            if cls.expired:
                return datetime.fromisoformat(deadline).astimezone(tz)
            return datetime.now(tz)

    monkeypatch.setattr(archive, "datetime", Clock)

    def after_write(conn, cursor, statement, parameters, context, many):
        if statement.startswith(("INSERT INTO runs", "UPDATE runs")):
            Clock.expired = True

    if step == "repeat":
        original = w._BoundJobs._writable

        def expire_after_check(self, item):
            original(self, item)
            Clock.expired = True

        monkeypatch.setattr(w._BoundJobs, "_writable", expire_after_check)

    event.listen(ws.store.engine, "after_cursor_execute", after_write)
    try:
        with pytest.raises(ProjectError, match="^AUTH_DENIED$"):
            if step in ("submit", "repeat"):
                flow.submit(pid, key, "once")
            elif step == "retry":
                flow.retry(pid, key, rid, 1)
            else:
                flow.execute(pid, key, rid, 1)
    finally:
        event.remove(ws.store.engine, "after_cursor_execute", after_write)
    assert Clock.expired
    reopened = Projects(tmp_path).for_owner("local")
    assert set(files.iterdir()) == snapshot
    assert w.Workflow(reopened).archive.list(pid) == assets
    rows = Jobs(reopened).list(pid)
    if step == "submit":
        assert not rows
    elif step == "execute":
        record, = rows
        run = record["run"]
        assert run["status"] == "failed" and run["effective_attempt_no"] is None
        assert record["output"] is record["result"] is None
        attempt, = run["attempts"]
        error = attempt["error"]
        assert (error["code"], error["stage"], error["retryable"]) == ("AUTH_DENIED", "store", False)
    else:
        assert rows == [before]


@pytest.mark.parametrize("step", ["submit", "repeat", "retry", "execute"])
@pytest.mark.parametrize("missing", [False, True])
def test_snapshot_change_before_commit(tmp_path, monkeypatch, step, missing):
    flow, pid = project(tmp_path)
    _, _, key = ready(flow, pid, "RH-O" if missing else "SU-P")
    ws = flow.archive.ws
    path = ws.scope(pid, "tasks") / (key + ".json")
    raw = path.read_bytes()
    if step != "submit":
        before, _ = flow.submit(pid, key, "once")
        rid = before["run"]["run_id"]
        if step == "retry":
            before = flow._bound(pid, key).receive(pid, rid, 1, "first", error=w.failure())
            assert before["run"]["attempts"][0]["error"]["retryable"]
    folder = ws.scope(pid, "files")
    files = set(folder.iterdir())
    assets = flow.archive.list(pid)
    changed = []

    def change():
        if not changed:
            if missing:
                path.unlink()
            else:
                path.write_bytes(raw[:-1] + b" ")
            changed.append(True)

    def after_write(conn, cursor, statement, parameters, context, many):
        if statement.startswith(("INSERT INTO runs", "UPDATE runs")):
            change()

    if step == "repeat":
        check = w._BoundJobs._writable

        def after_check(self, item):
            check(self, item)
            change()

        monkeypatch.setattr(w._BoundJobs, "_writable", after_check)

    code = "REF_MISSING" if missing else "DIGEST_MISMATCH"
    event.listen(ws.store.engine, "after_cursor_execute", after_write)
    try:
        with pytest.raises(ProjectError, match="^" + code + "$"):
            if step in ("submit", "repeat"):
                flow.submit(pid, key, "once")
            elif step == "retry":
                flow.retry(pid, key, rid, 1)
            else:
                flow.execute(pid, key, rid, 1)
    finally:
        event.remove(ws.store.engine, "after_cursor_execute", after_write)
    assert changed == [True]
    assert set(folder.iterdir()) == files and flow.archive.list(pid) == assets
    rows = Jobs(ws).list(pid)
    if step == "submit":
        assert not rows
    elif step == "execute":
        item, = rows
        assert item["output"] is item["result"] is None
        assert item["run"]["effective_attempt_no"] is None and item["run"]["status"] == "failed"
        error = item["run"]["attempts"][0]["error"]
        assert (error["code"], error["stage"], error["retryable"]) == (code, "store", False)
    else:
        assert rows == [before]
    path.write_bytes(raw)
    assert flow.configs.load(pid, key)["mode"] == "simulated"
    assert Jobs(ws).list(pid) == rows
