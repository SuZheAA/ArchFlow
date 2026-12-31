"""校样预览的截止时间以所选图像和整条父链中最早到期的一件为准。"""
import asyncio
from datetime import datetime

import httpx
import pytest

from packages.A.R17b.preview import application
from packages.A.R17b.test_attempt_preview import ORIGIN, panel


def read(cards, slot=0):
    async def request():
        app = application(cards, 8717, "test-only")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as c:
            return await c.get("/api/" + str(slot), headers={"X-Preview": "test-only"})
    return asyncio.run(request())


def expire(flow, pid, aid, when):
    with flow.archive.ws.store.engine.begin() as db:
        assert db.exec_driver_sql(
            "UPDATE assets SET record=json_set(record,'$.rights.expires_at',?) "
            "WHERE project_id=? AND asset_id=?", (when, pid, aid)).rowcount == 1


def verify(reply, expiry):
    assert reply.status_code == 200 and reply.headers["Cache-Control"] == "no-store"
    end = reply.headers["X-Preview-Expires-Ms"]
    remaining = reply.headers["X-Preview-Remaining-Ms"]
    if expiry:
        assert int(end) == int(datetime.fromisoformat(expiry).timestamp() * 1000)
        assert 0 < int(remaining) <= int(end)
    else:
        assert end == remaining == "none"
    assert "rights" not in reply.json() and "expires_at" not in reply.json()


@pytest.mark.parametrize("kind", ["RH-P", "SU-O"])
def test_attempt_limit(tmp_path, kind):
    card, view = panel(tmp_path, kind)
    store = card.flow.archive.ws.store
    try:
        initial = card.read()
        original = view["asset_id"]
        normal = view["normalization"]["asset_id"]
        result = card.read(1, "output")[0]["asset_id"]
        cases = [(normal, "2035-01-01T00:00:00Z"), (original, "2034-06-01T12:30:00Z")]
        verify(read([card]), "2036-12-31T00:00:00Z")
        for aid, stamp in cases:
            expire(card.flow, card.pid, aid, stamp)
            reply = read([card])
            verify(reply, stamp)
            assert reply.json() == initial
        # 输出与任务回执绑定，改动其登记即使仍在有效期内也应被拒绝。
        expire(card.flow, card.pid, result, "2033-01-01T00:00:00Z")
        denied = read([card])
        assert denied.status_code == 409 and not denied.content
        assert "X-Preview-Expires-Ms" not in denied.headers
    finally:
        store.engine.dispose()


def test_distinct_ancestor_limit(tmp_path):
    from packages.A.R08a.test_iterations import start, run, save
    from packages.A.R17c.reopen import Version

    history, pid = start(tmp_path)
    try:
        first = run(history, pid)
        parent = save(history, pid, first)
        other = run(history, pid, 17)
        child = save(history, pid, other, parent)
        alone = save(history, pid, other)
        flow = history.flow
        cards = [Version(flow, pid, item) for item in (child, alone)]
        normal = first[2][0]["normalization"]["asset_id"]
        assert normal != other[2][0]["normalization"]["asset_id"]
        expiry = "2029-05-01T00:00:00Z"
        expire(flow, pid, normal, expiry)
        verify(read(cards), expiry)
        assert read(cards, 1).headers["X-Preview-Expires-Ms"] != str(int(datetime.fromisoformat(expiry).timestamp() * 1000))
        expire(flow, pid, normal, "2020-01-01T00:00:00Z")
        assert read(cards).status_code == 409
        assert read(cards, 1).status_code == 200
    finally:
        history.ws.store.engine.dispose()

def test_unlimited_headers():
    from fastapi import Response
    from packages.A.R17b.preview import _limit

    reply = Response()
    _limit(reply, [{"expires_at": None}])
    assert reply.headers["X-Preview-Expires-Ms"] == reply.headers["X-Preview-Remaining-Ms"] == "none"
