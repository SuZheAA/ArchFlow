import asyncio
import json
from copy import deepcopy
from hashlib import sha256

import httpx
import pytest

from packages.A.R02b.compiler import digest
from packages.A.R04c.test_workflow import project, ready, w
from packages.A.R16e.jobs import Jobs
from packages.A.R17b.studio import studio

ORIGIN = "http://127.0.0.1:8731"
AUTH = {"Origin": ORIGIN, "X-Preview": "only-for-tests"}


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)


def case(root, kind="RH-P"):
    flow, pid = project(root)
    view, _, key = ready(flow, pid, kind)
    app = studio(flow, pid, [key], 8731, AUTH["X-Preview"])
    return flow, pid, view, key, app


def body(key, seed=0):
    return dict(source=0, seed=seed, configuration=key, confirmed=True)


@pytest.mark.parametrize("kind,field,seed", [
    ("RH-P", "vertical_fov_deg", 42),
    ("SU-O", "parallel_height", 401),
])
def test_camera_changes_after_confirmation(tmp_path, monkeypatch, kind, field, seed):
    flow, pid, view, key, app = case(tmp_path, kind)
    ws = flow.archive.ws
    configure = flow.configure
    changed = deepcopy(view)
    changed["camera"][field] *= 0.9
    calls = []

    def replace_registration(record):
        with ws.store.engine.begin() as db:
            assert db.exec_driver_sql(
                "UPDATE source_views SET record=?,sha256=? WHERE project_id=? AND view_id=?",
                (json.dumps(record), digest(record), pid, view["source_view_id"])).rowcount == 1

    def during_configure(*args):
        # 标识、原图与标准图都未改变。新相机单独核验也合法。
        replace_registration(changed)
        new = configure(*args)
        assert flow.configs.load(pid, new)["reference"]["view"] == changed
        calls.append(new)
        return new

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            with monkeypatch.context() as patch:
                patch.setattr(flow, "configure", during_configure)
                reply = await c.post("/api/studio/submit", json=body(key, seed))
            assert len(calls) == 1 and calls[0] != key
            assert reply.status_code == 409 and not reply.content
            assert reply.headers["cache-control"] == "no-store"
            assert not Jobs(ws).list(pid)
            replace_registration(view)
            ok = (await c.post("/api/studio/submit", json=body(key, seed))).json()
            assert ok["created"] and ok["status"] == "succeeded" and ok["slot"] == 0
            assert ok["configuration"] != calls[0]
            assert (ok["configuration"] == key) == (seed == 42)

    asyncio.run(check())


def test_wrong_seed_must_not_reuse_existing_task(tmp_path, monkeypatch):
    flow, pid, _, key, app = case(tmp_path)

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            first = (await c.post("/api/studio/submit", json=body(key, 42))).json()
            assert first["created"] and first["configuration"] == key
            prior = Jobs(flow.archive.ws).list(pid)
            with monkeypatch.context() as patch:
                patch.setattr(flow, "configure", lambda *args: key)
                wrong = await c.post("/api/studio/submit", json=body(key, 43))
            assert wrong.status_code == 409 and not wrong.content
            assert Jobs(flow.archive.ws).list(pid) == prior
            again = (await c.post("/api/studio/submit", json=body(key, 42))).json()
            assert not again["created"] and again["run"] == first["run"]

    asyncio.run(check())


@pytest.mark.parametrize("kind", ["RH-P", "RH-O", "SU-P", "SU-O"])
def test_run_reopen_and_revoke(tmp_path, kind):
    flow, pid, view, key, app = case(tmp_path, kind)

    async def check():
        async with client(app) as c:
            assert (await c.get("/api/studio/sources")).status_code == 403
            c.headers.update(AUTH)
            meta = (await c.get("/api/studio/source?index=0")).json()
            assert meta["configuration"] == key and meta["seed"] == 42
            assert meta["prompt"] == flow.configs.load(pid, key)["request"]["prompt"]["positive"]
            original = await c.get("/api/studio/image?index=0")
            assert original.headers["cache-control"] == "no-store"
            assert sha256(original.content).hexdigest() == meta["sha256"]
            replies = await asyncio.gather(*(c.post("/api/studio/submit", json=body(key)) for _ in range(3)))
            rows = [r.json() for r in replies]
            assert sum(r["created"] for r in rows) == 1
            assert {r["slot"] for r in rows} == {0}
            assert len({r["run"] for r in rows}) == 1
            assert all(r["simulated"] and r["status"] == "succeeded" for r in rows)
            assert (await c.get("/api/0/1/original")).content == original.content
            assert (await c.get("/api/0/1/output")).content.startswith(b"\x89PNG")
            changed = (await c.post("/api/studio/submit", json=body(key, 2**32-1))).json()
            assert changed["slot"] == 1 and changed["run"] != rows[0]["run"]
            assert (await c.get("/api/1")).json()["run"] == changed["run"]
        other = studio(flow, pid, [key], 8731, AUTH["X-Preview"])
        async with client(other) as c:
            c.headers.update(AUTH)
            again = (await c.post("/api/studio/submit", json=body(key))).json()
            assert not again["created"] and again["run"] == rows[0]["run"]
            flow.archive.revoke(pid, view["asset_id"])
            for path in ("studio/image?index=0", "studio/source?index=0", "0/1/output"):
                assert (await c.get("/api/" + path)).status_code == 409
            assert (await c.post("/api/studio/submit", json=body(key, 7))).status_code == 409
            assert len(Jobs(flow.archive.ws).list(pid)) == 2
    asyncio.run(check())


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_nonfinite_is_rejected_without_echo(tmp_path, number):
    flow, pid, _, key, app = case(tmp_path)

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            raw = '{"source":0,"seed":' + number + ',"configuration":"' + key + '","confirmed":true}'
            resp = await c.post("/api/studio/submit", content=raw, headers={"Content-Type": "application/json"})
            assert resp.status_code == 422 and not resp.content
            assert resp.headers["cache-control"] == "no-store"
            assert not Jobs(flow.archive.ws).list(pid)
    asyncio.run(check())


def test_existing_running_snapshot_identifies_exact_attempt(tmp_path):
    from packages.A.R04c.recover import confirm

    flow, pid, _, key, app = case(tmp_path)
    item, created = flow.submit(pid, key, "studio-" + key)
    rid = item["run"]["run_id"]
    assert created

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            async def current():
                return (await c.post("/api/studio/submit", json=body(key, 42))).json()
            first = await current()
            assert first["status"] == "running" and not first["created"]
            assert first["run"] == rid and first["configuration"] == key
            assert first["project"] == pid and first["attempt"] == 1
            confirm(flow, pid, key, rid, 1)
            failed = await current()
            assert failed["status"] == "failed" and "project" not in failed
            flow.retry(pid, key, rid, 1)
            again = await current()
            assert again == dict(first, attempt=2)
            flow.execute(pid, key, rid, 2)
            done = await current()
            assert done["status"] == "succeeded" and "project" not in done
            assert len(Jobs(flow.archive.ws).list(pid)) == 1
    asyncio.run(check())


def test_reject_unbound_and_unconfirmed(tmp_path):
    flow, pid, _, key, app = case(tmp_path)

    async def check():
        async with client(app) as c:
            path = "/api/studio/submit"
            for headers in ({}, {"X-Preview": AUTH["X-Preview"]}, dict(AUTH, Origin="https://example.invalid"),
                            dict(AUTH, Host="localhost"), dict(AUTH, **{"Sec-Fetch-Site": "cross-site"})):
                assert (await c.post(path, json=body(key), headers=headers)).status_code == 403
            c.headers.update(AUTH)
            for override in ({"source": 1}, {"configuration": "0"*64}, {"confirmed": False}):
                assert (await c.post(path, json=dict(body(key), **override))).status_code == 409
            for override in ({"seed": True}, {"seed": -1}, {"seed": 2**32}, {"seed": "1"},
                             {"confirmed": 1}, {"model": "other"}, {"project_id": pid}):
                assert (await c.post(path, json=dict(body(key), **override))).status_code == 422
            assert (await c.get("/api/studio/source?index=-1")).status_code == 409
            assert not Jobs(flow.archive.ws).list(pid)
    asyncio.run(check())


def test_failed_run_stays_visible_and_retries_once(tmp_path, monkeypatch):
    flow, pid, _, key, app = case(tmp_path)

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            with monkeypatch.context() as m:
                def fail(*args):
                    raise MemoryError()
                m.setattr(w, "simulate", fail)
                row = (await c.post("/api/studio/submit", json=body(key))).json()
            assert row["status"] == "failed"
            assert (await c.get("/api/0")).json()["attempts"][0]["error"] == "OUT_OF_MEMORY"
            saved = (await c.post("/api/0/1/retry")).json()
            assert saved["effective"] == 2 and not saved["retryable"]
            assert (await c.post("/api/0/1/retry")).status_code == 409
            assert len(Jobs(flow.archive.ws).list(pid)) == 1
    asyncio.run(check())


def test_cannot_mix_project_or_confirm_other_view(tmp_path):
    flow, pid, _, key, _ = case(tmp_path)
    _, _, second = ready(flow, pid, "SU-O")
    other = flow.archive.ws.create("隔离")["project_id"]

    async def check():
        async with client(studio(flow, pid, [key, second], 8731, AUTH["X-Preview"])) as c:
            c.headers.update(AUTH)
            assert (await c.post("/api/studio/submit", json=body(second))).status_code == 409
            assert (await c.get("/api/studio/sources")).json() == 2
        async with client(studio(flow, other, [key], 8731, AUTH["X-Preview"])) as c:
            c.headers.update(AUTH)
            assert (await c.get("/api/studio/image?index=0")).status_code == 409
            assert (await c.post("/api/studio/submit", json=body(key))).status_code == 409
        assert not Jobs(flow.archive.ws).list(pid)
        assert not Jobs(flow.archive.ws).list(other)

    asyncio.run(check())


def test_cli_requires_deliberate_local_write(tmp_path, monkeypatch, capsys):
    from packages.A.R17b.studio import main
    import json
    import sys
    import uvicorn

    flow, pid, _, key, _ = case(tmp_path / "isolated")
    item, _ = flow.submit(pid, key, "initial")
    (tmp_path / "entry.json").write_text(json.dumps(dict(record=item, configuration=key)), encoding="utf-8")
    called = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: called.append(options))
    args = ["studio", str(tmp_path), "entry.json"]
    flag = "--allow-simulated-write"
    for argv in [args, args + ["--allow"], args + [flag, "--port", "2"],
                 args[:-1] + ["../entry.json", flag]]:
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 2
        assert not called
    monkeypatch.setattr(sys, "argv", args + [flag])
    main()
    assert len(called) == 1 and called[0]["host"] == "127.0.0.1"
    assert not called[0]["access_log"] and not called[0]["proxy_headers"]
    assert "/studio#" in capsys.readouterr().out
    assert Jobs(flow.archive.ws).list(pid) == [item]


@pytest.mark.parametrize("first_timeout", [False, True])
def test_recorded_permanent_failure_can_be_inspected(tmp_path, monkeypatch, first_timeout):
    flow, pid, _, key, app = case(tmp_path)

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            calls = []

            def stop(*args):
                calls.append(1)
                if first_timeout and len(calls) == 1:
                    raise MemoryError()
                raise w.ProjectError("SOURCE_MISMATCH")

            monkeypatch.setattr(w, "simulate", stop)
            posted = await c.post("/api/studio/submit", json=body(key))
            assert posted.status_code == 200 and posted.json()["status"] == "failed"
            if first_timeout:
                assert (await c.post("/api/0/1/retry")).status_code == 200
            state = (await c.get("/api/0")).json()
            n = 2 if first_timeout else 1
            assert state["selected"] == n and not state["retryable"] and not state["output"]
            assert state["attempts"][-1] == dict(number=n, status="failed", error="SOURCE_MISMATCH", late=0)
            assert (await c.post(f"/api/0/{n}/retry")).status_code == 409
            assert (await c.get(f"/api/0/{n}/output")).status_code == 409
            duplicate = (await c.post("/api/studio/submit", json=body(key))).json()
            assert not duplicate["created"] and duplicate["run"] == posted.json()["run"]
            assert len(calls) == n and len(Jobs(flow.archive.ws).list(pid)) == 1
    asyncio.run(check())


@pytest.mark.parametrize("fault", ["revoke", "before", "unrelated"])
def test_do_not_acknowledge_unverified_failure(tmp_path, monkeypatch, fault):
    flow, pid, view, key, app = case(tmp_path)

    def stop(*args):
        if fault == "revoke":
            flow.archive.revoke(pid, view["asset_id"])
        raise w.ProjectError("SOURCE_MISMATCH" if fault != "unrelated" else "PROJECT_MISMATCH")

    if fault == "before":
        monkeypatch.setattr(flow, "execute", stop)
    else:
        monkeypatch.setattr(w, "simulate", stop)

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            denied = await c.post("/api/studio/submit", json=body(key))
            assert denied.status_code == 409 and not denied.content
            assert (await c.get("/api/0")).status_code == 409
    asyncio.run(check())


@pytest.mark.parametrize("route", ["source", "image"])
@pytest.mark.parametrize("change", ["revoked", "expired", "archived"])
def test_source_window(tmp_path, monkeypatch, route, change):
    from datetime import datetime, timezone
    from packages.A.R16c import archive

    flow, pid, view, key, app = case(tmp_path, "SU-O")
    ws = flow.archive.ws
    target = view["normalization"]["asset_id"]
    if change == "expired":
        with ws.store.engine.begin() as db:
            changed = db.exec_driver_sql(
                "UPDATE assets SET record=json_set(record,'$.rights.expires_at',?) "
                "WHERE project_id=? AND asset_id=?", ("2030-01-01T00:00:00Z", pid, target))
            assert changed.rowcount == 1
    original = flow.configs.load
    done = []

    class Expired(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2030, 1, 1, tzinfo=timezone.utc).astimezone(tz)

    def load(*args):
        config = original(*args)
        if not done:
            if change == "revoked":
                flow.archive.revoke(pid, target)
            elif change == "expired":
                monkeypatch.setattr(archive, "datetime", Expired)
            else:
                ws.update(pid, expected=ws.open(pid)["updated_at"], archive=True)
            done.append(True)
        return config

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            path = "/api/studio/" + route + "?index=0"
            assert (await c.get(path)).status_code == 200
            monkeypatch.setattr(flow.configs, "load", load)
            response = await c.get(path)
            assert done == [True] and response.status_code == 409 and not response.content
            assert response.headers["cache-control"] == "no-store"
            assert (await c.get(path)).status_code == 409
            assert not Jobs(ws).list(pid)
    asyncio.run(check())
