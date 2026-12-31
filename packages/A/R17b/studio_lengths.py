"""对校样的已存文字做本机长度预览。不给前端文件路径或模型执行权限。"""
import asyncio
from concurrent.futures import Future
from threading import Event
from time import monotonic

from fastapi import Request, Response
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from packages.A.R02b.compiler import InvalidBrief, TokenizerBusy, TokenizerStopped
from packages.A.R02b.sdxl import preview_lengths
from packages.A.R04c.workflow import capability
from packages.A.R16b.projects import ProjectError
from packages.A.R16f import worker_guard


_POOL_SECONDS = 30


async def _preview(request, serial, operation, body):
    """先占用工作台，再等待线程。请求与工作线程只有一方能释放锁。"""
    def unavailable(reason):
        return Response(status_code=503, headers={"X-Preprocess": reason})

    if worker_guard.stopped():
        return unavailable("stopped")
    if not serial.acquire(blocking=False):
        return unavailable("busy")

    cancelled = Event()
    handoff = Future()
    deadline = monotonic() + _POOL_SECONDS

    async def listen():
        try:
            while (await request.receive())["type"] != "http.disconnect":
                pass
        except OSError:
            pass
        cancelled.set()

    def run():
        if not handoff.set_running_or_notify_cancel():
            return unavailable("busy")
        try:
            if monotonic() >= deadline:
                return unavailable("busy")
            if worker_guard.stopped():
                return unavailable("stopped")
            with worker_guard.cancel_on(cancelled):
                result = operation(body)
                worker_guard.ensure_active()
                return result
        finally:
            serial.release()

    watcher = asyncio.create_task(listen())
    work = asyncio.create_task(run_in_threadpool(run))
    try:
        done, _ = await asyncio.wait((work, watcher), timeout=_POOL_SECONDS,
                                     return_when=asyncio.FIRST_COMPLETED)
        if watcher in done or (not done and handoff.cancel()):
            return unavailable("busy")
        result = await work
        if cancelled.is_set():
            return unavailable("busy")
    except (TokenizerBusy, TokenizerStopped) as exc:
        state = "busy" if isinstance(exc, TokenizerBusy) else "stopped"
        return Response(status_code=503, headers={"X-Tokenizer": state})
    except worker_guard.WorkerStopped:
        return unavailable("stopped")
    except worker_guard.WorkerBusy:
        return unavailable("busy")
    finally:
        cancelled.set()
        if handoff.cancel():
            serial.release()
        watcher.cancel()
        work.cancel()
        await asyncio.gather(watcher, work, return_exceptions=True)
    # 回收监听器期间还会让出事件循环，在最后一次等待之后复查服务状态。
    return unavailable("stopped") if worker_guard.stopped() else result


class LengthRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    source: int = Field(ge=0)
    configuration: str = Field(pattern="^[0-9a-f]{64}$")


def install(app, flow, pid, sources, load, serial, paths):
    python, model = paths

    @app.post("/api/studio/lengths")
    async def lengths(body: LengthRequest, request: Request):
        if body.source >= len(sources) or body.configuration != sources[body.source]:
            raise ProjectError("SOURCE_MISMATCH")
        return await _preview(request, serial, measure, body)

    def measure(body):
        with flow.archive.ws.store.engine.connect() as db:
            stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
            request, ref = load(body.source)
            brief = request["brief"]
            snapshot = flow.templates.load(pid, brief["design_brief_id"], brief["version"],
                                           request["capability_id"])
            if snapshot["prompt"] != request["prompt"]:
                raise ProjectError("VERSION_STALE")

            def recheck():
                if (load(body.source) != (request, ref)
                        or db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp):
                    raise ProjectError("VERSION_STALE")
                worker_guard.ensure_available()

            try:
                report = preview_lengths(snapshot, capability(), pe_python=python, model_dir=model,
                                         before_measure=recheck)
            except (worker_guard.WorkerBusy, worker_guard.WorkerStopped, TokenizerBusy, TokenizerStopped):
                raise
            except InvalidBrief:
                raise ProjectError("TOKENIZER_UNAVAILABLE") from None
            recheck()
            return dict(source=body.source, configuration=body.configuration, report=report)
