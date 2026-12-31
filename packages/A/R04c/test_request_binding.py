"""依靠合成项目复核执行前、写入时和中断处理中的请求类型。"""
import json

import pytest

from packages.A.R04c.recover import confirm
from packages.A.R04c.test_workflow import ProjectError, project, ready, w


@pytest.fixture
def pending(tmp_path):
    flow, pid = project(tmp_path)
    try:
        _, _, key = ready(flow, pid, "RH-P")
        item, created = flow.submit(pid, key, "initial")
        assert created
        yield flow, pid, key, item["run"]["run_id"]
    finally:
        flow.archive.ws.store.engine.dispose()


def drift(flow, pid, rid, field):
    with flow.archive.ws.store.engine.begin() as db:
        raw = db.exec_driver_sql("SELECT record FROM runs WHERE project_id=? AND run_id=?", (pid, rid)).scalar_one()
        item = json.loads(raw)
        request = item["run"]["request"]
        if field == "seed":
            request["settings"][0]["value"] = 42.0
        else:
            request["brief"]["version"] = 1.0
        assert w.digest(request) == item["run"]["request_sha256"]
        assert db.exec_driver_sql("UPDATE runs SET record=? WHERE project_id=? AND run_id=?",
                                  (json.dumps(item), pid, rid)).rowcount == 1


def snapshot(flow):
    with flow.archive.ws.store.engine.connect() as db:
        return (db.exec_driver_sql("SELECT * FROM runs ORDER BY rowid").all(),
                db.exec_driver_sql("SELECT * FROM assets ORDER BY rowid").all())


@pytest.mark.parametrize("field", ["seed", "brief"])
@pytest.mark.parametrize("action", ["duplicate", "retry", "receive", "execute", "confirm"])
def test_request_before_action(pending, field, action, monkeypatch):
    flow, pid, key, rid = pending
    jobs = flow._bound(pid, key)
    if action == "retry":
        jobs.receive(pid, rid, 1, "timeout", error=w.failure())
    drift(flow, pid, rid, field)
    before = snapshot(flow)
    monkeypatch.setattr(w, "simulate", lambda *_: pytest.fail("错误任务不能执行"))
    with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
        if action == "duplicate":
            flow.submit(pid, key, "initial")
        elif action == "retry":
            flow.retry(pid, key, rid, 1)
        elif action == "receive":
            jobs.receive(pid, rid, 1, "timeout", error=w.failure())
        elif action == "execute":
            flow.execute(pid, key, rid, 1)
        else:
            confirm(flow, pid, key, rid, 1)
    assert snapshot(flow) == before


@pytest.mark.parametrize("field", ["seed", "brief"])
@pytest.mark.parametrize("failed", [False, True])
def test_request_changed_while_running(pending, field, failed, monkeypatch):
    flow, pid, key, rid = pending
    original = w.simulate
    changed = []

    def interrupted(raw, request):
        drift(flow, pid, rid, field)
        changed.append(snapshot(flow))
        if failed:
            raise RuntimeError("模拟器中断")
        return original(raw, request)

    monkeypatch.setattr(w, "simulate", interrupted)
    with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
        flow.execute(pid, key, rid, 1)
    assert changed == [snapshot(flow)]


def test_unchanged_integer_retry(pending):
    flow, pid, key, rid = pending
    repeated, created = flow.submit(pid, key, "initial")
    assert not created and repeated["run"]["run_id"] == rid
    assert confirm(flow, pid, key, rid, 1) == "failed"
    flow.retry(pid, key, rid, 1)
    result = flow.execute(pid, key, rid, 2)
    assert result["run"]["effective_attempt_no"] == 2
    assert result["result"]["simulated"] is True


@pytest.mark.parametrize("when", ["configure", "submit", "load", "store", "retry"])
def test_cached_view_does_not_replace_live_registration(tmp_path, monkeypatch, when):
    from copy import deepcopy

    flow, pid = project(tmp_path)
    ws = flow.archive.ws
    try:
        view, brief, key = ready(flow, pid, "RH-P")
        changed = deepcopy(view)
        changed["camera"]["vertical_fov_deg"] *= 0.9

        def replace(record):
            with ws.store.engine.begin() as db:
                assert db.exec_driver_sql(
                    "UPDATE source_views SET record=?,sha256=? WHERE project_id=? AND view_id=?",
                    (json.dumps(record), w.digest(record), pid, view["source_view_id"])).rowcount == 1
            assert flow.archive.view(pid, view["source_view_id"]) == record

        simulate = w.simulate
        calls = []

        def simulate_then_change(raw, request):
            calls.append(1)
            png = simulate(raw, request)
            replace(changed)
            return png

        if when in ("load", "store", "retry"):
            rid = flow.submit(pid, key, "first")[0]["run"]["run_id"]
        if when == "retry":
            with monkeypatch.context() as patch:
                patch.setattr(w, "simulate", lambda *_: b"invalid")
                assert flow.execute(pid, key, rid, 1)["run"]["status"] == "failed"
            before = snapshot(flow)
        if when != "store":
            replace(changed)
        with monkeypatch.context() as patch:
            patch.setattr(flow.configs, "registry", lambda *_: deepcopy(view))
            patch.setattr(w, "simulate", simulate_then_change)
            with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
                if when == "configure":
                    flow.configure(pid, brief["design_brief_id"], 1, view["source_view_id"], 99)
                elif when == "retry":
                    flow.retry(pid, key, rid, 1)
                elif when == "submit":
                    flow.submit(pid, key, "first")
                else:
                    flow.execute(pid, key, rid, 1)
        assert len(calls) == int(when == "store")
        if when == "retry":
            assert snapshot(flow) == before
        elif when in ("load", "store"):
            assert w.Jobs(ws).read(pid, rid)["run"]["status"] == "failed"
        else:
            assert not w.Jobs(ws).list(pid)
        with ws.store.engine.connect() as db:
            assert all(json.loads(r[0])["role"] != "output" for r in db.exec_driver_sql("SELECT record FROM assets"))
        replace(view)
        if when == "retry":
            flow.retry(pid, key, rid, 1)
            assert flow.execute(pid, key, rid, 2)["run"]["effective_attempt_no"] == 2
            assert len(w.Jobs(ws).list(pid)) == 1
            return
        new, created = flow.submit(pid, key, "second")
        assert created
        assert flow.execute(pid, key, new["run"]["run_id"], 1)["run"]["status"] == "succeeded"
    finally:
        ws.store.engine.dispose()
