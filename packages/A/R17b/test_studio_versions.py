"""校样结果写入版本只在明确启用的独立模拟库内可用。"""
import asyncio
import json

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


def test_lost_receipt_is_read_only_and_session_bound(tmp_path, monkeypatch):
    flow, pid, _, key, off = case(tmp_path)
    flow.archive.ws.store.migrate(extensions=MIGRATIONS)
    history = History(flow)
    lookup = "/api/studio/save-receipt"
    ticket = {"operation": "e1" * 16}

    def unexpected(*a, **kw):
        raise AssertionError("查回执不可重写或重跑")

    async def check():
        async with client(off) as c:
            c.headers.update(AUTH)
            assert (await c.post(lookup, json=ticket)).status_code == 404
        async with client(enabled(flow, pid, key)) as c:
            c.headers.update(AUTH)
            assert (await c.post(lookup, json=ticket)).status_code == 409
            parent = (await c.post(SUBMIT, json=body(key))).json()
            base = (await c.post(SAVE, json=decision(parent))).json()
            row = (await c.post(SUBMIT, json=dict(body(key), seed=333))).json()
            data = decision(row, parent=base["version"], comment="不向查核响应输出", **ticket)
            bad = await c.post(SAVE, json=dict(data, operation="z"))
            assert bad.status_code == 422 and not bad.content
            result = (await c.post(SAVE, json=data)).json()
            assert result["operation"] == ticket["operation"]
            assert result["version"] != base["version"]
            assert set(result) == {"project", "version", "slot", "simulated", "operation"}
            before = history.tree(pid)
            assert len(before) == 2
            with monkeypatch.context() as m:
                for obj, name in ((History, "save"), (flow, "submit"), (flow, "retry"), (flow, "execute")):
                    m.setattr(obj, name, unexpected)
                for headers in ({"Origin": "null"}, {"X-Preview": "wrong"}):
                    assert (await c.post(lookup, json=ticket, headers=headers)).status_code == 403
                for invalid in ({}, {"operation": "A" * 32}, dict(ticket, reason="不回显")):
                    response = await c.post(lookup, json=invalid)
                    assert response.status_code == 422 and not response.content
                assert (await c.post(lookup, json={"operation": "00"*16})).status_code == 409
                count = (await c.get("/api/count")).json()
                assert (await c.post(SAVE, json=data)).json() == result
                assert (await c.post(SAVE, json=dict(data, comment="变更"))).status_code == 409
                for _ in range(2):
                    receipt = await c.post(lookup, json=ticket)
                    assert receipt.headers["cache-control"] == "no-store"
                    assert receipt.json() == result
                assert (await c.get("/api/count")).json() == count
                assert history.tree(pid) == before
                ancestor = Version(flow, pid, base["version"]).restore()["chain"][0]
                flow.archive.revoke(pid, ancestor["candidate"]["asset_id"])
                denied = await c.post(lookup, json=ticket)
                assert denied.status_code == 409 and not denied.content
                assert (await c.post(SAVE, json=data)).status_code == 409
        async with client(enabled(flow, pid, key)) as fresh:
            fresh.headers.update(AUTH)
            assert (await fresh.post(lookup, json=ticket)).status_code == 409
    asyncio.run(check())


def test_receipt_after_post_commit_read_error(tmp_path, monkeypatch):
    flow, pid, _, key, _ = case(tmp_path)
    flow.archive.ws.store.migrate(extensions=MIGRATIONS)
    history = History(flow)
    ticket = {"operation": "11" * 16}

    def unavailable(*a, **kw):
        raise OSError("test")

    async def check():
        async with client(enabled(flow, pid, key)) as c:
            c.headers.update(AUTH)
            row = (await c.post(SUBMIT, json=body(key))).json()
            with monkeypatch.context() as m:
                m.setattr(Version, "restore", unavailable)
                assert (await c.post(SAVE, json=decision(row, **ticket))).status_code == 503
                assert (await c.get("/api/count")).json() == 1
            before = history.tree(pid)
            assert len(before) == 1
            monkeypatch.setattr(History, "save", unavailable)
            receipt = await c.post("/api/studio/save-receipt", json=ticket)
            assert receipt.status_code == 200
            assert receipt.json()["version"] == before[0]["version_id"]
            assert (await c.get("/api/count")).json() == 2
            assert history.tree(pid) == before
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


async def duplicate(c, path, data, field, first):
    # 同一字段的两个拼法。后一个值独立提交时有效。
    prefix = '{"' + field[:-1] + '\\u%04x": ' % ord(field[-1]) + json.dumps(first) + ', '
    raw = prefix + json.dumps(data, ensure_ascii=False)[1:]
    result = await c.post(path, content=raw.encode(), headers={"Content-Type": "application/json"})
    assert result.status_code == 422 and not result.content


@pytest.mark.parametrize("path", [SUBMIT, SAVE, "/api/studio/save-receipt"])
def test_duplicate_fields_never_grant_confirmation_or_receipt(tmp_path, path):
    flow, pid, _, key, _ = case(tmp_path)
    flow.archive.ws.store.migrate(extensions=MIGRATIONS)
    history = History(flow)
    ticket = {"operation": "e1" * 16}

    async def check():
        async with client(enabled(flow, pid, key)) as c:
            c.headers.update(AUTH)
            if path == SUBMIT:
                for field, first in (("confirmed", False), ("seed", 7), ("source", 0)):
                    await duplicate(c, path, body(key), field, first)
                assert not Jobs(flow.archive.ws).list(pid)
                assert (await c.get("/api/count")).json() == 0
            row = (await c.post(SUBMIT, json=body(key))).json()
            assert row["created"] and row["can_save"]
            data = decision(row, **ticket)
            if path == SAVE:
                for field, first in (("confirmed", False), ("decision", "reject"), ("parent", "0" * 64),
                                     ("operation", "f2" * 16), ("attempt", 2), ("reason", data["reason"])):
                    await duplicate(c, path, data, field, first)
                assert not history.tree(pid)
                assert (await c.post("/api/studio/save-receipt", json=ticket)).status_code == 409
            saved = (await c.post(SAVE, json=data)).json()
            if path.endswith("receipt"):
                await duplicate(c, path, ticket, "operation", "f2" * 16)
            receipt = await c.post("/api/studio/save-receipt", json=ticket)
            assert receipt.json() == saved
            assert len(history.tree(pid)) == len(Jobs(flow.archive.ws).list(pid)) == 1
    asyncio.run(check())
