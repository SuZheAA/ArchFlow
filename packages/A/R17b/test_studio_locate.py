"""重新打开校样服务后，只读定位一份已知取舍。"""
import asyncio
import json
from unittest.mock import patch

import pytest

from packages.A.R04c import workflow
from packages.A.R04c.test_workflow import ready
from packages.A.R08a.history import History
from packages.A.R16e.jobs import Jobs
from packages.A.R17b.test_resume_parent import initial, resumed, SOURCE
from packages.A.R17b.test_studio import AUTH, body, client
from packages.A.R17b.test_studio_versions import SUBMIT, SAVE, decision

URL = "/api/studio/locate/0"


def request_for(history, pid, vid):
    item = history.trace(pid, vid)[-1]
    c = item["candidate"]
    return dict(project_id=pid, configuration=c["configuration"], run_id=c["run_id"],
                attempt_no=c["attempt_no"], **{k: item[k] for k in ("parent", "decision", "reason", "comment")})


def forbidden(*args, **kwargs):
    raise AssertionError("查询不得派发任务或写入版本")


@pytest.mark.parametrize("kind", ["RH-P", "RH-O", "SU-P", "SU-O"])
def test_exact_after_restart_without_submit(tmp_path, kind):
    flow, pid, key, first, second = initial(tmp_path, kind)
    history = History(flow)
    ws = history.ws
    data = request_for(history, pid, second)
    before, tasks = history.tree(pid), Jobs(ws).list(pid)
    parent_asset = history.trace(pid, first)[0]["candidate"]["asset_id"]

    async def check():
        async with client(resumed(flow, pid, [key], [(key, first)])) as c:
            assert (await c.post(URL, json=data)).status_code == 403
            c.headers.update(AUTH)
            assert (await c.post(URL, json=data, headers={"Origin": "null"})).status_code == 403
            source = await c.get(SOURCE+"0")
            meta = source.json()
            assert meta["lookup_project"] == pid
            reply = await c.post(URL, json=data)
            assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
            assert reply.headers["X-Receipt-Project"] == "active"
            assert int(reply.headers["X-Receipt-Expires-Ms"]) == int(source.headers["X-Source-Expires-Ms"])
            found = dict(slot=0, project=pid, simulated=True, version=second)
            assert reply.json() == found
            assert (await c.post(URL, json=data)).json() == found
            assert (await c.get("/api/count")).json() == 1
            state = (await c.get("/api/0")).json()
            assert state["version"] == second and state["run"] == data["run_id"] and not state["retryable"]
            assert (await c.post("/api/0/1/retry")).status_code == 409
            assert (await c.post(SAVE+"-receipt", json={"operation": "0"*32})).status_code == 409
            flow.archive.revoke(pid, parent_asset)
            assert (await c.post(URL, json=data)).status_code == 409
            assert (await c.get("/api/0")).status_code == 409
    try:
        with patch.object(workflow.Workflow, "submit", forbidden), patch.object(
                History, "save", forbidden), patch.object(workflow, "simulate", forbidden):
            asyncio.run(check())
        assert history.tree(pid) == before and Jobs(ws).list(pid) == tasks
    finally:
        ws.store.engine.dispose()


def test_lookup_fails_closed_and_never_grants_parent(tmp_path):
    flow, pid, key, first, second = initial(tmp_path)
    ws = flow.archive.ws
    history = History(flow)
    root, child = [request_for(history, pid, v) for v in (first, second)]
    _, _, other = ready(flow, pid, "SU-O")
    before = history.tree(pid)

    async def check():
        async with client(resumed(flow, pid, [key], [], allow=False)) as c:
            c.headers.update(AUTH)
            assert "lookup_project" not in (await c.get(SOURCE+"0")).json()
            assert (await c.post(URL, json=root)).status_code in (404, 405)
        async with client(resumed(flow, pid, [key, other], [])) as c:
            c.headers.update(AUTH)
            for path in ("/api/studio/locate/1", "/api/studio/locate/99"):
                assert (await c.post(path, json=root)).status_code == 409
            for change in (dict(project_id="prj_"+"1"*16), dict(attempt_no=2), dict(decision="reject"),
                           dict(comment="未保存"), dict(reason="另一理由"), dict(configuration=other)):
                r = await c.post(URL, json=dict(root, **change))
                assert r.status_code == 409 and not r.content
            text = json.dumps(root).encode()
            for raw in (b"{}", text[:-1]+b', "parent":null}', text+b" "*65537, b"\xff"):
                r = await c.post(URL, content=raw, headers={"Content-Type": "application/json"})
                assert r.status_code == 422 and not r.content
            for bad in (dict(root, attempt_no=True), dict(root, operation="a"*32),
                        {k: v for k, v in root.items() if k != "parent"}):
                r = await c.post(URL, json=bad)
                assert r.status_code == 422 and not r.content
            assert (await c.post(URL, json=child)).status_code == 409
            assert (await c.get("/api/count")).json() == 0
            assert (await c.post(URL, json=root)).json()["version"] == first
            # 精确查询得到的版本不能用来扩大启动时允许的父版集合。
            assert (await c.post(URL, json=child)).status_code == 409
            row = (await c.post(SUBMIT, json=body(key, 0))).json()
            assert not row["created"]
            assert (await c.post(SAVE, json=decision(row, parent=first))).status_code == 409
            ws.update(pid, expected=ws.open(pid)["updated_at"], archive=True)
            assert (await c.post(URL, json=root)).status_code == 409
    try:
        asyncio.run(check())
        assert history.tree(pid) == before
    finally:
        ws.store.engine.dispose()


def test_explicit_child_does_not_authorize_its_siblings(tmp_path):
    flow, pid, key, first, second = initial(tmp_path)
    ws = flow.archive.ws
    history = History(flow)
    child = request_for(history, pid, second)
    other = history.save(pid, child["configuration"], child["run_id"], parent=first,
                         decision="reject", reason="保留挑檐", comment="同父的另一分支")
    sibling = request_for(history, pid, other)
    before = history.tree(pid)

    async def check():
        async with client(resumed(flow, pid, [key], [(key, second)])) as c:
            c.headers.update(AUTH)
            assert (await c.post(URL, json=child)).json()["version"] == second
            assert (await c.post(URL, json=sibling)).status_code == 409
            assert (await c.get("/api/count")).json() == 1
            row = (await c.post(SUBMIT, json=body(key, 0))).json()
            assert (await c.post(SAVE, json=decision(row, parent=first))).status_code == 409
    try:
        with patch.object(History, "save", forbidden):
            asyncio.run(check())
        assert history.tree(pid) == before
    finally:
        ws.store.engine.dispose()


@pytest.mark.parametrize("route", ["receipt", "locate"])
@pytest.mark.parametrize("target", ["ancestor", "saved", "source"])
def test_config_change_during_receipt(tmp_path, route, target, monkeypatch):
    from packages.A.R17b import studio_versions
    from packages.A.R08a.history import MIGRATIONS
    from packages.A.R17b.test_studio import case
    from packages.A.R17b.test_studio_versions import enabled

    flow, pid, _, key, _ = case(tmp_path, "SU-O")
    flow.archive.ws.store.migrate(extensions=MIGRATIONS)
    history = History(flow)
    ws = history.ws
    ticket = {"operation": "f1" * 16}

    async def check():
        async with client(enabled(flow, pid, key)) as c:
            c.headers.update(AUTH)
            root = (await c.post(SUBMIT, json=body(key, 25))).json()
            first = (await c.post(SAVE, json=decision(root))).json()["version"]
            child = (await c.post(SUBMIT, json=body(key, 67))).json()
            saved = (await c.post(SAVE, json=decision(child, parent=first, **ticket))).json()
            data = request_for(history, pid, saved["version"])
            keys = dict(ancestor=root["configuration"], saved=child["configuration"], source=key)
            assert len(set(keys.values())) == 3
            url, payload = (URL, data) if route == "locate" else ("/api/studio/save-receipt", ticket)
            path = ws.scope(pid, "tasks") / (keys[target] + ".json")
            raw = path.read_bytes()
            confirm = studio_versions.confirm_assets
            changed = []

            def drift(*args, **kwargs):
                path.write_bytes(raw[:-1] + b" ")
                changed.append(True)
                return confirm(*args, **kwargs)

            before, tasks = history.tree(pid), Jobs(ws).list(pid)
            count = (await c.get("/api/count")).json()
            with monkeypatch.context() as m:
                m.setattr(History, "save", forbidden)
                m.setattr(workflow.Workflow, "submit", forbidden)
                try:
                    with patch.object(studio_versions, "confirm_assets", drift):
                        denied = await c.post(url, json=payload)
                    assert changed == [True]
                    assert denied.status_code == 409 and not denied.content
                    assert "X-Receipt-Expires-Ms" not in denied.headers
                    assert "X-Receipt-Project" not in denied.headers
                    assert (await c.get("/api/count")).json() == count
                finally:
                    path.write_bytes(raw)
                restored = await c.post(url, json=payload)
                assert restored.status_code == 200
                assert restored.json()["version"] == saved["version"]
                assert history.tree(pid) == before and Jobs(ws).list(pid) == tasks

    try:
        asyncio.run(check())
    finally:
        ws.store.engine.dispose()
