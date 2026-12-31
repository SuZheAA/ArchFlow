from concurrent.futures import ThreadPoolExecutor
import pytest
import asyncio
import httpx

from packages.A.R04c.test_workflow import project, ready, w, ProjectError, Projects
from packages.A.R17b.preview import Preview, application

ORIGIN = "http://127.0.0.1:8717"


def panel(root, case="RH-P", failed=False):
    flow, pid = project(root)
    view, _, key = ready(flow, pid, case)
    task, _ = flow.submit(pid, key, "once")
    rid = task["run"]["run_id"]
    if failed:
        flow._bound(pid, key).receive(pid, rid, 1, "timeout", error=w.failure())
    else:
        flow.execute(pid, key, rid, 1)
    return Preview(flow, pid, key, rid), view


@pytest.mark.parametrize("case", ["RH-P", "RH-O", "SU-P", "SU-O"])
def test_source_and_result_are_distinct(tmp_path, case):
    card, view = panel(tmp_path, case)
    state = card.read()
    assert state["simulated"] and state["effective"] == state["selected"] == 1
    assert state["host"] == ("rhino" if case.startswith("RH") else "sketchup")
    original = card.read(1, "original")
    assert original == card.flow.archive.read(card.pid, view["asset_id"])
    row, data = card.read(1, "output")
    assert row["role"] == "output" and row["origin"]["attempt_no"] == 1
    assert data != original[1]
    for invalid in (0, -1, 2, True, 1.0):
        with pytest.raises(ProjectError):
            card.read(invalid)
    with pytest.raises(ProjectError):
        card.retry(1)
    with pytest.raises(ProjectError):
        card.read(1, "unknown")


def test_retry_after_restart_late_receipts_do_not_replace_output(tmp_path):
    card, _ = panel(tmp_path, "SU-P", True)
    assert card.read()["retryable"]
    def attempt(_):
        try:
            return card.retry(1)["selected"]
        except ProjectError as exc:
            assert str(exc) == "STATE_INCONSISTENT"
            return 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == [0, 2]
    saved = card.read(2, "output")
    bound = card.flow._bound(card.pid, card.key)
    for number in [1, 1, 2]:
        bound.receive(card.pid, card.rid, number, "late"+str(number), png=b"invalid")
    card.flow = w.Workflow(Projects(tmp_path).for_owner("local"))
    assert card.read(2, "output") == saved
    assert [a["late"] for a in card.read()["attempts"]] == [1, 1]
    past = card.read(1)
    assert past["output"] is None and not past["retryable"] and past["attempts"][0]["error"] == "TIMEOUT"
    with pytest.raises(ProjectError):
        card.read(1, "output")


def test_other_project_or_configuration_and_revocation(tmp_path):
    card, view = panel(tmp_path)
    flow, pid = card.flow, card.pid
    _, _, other = ready(flow, pid, "SU-O")
    with pytest.raises(ProjectError):
        Preview(flow, pid, other, card.rid).read()
    with pytest.raises(ProjectError):
        Preview(flow, flow.archive.ws.create("另一个")["project_id"], card.key, card.rid).read()
    flow.archive.revoke(pid, view["asset_id"])
    for image in [None, "original", "output"]:
        with pytest.raises(ProjectError):
            card.read(1, image)


def test_local_http_scope_and_retry(tmp_path):
    asyncio.run(local_http(tmp_path))


async def local_http(tmp_path):
    card, _ = panel(tmp_path, "RH-O", True)
    app = application([card], 8717, "test-only")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/api/0")).status_code == 403
        client.headers["X-Preview"] = "test-only"
        assert (await client.get("/api/0", headers={"Host": "other"})).status_code == 403
        assert (await client.get("/api/0", headers={"Sec-Fetch-Site": "cross-site"})).status_code == 403
        assert (await client.get("/api/count")).json() == 1
        for bad in ["-1", "1", "0?number=0", "0/1/output", "0/1/nonexistent"]:
            assert (await client.get("/api/"+bad)).status_code == 409
        assert (await client.get("/api/0/1/original")).content == card.read(1, "original")[1]
        url = "/api/0/1/retry"
        assert (await client.post(url)).status_code == 403
        assert (await client.post(url, headers={"Origin": "null"})).status_code == 403
        client.headers["Origin"] = ORIGIN
        assert (await client.post(url)).json()["selected"] == 2
        assert (await client.post(url)).status_code == 409
        assert (await client.get("/api/0/1/output")).status_code == 409
        result = await client.get("/api/0/2/output")
        assert result.headers["Cache-Control"] == "no-store"
        assert result.headers["Content-Type"] == "image/png"
        assert result.content == card.read(2, "output")[1]


@pytest.mark.parametrize("failed", [False, True])
def test_archive_is_read_only_and_still_checks_files(tmp_path, failed):
    card, view = panel(tmp_path, failed=failed)
    ws, pid = card.flow.archive.ws, card.pid
    _, _, other = ready(card.flow, pid, "SU-O")
    normal_path = ws.scope(pid, "files") / view["normalization"]["asset_id"]
    expected = card.read(1, "original")
    ws.update(pid, expected=ws.open(pid)["updated_at"], archive=True)
    assert card.read()["archived"] and not card.read()["retryable"]
    assert card.read(1, "original") == expected
    if not failed:
        assert card.read(1, "output")[0]["role"] == "output"
    with pytest.raises(ProjectError):
        card.retry(1)
    with pytest.raises(ProjectError):
        Preview(card.flow, pid, other, card.rid).read()
    normal_path.write_bytes(b"broken")
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        card.read(1, "original")


@pytest.mark.parametrize("failed", [False, True])
def test_previous_capability_is_view_only(tmp_path, monkeypatch, failed):
    card, view = panel(tmp_path, failed=failed)
    original = card.read(1, "original")
    output = None if failed else card.read(1, "output")
    old = w.capability

    def upgraded():
        cap = old()
        cap["model"]["revision"] = "2027.1"
        return cap

    monkeypatch.setattr(w, "capability", upgraded)
    state = card.read()
    assert state["stale"] and not state["archived"] and not state["retryable"]
    assert original == card.read(1, "original")
    if output:
        assert output == card.read(1, "output")
    with pytest.raises(ProjectError):
        card.retry(1)
    card.flow.archive.revoke(card.pid, view["asset_id"])
    for image in [None, "original", "output"]:
        with pytest.raises(ProjectError):
            card.read(1, image)


@pytest.mark.parametrize("failed", [False, True])
def test_previous_capability_id_after_restart(tmp_path, monkeypatch, failed):
    card, view = panel(tmp_path, "SU-O", failed)
    original = card.read(1, "original")
    output = None if failed else card.read(1, "output")
    monkeypatch.setattr(w, "CID", "cap_newimage01")
    card.flow = w.Workflow(Projects(tmp_path).for_owner("local"))
    state = card.read()
    assert state["stale"] and not state["archived"] and not state["retryable"]
    assert original == card.read(1, "original")
    if output:
        assert output == card.read(1, "output")
    with pytest.raises(ProjectError):
        card.retry(1)
    with pytest.raises(ProjectError):
        card.flow.submit(card.pid, card.key, "again")
    card.flow.archive.revoke(card.pid, view["asset_id"])
    for image in [None, "original", "output"]:
        with pytest.raises(ProjectError):
            card.read(1, image)


@pytest.mark.parametrize("change", ["compiler", "archived", "missing", "invalid"])
def test_no_unverified_fallback(tmp_path, monkeypatch, change):
    from packages.A.R02b import compiler

    card, _ = panel(tmp_path)
    flow, pid = card.flow, card.pid
    ws = flow.archive.ws
    if change == "missing":
        monkeypatch.setattr(w, "CID", "cap_newimage01")
        with ws.store.engine.begin() as db:
            db.exec_driver_sql("DELETE FROM templates WHERE project_id=?", (pid,))
    elif change == "invalid":
        def invalid(*args):
            raise ProjectError("PARAMETER_INVALID")
        monkeypatch.setattr(flow, "_bound", invalid)
    else:
        if change == "archived":
            ws.update(pid, expected=ws.open(pid)["updated_at"], archive=True)
        monkeypatch.setattr(compiler, "COMPILER", dict(compiler.COMPILER, version="2.0.0"))
    for image in [None, "original", "output"]:
        with pytest.raises(ProjectError):
            card.read(1, image)

    async def check():
        app = application([card], 8717, "test-only")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as c:
            c.headers.update({"X-Preview": "test-only", "Origin": ORIGIN})
            for path in ["0", "0/1/original", "0/1/output"]:
                denied = await c.get("/api/" + path)
                assert denied.status_code == 409 and not denied.content
            assert (await c.post("/api/0/1/retry")).status_code == 409
    asyncio.run(check())


def test_pinned_parent_and_child_with_new_capability_id(tmp_path, monkeypatch):
    from packages.A.R02b import compiler
    from packages.A.R17c.test_reopen import prepared, Version

    h, pid, parent, child = prepared(tmp_path)
    images = [Version(h.flow, pid, vid).read(1, "output") for vid in (parent, child)]
    monkeypatch.setattr(w, "CID", "cap_newimage01")
    monkeypatch.setattr(w, "simulate", lambda *_: pytest.fail("不得重跑历史"))
    flow = w.Workflow(Projects(tmp_path).for_owner("local"))
    for vid, expected in zip((parent, child), images, strict=True):
        version = Version(flow, pid, vid)
        state = version.read()
        assert state["version"] == vid and state["stale"] and not state["retryable"]
        assert version.read(1, "output") == expected
    monkeypatch.setattr(compiler, "COMPILER", dict(compiler.COMPILER, version="2.0.0"))
    with pytest.raises(ProjectError):
        Version(flow, pid, child).read()
