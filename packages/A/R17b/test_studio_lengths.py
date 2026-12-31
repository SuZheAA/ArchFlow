"""校样长度预览只核对已点名的配置，不受理外部提示、文件或解释器。"""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from packages.A.R02b import sdxl
from packages.A.R08a.history import MIGRATIONS
from packages.A.R16e.jobs import Jobs
from packages.A.R17b.studio import studio
from packages.A.R17b.test_studio import AUTH, client
from packages.A.R17b.test_studio_templates import setup_project

PATHS = (Path("fixture-python"), Path("fixture-model"))
URL = "/api/studio/lengths"


def fake(python, model, texts):
    assert (python, model) == PATHS
    return {sub: [[49406] + [1] * (76 if "水彩画" in t and sub == "tokenizer_2" else 75) + [49407]
                  for t in texts] for sub in ("tokenizer", "tokenizer_2")}


def test_lengths_opt_in_and_binding(tmp_path, monkeypatch):
    flow, pid, keys, alt = setup_project(tmp_path)
    jobs = Jobs(flow.archive.ws)
    before = jobs.list(pid)
    invoked = []

    def measure(*args):
        invoked.append(True)
        return fake(*args)

    monkeypatch.setattr(sdxl, "_measure", measure)
    default = studio(flow, pid, keys, 8731, AUTH["X-Preview"])
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"],
                 also_configurations=[(keys[0], alt)], length_paths=PATHS)

    async def check():
        body = dict(source=2, configuration=alt)
        async with client(default) as c:
            c.headers.update(AUTH)
            assert "length_preview" not in (await c.get("/api/studio/source?index=0")).json()
            assert (await c.post(URL, json=body)).status_code == 404
        async with client(app) as c:
            assert (await c.post(URL, json=body)).status_code == 403
            c.headers.update(AUTH)
            for extra in (dict(prompt="x"), dict(model_dir="/tmp"), dict(pe_python="other"),
                          dict(source=True), dict(source=-1), dict(source="2"), dict(configuration="bad")):
                denied = await c.post(URL, json=dict(body, **extra))
                assert denied.status_code == 422 and not denied.content
            for i in (0, 1, 3):
                assert (await c.post(URL, json=dict(body, source=i))).status_code == 409
            assert not invoked
            meta = (await c.get("/api/studio/source?index=2")).json()
            assert meta["length_preview"] is True
            response = await c.post(URL, json=body)
            assert response.status_code == 200
            assert meta["prompt"] not in response.text and "fixture-" not in response.text
            data = response.json()
            assert data["source"] == 2 and data["configuration"] == alt
            report = data["report"]
            assert report["stage"] == "length_preview" and report["negative"] is None
            assert report["prefixes"][-1]["counts"] == [77, 78]
            assert len(invoked) == 1
            asset = flow.configs.load(pid, keys[0])["reference"]["view"]["asset_id"]
            flow.archive.revoke(pid, asset)
            assert (await c.post(URL, json=body)).status_code == 409
            assert len(invoked) == 1

    asyncio.run(check())
    assert jobs.list(pid) == before


@pytest.mark.parametrize("fault", ["environment", "selected", "other"])
def test_no_results_on_failure_or_concurrent_revocation(tmp_path, monkeypatch, fault):
    flow, pid, keys, _ = setup_project(tmp_path)
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], length_paths=PATHS)
    asset = flow.configs.load(pid, keys[int(fault == "other")])["reference"]["view"]["asset_id"]
    invoked = []

    def measure(*args):
        invoked.append(True)
        if fault == "environment":
            raise ValueError("fixture-only environment")
        flow.archive.revoke(pid, asset)
        return fake(*args)

    monkeypatch.setattr(sdxl, "_measure", measure)

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            response = await c.post(URL, json=dict(source=0, configuration=keys[0]))
            assert response.status_code == 409 and not response.content
            assert len(invoked) == 1

    asyncio.run(check())
    assert not Jobs(flow.archive.ws).list(pid)


def _sample(tmp_path, monkeypatch):
    calls = []

    def count(*args):
        calls.append("tokenizer")
        return fake(*args)

    monkeypatch.setattr(sdxl, "_measure", count)
    flow, pid, keys, _ = setup_project(tmp_path)
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], length_paths=PATHS,
                 draft_preview=True, input_preview=True, canny_preview=True)
    base = dict(source=0, configuration=keys[0])
    draft = dict(base, seed=42, strength=.6)
    inputs = dict(draft, draft_sha256="d"*64)
    from packages.A.R04c.test_sdxl_canny import seen
    edge = dict(inputs, input_receipt_sha256="e"*64, **seen((flow, pid, keys[0], {}), 100, 200))
    requests = [(URL, base), ("/api/studio/sdxl-draft", draft),
                ("/api/studio/sdxl-inputs", inputs), ("/api/studio/sdxl-canny", edge)]
    return app, requests, calls, lambda: Jobs(flow.archive.ws).list(pid)


def _check_busy(reply, reason):
    assert reply.status_code == 503 and not reply.content
    assert reply.headers["x-preprocess"] == reason and reply.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("index", range(4))
def test_stopped_gate_before_dispatch(tmp_path, monkeypatch, index):
    from packages.A.R16f import worker_guard

    app, requests, calls, jobs = _sample(tmp_path, monkeypatch)
    url, body = requests[index]
    monkeypatch.setattr(worker_guard, "_stopped", True)

    async def run():
        async with client(app) as c:
            assert (await c.post(url, json=body)).status_code == 403
            c.headers.update(AUTH)
            assert (await c.post(url, json={})).status_code == 422
            assert (await c.post(url, json=dict(body, source=4))).status_code == 409
            response = await c.post(url, json=body)
            assert not calls
            _check_busy(response, "stopped")
            assert (await c.get("/api/studio/source?index=0")).status_code == 200

    asyncio.run(run())
    assert not jobs()


@pytest.mark.parametrize("index", range(4))
def test_pool_pressure(tmp_path, monkeypatch, index):
    from anyio.to_thread import current_default_thread_limiter
    from packages.A.R17b import studio_lengths

    app, requests, calls, jobs = _sample(tmp_path, monkeypatch)
    url, body = requests[index]
    monkeypatch.setattr(studio_lengths, "_POOL_SECONDS", .1, raising=False)

    async def run():
        async with client(app) as c:
            c.headers.update(AUTH)
            pool = current_default_thread_limiter()
            borrowers = [object() for _ in range(pool.available_tokens)]
            assert borrowers
            try:
                for owner in borrowers:
                    pool.acquire_on_behalf_of_nowait(owner)
                first = asyncio.create_task(c.post(url, json=body))
                done, _ = await asyncio.wait([first], timeout=.5)
            finally:
                for owner in borrowers:
                    pool.release_on_behalf_of(owner)
            response = await asyncio.wait_for(first, 3)
            assert not calls and done
            _check_busy(response, "busy")
            assert (await c.post(URL, json=requests[0][1])).status_code == 200
            assert calls == ["tokenizer"] and not pool.borrowed_tokens

    asyncio.run(run())
    assert not jobs()


def test_pool_duplicate_before_dispatch(tmp_path, monkeypatch):
    from anyio.to_thread import current_default_thread_limiter

    app, requests, calls, jobs = _sample(tmp_path, monkeypatch)

    async def run():
        async with client(app) as c:
            c.headers.update(AUTH)
            pool = current_default_thread_limiter()
            borrowers = [object() for _ in range(pool.available_tokens)]
            try:
                for owner in borrowers:
                    pool.acquire_on_behalf_of_nowait(owner)
                first = asyncio.create_task(c.post(URL, json=requests[0][1]))
                async with asyncio.timeout(2):
                    while not pool.statistics().tasks_waiting:
                        await asyncio.sleep(.005)
                second = asyncio.create_task(c.post(requests[1][0], json=requests[1][1]))
                done, _ = await asyncio.wait([second], timeout=.3)
            finally:
                for owner in borrowers:
                    pool.release_on_behalf_of(owner)
            initial, duplicate = await asyncio.gather(first, second)
            assert done and initial.status_code == 200
            _check_busy(duplicate, "busy")
            assert calls == ["tokenizer"] and not pool.borrowed_tokens

    asyncio.run(run())
    assert not jobs()

@pytest.mark.parametrize("case", ["cancel", "disconnect", "blocked", "expired"])
def test_pool_handoff(monkeypatch, case):
    from threading import Event, Lock
    from types import SimpleNamespace
    from packages.A.R16f import worker_guard
    from packages.A.R17b import studio_lengths as api

    serial, release = Lock(), Event()
    attempts = []
    monkeypatch.setattr(worker_guard, "_stopped", False)

    def run(n):
        attempts.append(n)
        assert release.wait(4)
        return n

    async def probe():
        disconnect = asyncio.Event()
        queued = asyncio.Event()
        go = asyncio.Event()
        original = api.run_in_threadpool

        async def waiting(fn):
            queued.set()
            await go.wait()
            return await original(fn)

        async def receive():
            await disconnect.wait()
            return {"type": "http.disconnect"}

        monkeypatch.setattr(api, "run_in_threadpool", waiting)
        request = SimpleNamespace(receive=receive)
        task = asyncio.create_task(api._preview(request, serial, run, "old"))
        try:
            await asyncio.wait_for(queued.wait(), 2)
            assert serial.locked()
            if case == "blocked":
                monkeypatch.setattr(worker_guard, "_stopped", True)
                go.set()
                reply = await task
                assert reply.status_code == 503 and reply.headers["x-preprocess"] == "stopped"
                monkeypatch.setattr(worker_guard, "_stopped", False)
            elif case == "expired":
                real = api.monotonic
                monkeypatch.setattr(api, "monotonic", lambda: real() + 31)
                go.set()
                assert (await task).status_code == 503
                monkeypatch.setattr(api, "monotonic", real)
            elif case == "disconnect":
                disconnect.set()
                assert (await asyncio.wait_for(task, 1)).status_code == 503
                disconnect.clear()
            else:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        finally:
            go.set()
            release.set()
        assert not serial.locked() and not attempts
        assert await api._preview(request, serial, run, "fresh") == "fresh"
        assert attempts == ["fresh"] and not serial.locked()

    asyncio.run(probe())


def test_request_cancel_keeps_active_lock_and_releases_after_return():
    from threading import Event, Lock
    from types import SimpleNamespace
    from packages.A.R17b import studio_lengths as api

    serial, started, release = Lock(), Event(), Event()
    calls = []

    def run(n):
        calls.append(n)
        started.set()
        assert release.wait(4)
        return n

    async def probe():
        request = SimpleNamespace(receive=asyncio.Event().wait)
        task = asyncio.create_task(api._preview(request, serial, run, 1))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert serial.locked()
            assert (await api._preview(request, serial, run, 2)).status_code == 503
        finally:
            release.set()
        async with asyncio.timeout(2):
            while serial.locked():
                await asyncio.sleep(.005)
        assert await api._preview(request, serial, run, 3) == 3
        assert calls == [1, 3]

    asyncio.run(probe())

@pytest.mark.parametrize("index", range(4))
def test_tokenizer_feedback(tmp_path, monkeypatch, index):
    import subprocess
    from packages.A.R16f import worker_guard

    app, requests, _, jobs = _sample(tmp_path, monkeypatch)
    url, body = requests[index]
    calls = []

    def measure(*args):
        calls.append(True)
        code = 1 if len(calls) == 1 else 0xC0000005
        raise subprocess.CalledProcessError(code, ["private"], output=b"private", stderr=b"private")

    monkeypatch.setattr(sdxl, "_measure", measure)
    monkeypatch.setattr(sdxl, "_tokenizer_stopped", False)
    monkeypatch.setattr(worker_guard, "_stopped", False)

    def check(response, state):
        assert response.status_code == 503 and not response.content
        assert response.headers["x-tokenizer"] == state
        assert "x-preprocess" not in response.headers
        assert "private" not in str(response.headers)
        assert response.headers["cache-control"] == "no-store"

    async def run():
        async with client(app) as c:
            c.headers.update(AUTH)
            with sdxl._tokenizer_slot:
                check(await c.post(url, json=body), "busy")
            assert not calls
            ordinary = await c.post(url, json=body)
            assert ordinary.status_code == 409 and not ordinary.content
            assert "x-tokenizer" not in ordinary.headers and "x-preprocess" not in ordinary.headers
            check(await c.post(url, json=body), "stopped")
            assert (await c.post(url, json=dict(body, source=4))).status_code == 409
            check(await c.post(URL, json=requests[0][1]), "stopped")
            assert (await c.get("/api/studio/source?index=0")).status_code == 200

    asyncio.run(run())
    assert len(calls) == 2 and not jobs() and not worker_guard.stopped()


@pytest.mark.parametrize("index", range(4))
@pytest.mark.parametrize("change", ["expired", "revoked", "archived", "cancelled", "stopped"])
def test_token_dispatch_window(tmp_path, monkeypatch, index, change):
    from datetime import datetime, timezone
    from packages.A.R16c import archive
    from packages.A.R16f import worker_guard
    from packages.A.R04c.test_sdxl_canny import seen

    flow, pid, keys, _ = setup_project(tmp_path)
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], length_paths=PATHS,
                 draft_preview=True, input_preview=True, canny_preview=True)
    base = dict(source=0, configuration=keys[0])
    draft = dict(base, seed=42, strength=.6)
    inputs = dict(draft, draft_sha256="d"*64)
    edges = dict(inputs, input_receipt_sha256="e"*64, **seen((flow, pid, keys[0], {}), 100, 200))
    body = [base, draft, inputs, edges][index]
    endpoint = "/api/studio/" + ["lengths", "sdxl-draft", "sdxl-inputs", "sdxl-canny"][index]
    aid = flow.configs.load(pid, keys[0])["reference"]["view"]["asset_id"]
    ws = flow.archive.ws
    slot = sdxl._tokenizer_slot
    attempts = []

    class Expired(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz == timezone.utc
            return cls(2036, 12, 31, tzinfo=tz)

    class Gate:
        def acquire(self, blocking):
            assert not blocking and slot.acquire(blocking=False)
            try:
                attempts.append("slot")
                if change == "expired":
                    monkeypatch.setattr(archive, "datetime", Expired)
                elif change == "revoked":
                    flow.archive.revoke(pid, aid)
                elif change == "archived":
                    ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])
                elif change == "cancelled":
                    worker_guard._cancelled.get().set()
                else:
                    monkeypatch.setattr(worker_guard, "_stopped", True)
            except BaseException:
                slot.release()
                raise
            return True

        def release(self):
            slot.release()

    def record(*args):
        attempts.append("called")
        return fake(*args)

    monkeypatch.setattr(sdxl, "_tokenizer_slot", Gate())
    monkeypatch.setattr(sdxl, "_measure", record)

    async def exercise():
        async with client(app) as c:
            c.headers.update(AUTH)
            response = await c.post(endpoint, json=body)
            assert attempts == ["slot"] and not slot.locked()
            if change in ("cancelled", "stopped"):
                _check_busy(response, "busy" if change == "cancelled" else "stopped")
            else:
                assert response.status_code == 409 and not response.content
            assert "x-tokenizer" not in response.headers

    try:
        asyncio.run(exercise())
        assert not Jobs(ws).list(pid)
    finally:
        ws.store.engine.dispose()


if __name__ == "__main__":
    from packages.A.R17b.check_browser import serve
    for host in ("RH", "SU"):
        with TemporaryDirectory() as folder, patch.object(sdxl, "_measure", fake):
            flow, pid, keys, alt = setup_project(Path(folder), host)
            try:
                flow.archive.ws.store.migrate(extensions=MIGRATIONS)
                serve([], "lengths_check.mjs", factory=lambda port, token: studio(
                    flow, pid, keys, port, token, allow_version_save=True, length_paths=PATHS,
                    also_configurations=[(keys[0], alt)]))
            finally:
                flow.archive.ws.store.engine.dispose()


@pytest.mark.parametrize("cancel,stop,expected", [
    (False, False, None), (True, False, "busy"), (False, True, "stopped"), (True, True, "busy"),
])
def test_finish_priority(monkeypatch, cancel, stop, expected):
    from threading import Event, Lock
    from types import SimpleNamespace

    from packages.A.R16f import worker_guard
    from packages.A.R17b import studio_lengths as api

    serial, stopped = Lock(), Event()
    monkeypatch.setattr(worker_guard, "stopped", stopped.is_set)
    pool = api.run_in_threadpool
    calls = []

    async def receive():
        await asyncio.Event().wait()

    def run(body):
        calls.append(worker_guard._cancelled.get())
        return body

    async def dispatch(fn):
        result = await pool(fn)
        assert not serial.locked()
        if cancel:
            calls[-1].set()
        if stop:
            stopped.set()
        return result

    async def probe():
        request = SimpleNamespace(receive=receive)
        with monkeypatch.context() as patch:
            patch.setattr(api, "run_in_threadpool", dispatch)
            reply = await api._preview(request, serial, run, "first")
        if expected:
            assert reply.status_code == 503 and not reply.body
            assert reply.headers["x-preprocess"] == expected
        else:
            assert reply == "first"
        assert not serial.locked() and len(calls) == 1
        again = await api._preview(request, serial, run, "next")
        if stop:
            assert again.status_code == 503 and again.headers["x-preprocess"] == "stopped"
            assert len(calls) == 1
        else:
            assert again == "next" and len(calls) == 2
        assert not serial.locked()

    asyncio.run(probe())


def test_stop_during_listener_cleanup(monkeypatch):
    """回收断连监听器时事件循环还会切换任务，不能提前决定返回成功。"""
    from threading import Event, Lock
    from types import SimpleNamespace

    from packages.A.R16f import worker_guard
    from packages.A.R17b import studio_lengths as api

    stopped, serial = Event(), Lock()
    monkeypatch.setattr(worker_guard, "stopped", stopped.is_set)

    async def receive():
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def probe():
        reply = await api._preview(SimpleNamespace(receive=receive), serial, lambda body: body, "stale")
        assert stopped.is_set() and not serial.locked()
        assert reply != "stale"
        assert reply.status_code == 503 and reply.headers["x-preprocess"] == "stopped"
        assert not reply.body

    asyncio.run(probe())
