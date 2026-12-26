"""校样结果写入版本只在明确启用的独立模拟库内可用。"""
import asyncio

import pytest

from packages.A.R04c.test_workflow import ready, w
from packages.A.R08a.history import History, MIGRATIONS
from packages.A.R16b.projects import ProjectError
from packages.A.R16e.jobs import Jobs
from packages.A.R17b.studio import studio
from packages.A.R17b.test_studio import AUTH, body, case, client
from packages.A.R17c.reopen import Version

SAVE = "/api/studio/save"
SUBMIT = "/api/studio/submit"


def enabled(flow, pid, *keys):
    return studio(flow, pid, keys, 8731, AUTH["X-Preview"], allow_version_save=True)


def decision(row, **changes):
    return dict(dict(slot=row["slot"], configuration=row["configuration"], run=row["run"],
                     attempt=row["attempt"], confirmed=True, parent=None, decision="keep",
                     reason="测试构图", comment="仅模拟回放"), **changes)


def test_default_off_and_no_implicit_migration(tmp_path):
    flow, pid, _, key, app = case(tmp_path)
    with pytest.raises(ProjectError, match="VERSION_TABLE_MISSING"):
        enabled(flow, pid, key)
    with flow.archive.ws.store.engine.connect() as db:
        assert not db.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE name='iterations'").first()

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            row = (await c.post(SUBMIT, json=body(key))).json()
            assert "attempt" not in row and "can_save" not in row
            assert (await c.post(SAVE, json={})).status_code == 404
    asyncio.run(check())


def test_repeat_save_branch_readback_and_revoked_ancestor(tmp_path):
    flow, pid, _, key, _ = case(tmp_path, "SU-P")
    flow.archive.ws.store.migrate(extensions=MIGRATIONS)
    history = History(flow)

    async def check():
        async with client(enabled(flow, pid, key)) as c:
            c.headers.update(AUTH)
            row = (await c.post(SUBMIT, json=body(key))).json()
            assert row["can_save"] and row["attempt"] == 1
            replies = await asyncio.gather(*(c.post(SAVE, json=decision(row)) for _ in range(2)))
            saved = replies[0].json()
            assert saved == replies[1].json() and saved["project"] == pid
            assert saved["simulated"] and saved["slot"] == 1
            assert replies[0].headers["cache-control"] == "no-store"
            assert (await c.post("/api/1/1/retry")).status_code == 409
            assert (await c.get("/api/1")).json()["version"] == saved["version"]
            assert (await c.get("/api/1/1/output")).content == (await c.get("/api/0/1/output")).content
            child = (await c.post(SUBMIT, json=body(key, 12))).json()
            assert child["slot"] == 2
            data = decision(child, parent=saved["version"], decision="revise")
            second = (await c.post(SAVE, json=data)).json()
            assert second["slot"] == 3 and second["version"] != saved["version"]
            chain = Version(flow, pid, second["version"]).restore()["chain"]
            assert [x["decision"] for x in chain] == ["keep", "revise"]
            assert chain[1]["parent"] == saved["version"]
            assert chain[1]["candidate"]["run_id"] == child["run"]
            assert len(Jobs(flow.archive.ws).list(pid)) == len(history.tree(pid)) == 2
            flow.archive.revoke(pid, chain[0]["candidate"]["asset_id"])
            assert (await c.get("/api/3/1/output")).status_code == 409
            assert (await c.post(SAVE, json=dict(data, comment="另存"))).status_code == 409
            assert len(history.tree(pid)) == 2
    asyncio.run(check())


def test_session_scope_and_validation(tmp_path):
    flow, pid, _, key, _ = case(tmp_path)
    flow.archive.ws.store.migrate(extensions=MIGRATIONS)
    _, _, other = ready(flow, pid, "RH-O")
    history = History(flow)

    async def check():
        async with client(enabled(flow, pid, key, other)) as c:
            c.headers.update(AUTH)
            row = (await c.post(SUBMIT, json=body(key))).json()
            data = decision(row)
            for headers in ({"Origin": "null"}, {"X-Preview": "wrong"}):
                assert (await c.post(SAVE, json=data, headers=headers)).status_code == 403
            for change in (dict(slot=True), dict(attempt="1"), dict(project=pid), dict(confirmed=1),
                           dict(comment=""), dict(reason="a"*1001), dict(decision="auto")):
                result = await c.post(SAVE, json=dict(data, **change))
                assert result.status_code == 422 and not result.content
            for change in (dict(slot=1), dict(attempt=2), dict(run="run_" + "0"*24),
                           dict(configuration="0"*64), dict(parent="0"*64), dict(confirmed=False),
                           dict(comment="   ")):
                assert (await c.post(SAVE, json=dict(data, **change))).status_code == 409
            assert not history.tree(pid)
            saved = (await c.post(SAVE, json=data)).json()
            assert (await c.post(SAVE, json=dict(data, slot=saved["slot"]))).status_code == 409
            second = (await c.post(SUBMIT, json=dict(body(other), source=1))).json()
            assert (await c.post(SAVE, json=decision(second, parent=saved["version"]))).status_code == 409
        async with client(enabled(flow, pid, key)) as fresh:
            fresh.headers.update(AUTH)
            assert (await fresh.post(SAVE, json=data)).status_code == 409
            current = (await fresh.post(SUBMIT, json=body(key))).json()
            assert not current["created"]
            assert (await fresh.post(SAVE, json=decision(current, parent=saved["version"]))).status_code == 409
            assert len(history.tree(pid)) == 1
    asyncio.run(check())


def test_retry_requires_new_success_confirmation(tmp_path, monkeypatch):
    flow, pid, _, key, _ = case(tmp_path)
    flow.archive.ws.store.migrate(extensions=MIGRATIONS)

    async def check():
        async with client(enabled(flow, pid, key)) as c:
            c.headers.update(AUTH)
            with monkeypatch.context() as m:
                def fail(*args):
                    raise MemoryError()
                m.setattr(w, "simulate", fail)
                failed = (await c.post(SUBMIT, json=body(key))).json()
            assert "can_save" not in failed
            forged = decision(dict(failed, attempt=2))
            assert (await c.post(SAVE, json=forged)).status_code == 409
            assert (await c.post("/api/0/1/retry")).json()["effective"] == 2
            assert (await c.post(SAVE, json=forged)).status_code == 409
            success = (await c.post(SUBMIT, json=body(key))).json()
            assert success["can_save"] and success["attempt"] == 2
            assert (await c.post(SAVE, json=decision(success))).status_code == 200
    asyncio.run(check())
