from concurrent.futures import ThreadPoolExecutor
import pytest
import asyncio
import json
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
    assert state["original_sha256"] == original[0]["sha256"]
    assert state["output_sha256"] == row["sha256"]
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
    assert past["output_sha256"] is None
    assert card.read()["output_sha256"] == saved[0]["sha256"]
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


@pytest.mark.parametrize("mode", ["current", "archived", "previous"])
@pytest.mark.parametrize("path,role", [
    ("", "original"), ("/1/original", "original"), ("/1/output", "original"),
    ("", "normalized"), ("/1/original", "normalized"), ("/1/output", "normalized"),
    ("", "output"), ("/1/output", "output"),
])
def test_preview_window(tmp_path, monkeypatch, mode, path, role):
    from datetime import datetime, timezone
    from packages.A.R16c import archive

    card, view = panel(tmp_path, "SU-O")
    pid, ws = card.pid, card.flow.archive.ws
    output = card.read(1, "output")[0]
    aid = {"original": view["asset_id"], "normalized": view["normalization"]["asset_id"],
           "output": output["asset_id"]}[role]

    class Clock(datetime):
        instant = datetime(2029, 12, 31, 23, 59, 59, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    if role == "normalized":
        with ws.store.engine.begin() as db:
            changed = db.exec_driver_sql(
                "UPDATE assets SET record=json_set(record,'$.rights.expires_at',?) "
                "WHERE project_id=? AND asset_id=?", ("2030-01-01T00:00:00Z", pid, aid))
            assert changed.rowcount == 1
        monkeypatch.setattr(archive, "datetime", Clock)
    if mode == "archived":
        ws.update(pid, expected=ws.open(pid)["updated_at"], archive=True)
    if mode == "previous":
        monkeypatch.setattr(w, "CID", "cap_newimage01")
    read = card._read
    completed = []

    def intervene(*args):
        result = read(*args)
        if not completed:
            if role == "normalized":
                Clock.instant = datetime(2030, 1, 1, tzinfo=timezone.utc)
            else:
                card.flow.archive.revoke(pid, aid)
            completed.append(True)
        return result

    async def check():
        app = application([card], 8717, "test-only")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as c:
            c.headers["X-Preview"] = "test-only"
            assert (await c.get("/api/0"+path)).status_code == 200
            monkeypatch.setattr(card, "_read", intervene)
            reply = await c.get("/api/0"+path)
            assert completed == [True]
            assert reply.status_code == 409 and not reply.content
            assert reply.headers["cache-control"] == "no-store"
            denied = await c.get("/api/0"+path)
            assert denied.status_code == 409 and not denied.content
    asyncio.run(check())


@pytest.mark.parametrize("trigger", ["status", "retry"])
def test_preview_window_late_receipt(tmp_path, monkeypatch, trigger):
    card, _ = panel(tmp_path, "RH-P", True)
    bound = card.flow._bound(card.pid, card.key)
    read = card._read
    completed = []

    def intervene(*args):
        result = read(*args)
        if not completed:
            bound.receive(card.pid, card.rid, 1, "late-preview", png=b"invalid")
            completed.append(True)
        return result

    monkeypatch.setattr(card, "_read", intervene)
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
        card.read() if trigger == "status" else card.retry(1)
    assert completed == [True]
    state = card.read()
    assert state["selected"] == 1 and state["retryable"] and state["attempts"][0]["late"] == 1
    assert card.retry(1)["effective"] == 2
    assert len(card.read()["attempts"]) == 2


def test_preview_window_final_check(tmp_path, monkeypatch):
    from packages.A.R17b import preview

    card, view = panel(tmp_path)
    original = preview.check_rights
    checks = []

    def commit_during_check(rights):
        original(rights)
        checks.append(True)
        if len(checks) == 3:
            card.flow.archive.revoke(card.pid, view["asset_id"])

    monkeypatch.setattr(preview, "check_rights", commit_during_check)
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
        card.read(1, "output")
    assert len(checks) == 3
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        card.read()


def test_preview_window_read_only(tmp_path):
    card, _ = panel(tmp_path)
    expected = card.read(1, "output")
    card.flow = w.Workflow(Projects(tmp_path, read_only=True).for_owner("local"))
    assert card.read(1, "output") == expected
    assert not card.read()["retryable"]


@pytest.mark.parametrize("interruption", ["late", "revoked"])
def test_preview_window_after_retry(tmp_path, monkeypatch, interruption):
    card, view = panel(tmp_path, "SU-P", True)
    read = card._read
    bound = card.flow._bound(card.pid, card.key)
    completed = []

    def after_success(*args):
        result = read(*args)
        if isinstance(result, dict) and result["effective"] == 2 and not completed:
            if interruption == "late":
                bound.receive(card.pid, card.rid, 1, "late-after-retry", png=b"invalid")
            else:
                card.flow.archive.revoke(card.pid, view["asset_id"])
            completed.append(True)
        return result

    monkeypatch.setattr(card, "_read", after_success)

    async def check():
        app = application([card], 8717, "test-only")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as c:
            c.headers.update({"X-Preview": "test-only", "Origin": ORIGIN})
            url = "/api/0/1/retry"
            response = await c.post(url)
            assert completed == [True] and response.status_code == 409 and not response.content
            assert (await c.post(url)).status_code == 409
            state = await c.get("/api/0")
            image = await c.get("/api/0/2/output")
            if interruption == "revoked":
                assert all(r.status_code == 409 and not r.content for r in (state, image))
            else:
                latest = state.json()
                assert latest["effective"] == 2 and len(latest["attempts"]) == 2
                assert latest["attempts"][0]["late"] == 1 and not latest["retryable"]
                assert image.status_code == 200 and image.content == card.read(2, "output")[1]

    asyncio.run(check())


@pytest.mark.parametrize("progress", ["running", "succeeded"])
def test_retry_response_cannot_claim_a_later_attempt(tmp_path, monkeypatch, progress):
    card, _ = panel(tmp_path, "RH-P", True)
    flow, pid, key, rid = card.flow, card.pid, card.key, card.rid
    simulate = w.simulate
    advanced = []

    def during_second(data, request):
        if not advanced:
            # 计算还未返回，另一执行者先结算超时并认领下一次。
            jobs = flow._bound(pid, key)
            jobs.receive(pid, rid, 2, "timeout-second", error=w.failure())
            flow.retry(pid, key, rid, 2)
            advanced.append(3)
            if progress == "succeeded":
                flow.execute(pid, key, rid, 3)
        return simulate(data, request)

    monkeypatch.setattr(w, "simulate", during_second)

    async def check():
        app = application([card], 8717, "test-only")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as c:
            c.headers.update({"X-Preview": "test-only", "Origin": ORIGIN})
            url = "/api/0/1/retry"
            response = await c.post(url)
            assert advanced == [3] and response.status_code == 409 and not response.content
            assert (await c.post(url)).status_code == 409
            assert (await c.get("/api/0/2/output")).status_code == 409
            latest = (await c.get("/api/0")).json()
            assert len(latest["attempts"]) == latest["selected"] == 3
            assert latest["attempts"][1]["late"] == 1
            assert latest["attempts"][1]["error"] == "TIMEOUT"
            assert latest["attempts"][2]["status"] == progress
            assert latest["effective"] == (3 if progress == "succeeded" else None)
            assert (await c.get("/api/0/3/output")).status_code == (200 if progress == "succeeded" else 409)

    asyncio.run(check())


@pytest.mark.parametrize("mode", ["active", "archived", "stale", "retry"])
@pytest.mark.parametrize("field", ["seed", "brief"])
def test_integral_request_types_before_preview(tmp_path, monkeypatch, mode, field):
    card, _ = panel(tmp_path, failed=mode == "retry")
    ws = card.flow.archive.ws
    try:
        if mode == "archived":
            ws.update(card.pid, expected=ws.open(card.pid)["updated_at"], archive=True)
        if mode == "stale":
            monkeypatch.setattr(w, "CID", "cap_anothermock01")
        assert card.read()["retryable"] == (mode == "retry")
        with ws.store.engine.begin() as db:
            raw = db.exec_driver_sql("SELECT record FROM runs WHERE run_id=?", (card.rid,)).scalar_one()
            item = json.loads(raw)
            request = item["run"]["request"]
            if field == "seed":
                request["settings"][0]["value"] = 42.0
            else:
                request["brief"]["version"] = 1.0
            assert w.digest(request) == item["run"]["request_sha256"]
            changed = json.dumps(item)
            assert db.exec_driver_sql("UPDATE runs SET record=? WHERE run_id=?", (changed, card.rid)).rowcount == 1
        for read in (card.read, lambda: card.read(1, "original"),
                     lambda: card.retry(1) if mode == "retry" else card.read(1, "output")):
            with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
                read()
        with ws.store.engine.connect() as db:
            assert db.exec_driver_sql("SELECT record FROM runs WHERE run_id=?", (card.rid,)).scalar_one() == changed
    finally:
        ws.store.engine.dispose()


@pytest.mark.parametrize("url", ["/api/0?number=private-draft", "/api/private-draft",
                                  "/api/0/private-draft/output", "/api/compare/0/private-draft/summary"])
def test_preview_failure_has_no_input_echo(url):
    async def check():
        client = httpx.ASGITransport(app=application([], 8717, "test-only"))
        async with httpx.AsyncClient(transport=client, base_url=ORIGIN) as local:
            assert (await local.get(url)).status_code == 403
            res = await local.get(url, headers={"X-Preview": "test-only"})
            assert res.status_code == 422
            assert not res.content and res.headers["cache-control"] == "no-store"
    asyncio.run(check())


@pytest.mark.parametrize("route", ["", "/1/original", "/1/output", "/1/retry"])
def test_preview_failure_on_unreadable_run(tmp_path, route):
    card, _ = panel(tmp_path, "SU-O", True)
    engine = card.flow.archive.ws.store.engine

    async def check():
        app = application([card], 8717, "test-only")
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as local:
            local.headers.update({"Origin": ORIGIN, "X-Preview": "test-only"})
            with engine.begin() as db:
                saved = db.exec_driver_sql("SELECT record FROM runs WHERE run_id=?", (card.rid,)).scalar_one()
                assert db.exec_driver_sql("UPDATE runs SET record=CAST(x'ff' AS TEXT) WHERE run_id=?",
                                          (card.rid,)).rowcount == 1
            method = "POST" if route.endswith("retry") else "GET"
            res = await local.request(method, "/api/0" + route)
            with engine.begin() as db:
                assert db.exec_driver_sql("SELECT hex(record) FROM runs WHERE run_id=?",
                                          (card.rid,)).scalar_one() == "FF"
                db.exec_driver_sql("UPDATE runs SET record=? WHERE run_id=?", (saved, card.rid))
            refreshed = (await local.get("/api/0")).json()
            assert refreshed["selected"] == 1 and refreshed["retryable"]
            assert res.status_code == 503
            assert not res.content and res.headers["cache-control"] == "no-store"
    try:
        asyncio.run(check())
    finally:
        engine.dispose()


def test_preview_failure_after_retry_commit_is_read_back_once(tmp_path, monkeypatch):
    card, _ = panel(tmp_path, "RH-P", True)
    retry = card.retry
    committed = []

    def interrupted(expected):
        committed.append(retry(expected)["selected"])
        raise OSError("unavailable after write")

    monkeypatch.setattr(card, "retry", interrupted)

    async def check():
        app = application([card], 8717, "test-only")
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as local:
            local.headers.update({"Origin": ORIGIN, "X-Preview": "test-only"})
            response = await local.post("/api/0/1/retry")
            for _ in range(2):
                row = (await local.get("/api/0")).json()
                assert row["effective"] == row["selected"] == 2 and not row["retryable"]
            assert committed == [2]
            assert response.status_code == 503
            assert not response.content and response.headers["cache-control"] == "no-store"
    try:
        asyncio.run(check())
    finally:
        card.flow.archive.ws.store.engine.dispose()


@pytest.mark.parametrize("damage", [
    "missing", "blank", "duplicate", "status", "output", "cross",
    "winner", "result", "origin", "prior", "repeat_id", "schema",
])
def test_preview_checks_whole_attempt_history_before_display(tmp_path, damage):
    card, _ = panel(tmp_path, "SU-O", True)
    pid, rid = card.pid, card.rid
    ws = card.flow.archive.ws
    if damage not in ("missing", "blank", "duplicate", "status", "output"):
        assert card.retry(1)["selected"] == 2
    ledger = card.flow._bound(pid, card.key)
    item = ledger.read(pid, rid)
    run = item["run"]
    first, last = run["attempts"][0], run["attempts"][-1]
    if damage == "missing":
        first["receipt_id"] = None
    elif damage == "blank":
        first["receipt_id"] = " "
    elif damage == "duplicate":
        first["late_receipt_ids"] = ["late", "late"]
    elif damage == "status":
        run["status"] = "running"
    elif damage == "output":
        item["output"] = {}
    elif damage == "cross":
        first["late_receipt_ids"] = [last["receipt_id"]]
    elif damage == "winner":
        run["effective_attempt_no"] = 2.0
    elif damage == "result":
        item["result"]["attempt_no"] = 1
    elif damage == "origin":
        item["output"]["origin"]["run_id"] = "run_" + "f" * 24
    elif damage == "prior":
        first["status"] = "succeeded"
        first["error"] = None
    elif damage == "repeat_id":
        last["attempt_id"] = first["attempt_id"]
    else:
        last["unexpected"] = True
    raw = json.dumps(item)
    with ws.store.engine.begin() as db:
        assert db.exec_driver_sql("UPDATE runs SET record=? WHERE project_id=? AND run_id=?",
                                  (raw, pid, rid)).rowcount == 1
    for action in (lambda: card.read(1, "original"), lambda: card.read(1),
                   card.read, lambda: card.retry(1)):
        with pytest.raises(ProjectError):
            action()
    with ws.store.engine.connect() as db:
        assert db.exec_driver_sql("SELECT record FROM runs WHERE project_id=? AND run_id=?",
                                  (pid, rid)).scalar_one() == raw


def test_preview_accepts_repeated_own_receipt_once(tmp_path):
    card, _ = panel(tmp_path, "RH-O", True)
    ledger = card.flow._bound(card.pid, card.key)
    for _ in range(2):
        ledger.receive(card.pid, card.rid, 1, "timeout", error=w.failure())
    state = card.read(1)
    assert state["retryable"] and state["attempts"][0]["late"] == 1
    assert card.retry(1)["effective"] == 2
    assert card.read(1)["output"] is None


@pytest.mark.parametrize("case", ["RH-P", "RH-O", "SU-P", "SU-O"])
@pytest.mark.parametrize("failed", [False, True])
def test_original_rechecks_registration_after_binding(tmp_path, monkeypatch, case, failed):
    from copy import deepcopy

    card, original = panel(tmp_path, case, failed)
    archive = card.flow.archive
    try:
        expected = card.read(1, "original")

        # 配置保留先前的读取器。只改任务绑定后的登记读回，保留原图和视图号。
        blank, replaced, camera = [deepcopy(original) for _ in range(3)]
        blank["verification"]["registration_ref"] = "\u200b\u2060"
        replaced["verification"]["registration_ref"] += "-new"
        field = "vertical_fov_deg" if case.endswith("-P") else "parallel_height"
        camera["camera"][field] *= 0.9
        for view in (blank, replaced, camera):
            with monkeypatch.context() as m:
                m.setattr(archive, "view", lambda *_, current=view: deepcopy(current))
                with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
                    card.read(1, "original")
        assert card.read(1, "original") == expected
    finally:
        archive.ws.store.engine.dispose()


@pytest.mark.parametrize("state,path", [
    ("active", "/api/0/1/output"), ("archived", "/api/0/1/original"),
    ("stale", "/api/0"), ("failed", "/api/0"),
])
def test_changed_snapshot_after_preview(tmp_path, monkeypatch, state, path):
    card, _ = panel(tmp_path, "SU-O", failed=state == "failed")
    ws = card.flow.archive.ws
    target = ws.scope(card.pid, "tasks") / (card.key + ".json")
    initial = target.read_bytes()
    if state == "archived":
        ws.update(card.pid, expected=ws.open(card.pid)["updated_at"], archive=True)
    if state == "stale":
        monkeypatch.setattr(w, "CID", "cap_newimage01")
    read = card._read
    changed = []

    def during(*args):
        value = read(*args)
        if state in ("active", "stale"):
            target.write_bytes(initial[:-1] + b" ")
        else:
            target.unlink()
        changed.append(True)
        return value

    async def check():
        app = application([card], 8717, "test-only")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                     headers={"X-Preview": "test-only"}, trust_env=False) as client:
            with monkeypatch.context() as patch:
                patch.setattr(card, "_read", during)
                reply = await client.get(path)
            assert changed == [True]
            assert reply.status_code == 409 and not reply.content
            assert reply.headers["cache-control"] == "no-store"
            target.write_bytes(initial)
            recovered = await client.get(path)
            assert recovered.status_code == 200 and recovered.content
            if state == "failed":
                assert recovered.json()["retryable"] is True

    try:
        asyncio.run(check())
    finally:
        ws.store.engine.dispose()
