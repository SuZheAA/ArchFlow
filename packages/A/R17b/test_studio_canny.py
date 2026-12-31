"""浏览器只能指定已登记的配置，不能交付任意条件图或本机路径。"""
import asyncio

import pytest

from packages.A.R02b import sdxl
from packages.A.R04c import sdxl_canny as cc
from packages.A.R04c.test_sdxl_canny import control
from packages.A.R04c.test_sdxl_check import receipt
from packages.A.R16b.projects import ProjectError
from packages.A.R16e.jobs import Jobs
from packages.A.R16f import sdxl_inputs
from packages.A.R17b.studio import studio
from packages.A.R17b.test_studio import AUTH, client
from packages.A.R17b.test_studio_draft import URL
from packages.A.R17b.test_studio_inputs import INPUT
from packages.A.R17b.test_studio_lengths import PATHS, fake
from packages.A.R17b.test_studio_templates import setup_project

CHECK = "/api/studio/sdxl-canny"


def test_pair(tmp_path, monkeypatch):
    flow, pid, keys, _ = setup_project(tmp_path)
    args = (flow, pid, keys, 8731, AUTH["X-Preview"])
    with pytest.raises(ProjectError):
        studio(*args, length_paths=PATHS, draft_preview=True, canny_preview=True)
    env = dict(length_paths=PATHS, draft_preview=True, input_preview=True)
    off = studio(*args, **env)
    app = studio(*args, **env, canny_preview=True)
    monkeypatch.setattr(sdxl, "_measure", fake)
    monkeypatch.setattr(sdxl_inputs, "inspect_inputs", receipt)
    calls = []

    def count(**kwargs):
        calls.append(True)
        return control(**kwargs)

    monkeypatch.setattr(cc, "inspect_control", count)

    async def run():
        async with client(off) as c:
            c.headers.update(AUTH)
            assert (await c.post(CHECK, json={})).status_code == 404
            assert "canny_preview" not in (await c.get("/api/studio/source?index=0")).json()
        async with client(app) as c:
            assert (await c.post(CHECK, json={})).status_code == 403
            c.headers.update(AUTH)
            meta = (await c.get("/api/studio/source?index=0")).json()
            assert meta["canny_preview"] is True
            source = dict(source=0, configuration=keys[0])
            params = dict(source, seed=42, strength=.6)
            plan = (await c.post(URL, json=params)).json()
            params.update(draft_sha256=plan["draft_sha256"])
            base = (await c.post(INPUT, json=params)).json()["record"]
            edge = await c.post("/api/studio/edges", json=dict(source, low=100, high=200, mode="overlay"))
            body = dict(params, input_receipt_sha256=base["receipt_sha256"],
                        low=100, high=200, edge_sha256=edge.headers["x-edge-sha256"])
            for bad in (dict(low=False), dict(high=32768), dict(low=1.5), dict(png="private"),
                        dict(model_dir="private"), dict(input_receipt_sha256="")):
                response = await c.post(CHECK, json=dict(body, **bad))
                assert response.status_code == 422 and not response.content
            for wrong in (dict(source=1), dict(configuration=keys[1]), dict(seed=7), dict(steps=20),
                          dict(edge_sha256=edge.headers["x-image-sha256"]), dict(draft_sha256="d"*64),
                          dict(input_receipt_sha256="f"*64), dict(high=100)):
                assert (await c.post(CHECK, json=dict(body, **wrong))).status_code == 409
            assert not calls
            response = await c.post(CHECK, json=body)
            record = response.json()["record"]
            assert record["edge_sha256"] == body["edge_sha256"]
            assert record["input_receipt_sha256"] == base["receipt_sha256"]
            assert record["edge_pixels"] == int(edge.headers["x-edge-pixels"])
            assert not record["inference"] and meta["prompt"] not in response.text

    asyncio.run(run())
    assert len(calls) == 1 and not Jobs(flow.archive.ws).list(pid)


@pytest.mark.parametrize("endpoint", [INPUT, CHECK])
def test_worker_stop_response(tmp_path, monkeypatch, endpoint):
    from packages.A.R02b.compiler import InvalidBrief

    flow, pid, keys, _ = setup_project(tmp_path)
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], length_paths=PATHS, draft_preview=True,
                 input_preview=True, canny_preview=True)
    calls = []

    def fail(*a, **kw):
        calls.append(True)
        raise InvalidBrief({"/worker": "private"})

    monkeypatch.setattr("packages.A.R04c.sdxl_check.verify", fail)
    monkeypatch.setattr(cc, "verify_canny", fail)

    async def run():
        async with client(app) as c:
            c.headers.update(AUTH)
            body = dict(source=0, configuration=keys[0], seed=42, strength=.6, draft_sha256="d"*64)
            if endpoint == CHECK:
                body.update(input_receipt_sha256="e"*64, edge_sha256="f"*64, low=100, high=200)
            stale = await c.post(endpoint, json=dict(body, seed=7))
            assert stale.status_code == 409 and "x-preprocess" not in stale.headers
            reply = await c.post(endpoint, json=body)
            assert reply.status_code == 503 and not reply.content
            assert reply.headers["x-preprocess"] == "stopped"
            assert reply.headers["cache-control"] == "no-store" and "private" not in str(reply.headers)

    asyncio.run(run())
    assert calls == [True] and not Jobs(flow.archive.ws).list(pid)


@pytest.mark.parametrize("endpoint", [INPUT, CHECK])
@pytest.mark.parametrize("phase", ["serial", "queued", "running"])
def test_admission_and_late_reply(tmp_path, monkeypatch, endpoint, phase):
    import json
    from threading import Event, Lock
    from packages.A.R16f import worker_guard as guard

    serial = Lock()
    monkeypatch.setattr("packages.A.R17b.studio.Lock", lambda: serial)
    flow, pid, keys, _ = setup_project(tmp_path)
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], length_paths=PATHS, draft_preview=True,
                 input_preview=True, canny_preview=True)
    body = dict(source=0, configuration=keys[0], seed=42, strength=.6, draft_sha256="d"*64)
    if endpoint == CHECK:
        body.update(input_receipt_sha256="e"*64, edge_sha256="f"*64, low=100, high=200)
    ref = flow.configs.load(pid, keys[0])["reference"]
    events = []
    entered, release = Event(), Event()

    def inspect(*a, **kw):
        def run(*unused):
            events.append("worker")
            if phase == "running":
                entered.set()
                assert release.wait(5)
            return dict(original_sha256=ref["original_sha256"], normalized_sha256=ref["normalized_sha256"],
                        result="late-output")
        if phase != "running":
            entered.set()
            assert release.wait(5)
        return guard.invoke(run, None, None)

    monkeypatch.setattr("packages.A.R04c.sdxl_check.verify", inspect)
    monkeypatch.setattr(cc, "verify_canny", inspect)

    async def exercise():
        async with client(app) as c:
            c.headers.update(AUTH)
            if phase == "serial":
                first = asyncio.create_task(c.post(endpoint, json=body))
                try:
                    assert await asyncio.to_thread(entered.wait, 3)
                    duplicate = asyncio.create_task(c.post(endpoint, json=body))
                    finished, _ = await asyncio.wait([duplicate], timeout=1)
                finally:
                    release.set()
                original, again = await asyncio.gather(first, duplicate)
                assert original.status_code == 200
                assert finished and again.status_code == 503 and not again.content
                assert again.headers["x-preprocess"] == "busy"
                assert events == ["worker"]
                return

            observed = asyncio.Event()
            disconnect = asyncio.Event()
            sent = []
            data = json.dumps(body).encode()
            headers = [(b"host", b"127.0.0.1:8731"), (b"content-type", b"application/json")]
            headers.extend((k.lower().encode(), v.encode()) for k, v in AUTH.items())
            scope = dict(type="http", method="POST", path=endpoint, scheme="http", headers=headers,
                         http_version="1.1", query_string=b"", server=("127.0.0.1", 8731))

            async def receive():
                nonlocal data
                if data:
                    payload, data = data, None
                    return {"type": "http.request", "body": payload, "more_body": False}
                await disconnect.wait()
                observed.set()
                return {"type": "http.disconnect"}

            async def send(message):
                sent.append(message)

            abandoned = asyncio.create_task(app(scope, receive, send))
            try:
                assert await asyncio.to_thread(entered.wait, 3)
                disconnect.set()
                await asyncio.wait_for(abandoned, 2)
                assert observed.is_set() and serial.locked()
                assert not any(m.get("body") or m.get("status") == 200 for m in sent)
                # HTTP 请求已经退出，同步工作仍持锁。此时的重复请求必须被拒绝。
                duplicate = await asyncio.wait_for(c.post(endpoint, json=body), 1)
                assert duplicate.status_code == 503 and not duplicate.content
                assert duplicate.headers["x-preprocess"] == "busy"
            finally:
                release.set()
            async with asyncio.timeout(2):
                while serial.locked():
                    await asyncio.sleep(.005)
            assert events == ([] if phase == "queued" else ["worker"])
            events.clear()
            assert (await c.post(endpoint, json=body)).status_code == 200
            assert events == ["worker"]

    asyncio.run(exercise())
    assert not Jobs(flow.archive.ws).list(pid)


@pytest.mark.parametrize("case", ["busy", "ordinary", "stopped", "changed"])
def test_tokenizer_cross_entry(tmp_path, monkeypatch, case):
    import subprocess
    from packages.A.R16f import worker_guard
    from packages.A.R04c.test_sdxl_canny import seen

    flow, pid, keys, _ = setup_project(tmp_path)
    opts = dict(length_paths=PATHS, draft_preview=True, input_preview=True, canny_preview=True)
    apps = [studio(flow, pid, keys, 8731, AUTH["X-Preview"], **opts) for _ in range(2)]
    base = dict(source=0, configuration=keys[0])
    params = dict(base, seed=42, strength=.6)
    edge = seen((flow, pid, keys[0], {}), 100, 200)
    calls = []
    failed = []

    def count(*args):
        calls.append(True)
        if failed and case in ("ordinary", "stopped"):
            failed.clear()
            raise subprocess.CalledProcessError(1 if case == "ordinary" else -1073741819, ["private"])
        return fake(*args)

    monkeypatch.setattr(sdxl, "_measure", count)
    monkeypatch.setattr(sdxl, "_tokenizer_stopped", False)
    monkeypatch.setattr(worker_guard, "_stopped", False)
    monkeypatch.setattr(sdxl_inputs, "inspect_inputs", receipt)
    monkeypatch.setattr(cc, "inspect_control", control)

    async def exercise():
        async with client(apps[0]) as one, client(apps[1]) as two:
            one.headers.update(AUTH)
            two.headers.update(AUTH)
            draft = (await one.post(URL, json=params)).json()
            inputs = dict(params, draft_sha256=draft["draft_sha256"])
            record = (await two.post(INPUT, json=inputs)).json()["record"]
            body = dict(inputs, **edge, input_receipt_sha256=record["receipt_sha256"])
            calls.clear()
            failed.append(True)
            if case == "busy":
                with sdxl._tokenizer_slot:
                    response = await one.post(CHECK, json=body)
                assert not calls and response.headers["x-tokenizer"] == "busy"
            elif case == "changed":
                response = await one.post(CHECK, json=dict(body, seed=7))
                assert not calls
            else:
                response = await one.post(CHECK, json=body)
                assert len(calls) == 1
            assert not response.content and "x-preprocess" not in response.headers
            if case in ("changed", "ordinary"):
                assert response.status_code == 409 and "x-tokenizer" not in response.headers
            else:
                assert response.status_code == 503
            calls.clear()
            length = await two.post("/api/studio/lengths", json=base)
            plan = await two.post(URL, json=params)
            image = await one.post(INPUT, json=inputs)
            pair = await two.post(CHECK, json=body)
            if case == "stopped":
                assert not calls
                for r in (response, length, plan, image, pair):
                    assert r.status_code == 503 and r.headers["x-tokenizer"] == "stopped"
                    assert not r.content and "x-preprocess" not in r.headers
            else:
                assert all(r.status_code == 200 for r in (length, plan, image, pair))
                assert plan.json()["draft_sha256"] == draft["draft_sha256"]
                assert image.json()["record"] == record
                assert pair.json()["record"]["input_receipt_sha256"] == record["receipt_sha256"]
            assert (await two.get("/api/studio/source?index=0")).status_code == 200

    try:
        asyncio.run(exercise())
        assert not worker_guard.stopped() and not Jobs(flow.archive.ws).list(pid)
    finally:
        flow.archive.ws.store.engine.dispose()


@pytest.mark.parametrize("stop", [True, False])
@pytest.mark.parametrize("endpoint,phase", [
    ("/api/studio/lengths", "handoff"), (URL, "handoff"),
    (INPUT, "handoff"), (CHECK, "handoff"),
    (INPUT, "reload"), (CHECK, "reload"),
])
def test_late_stop_response(tmp_path, monkeypatch, endpoint, phase, stop):
    """输入已验证，工作台最后一次重读或线程交接时仍可能停用。"""
    from threading import Event

    from packages.A.R04c import sdxl_check
    from packages.A.R16f import worker_guard
    from packages.A.R17b import studio_lengths

    flow, pid, keys, _ = setup_project(tmp_path)
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], length_paths=PATHS,
                 draft_preview=True, input_preview=True, canny_preview=True)
    monkeypatch.setattr(sdxl, "_measure", fake)
    monkeypatch.setattr(sdxl_inputs, "inspect_inputs", receipt)
    monkeypatch.setattr(cc, "inspect_control", control)
    stopped = Event()
    monkeypatch.setattr(worker_guard, "stopped", stopped.is_set)
    trace = []

    def visit(stage):
        trace.append(stage)
        if stop and stage == phase:
            stopped.set()

    def intercept(obj, name, stage):
        original = getattr(obj, name)

        def call(*args, **kwargs):
            result = original(*args, **kwargs)
            if stage == "verified" or trace:
                visit(stage)
            return result
        monkeypatch.setattr(obj, name, call)

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            source = dict(source=0, configuration=keys[0])
            body = source if endpoint == "/api/studio/lengths" else dict(source, seed=42, strength=.6)
            if endpoint in (INPUT, CHECK):
                draft = await c.post(URL, json=body)
                body.update(draft_sha256=draft.json()["draft_sha256"])
            if endpoint == CHECK:
                base = await c.post(INPUT, json=body)
                edge = await c.post("/api/studio/edges", json=dict(source, low=100, high=200, mode="overlay"))
                body.update(input_receipt_sha256=base.json()["record"]["receipt_sha256"],
                            low=100, high=200, edge_sha256=edge.headers["x-edge-sha256"])

            pool = studio_lengths.run_in_threadpool

            async def dispatch(fn):
                result = await pool(fn)
                visit("handoff")
                return result

            if phase == "reload":
                if endpoint == INPUT:
                    intercept(sdxl_check, "verify", "verified")
                else:
                    intercept(cc, "verify_canny", "verified")
                intercept(flow.configs, "load", "reload")
            monkeypatch.setattr(studio_lengths, "run_in_threadpool", dispatch)
            reply = await c.post(endpoint, json=body)
            assert trace == (["verified", "reload", "handoff"] if phase == "reload" else ["handoff"])
            assert not Jobs(flow.archive.ws).list(pid)
            if stop:
                assert reply.status_code == 503 and not reply.content
                assert reply.headers["x-preprocess"] == "stopped"
                assert reply.headers["cache-control"] == "no-store"
            else:
                assert reply.status_code == 200 and reply.json()["source"] == 0

    try:
        asyncio.run(check())
    finally:
        flow.archive.ws.store.engine.dispose()
