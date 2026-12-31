"""仅用隔离合成库，核对取舍表单打开后、发送前的授权变化。"""
import asyncio
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from packages.A.R04c.test_workflow import project, ready
from packages.A.R08a.history import History, MIGRATIONS
from packages.A.R16e.jobs import Jobs
from .check_browser import serve
from .source_check import save_once
from .studio import studio


def run(folder, view, change):
    flow, pid = project(folder)
    ws = flow.archive.ws
    try:
        key = ready(flow, pid, view)[2]
        ws.store.migrate(extensions=MIGRATIONS)
        version = asyncio.run(save_once(flow, pid, key))
        history = History(flow)
        jobs = Jobs(ws)
        before = []
        writes = []

        def factory(port, token):
            app = studio(flow, pid, [key], port, token, allow_version_save=True,
                         resume_parents=[(key, version)])

            @app.middleware("http")
            async def fixture(request, call_next):
                result = await call_next(request)
                if request.url.path == "/api/studio/save":
                    writes.append(result.status_code)
                if (request.url.path == "/api/studio/sources" and result.status_code == 200
                        and request.headers.get("X-Fixture") == change
                        and request.headers.get("X-Preview") == token and not before):
                    before.extend(history.tree(pid))
                    if change in ("local-view", "local-result"):
                        pass  # 保持授权不变，只替换浏览器收到的父版提示版本或结果摘要。
                    elif change == "archive":
                        ws.update(pid, expected=ws.open(pid)["updated_at"], archive=True)
                    elif change == "candidate":
                        flow.archive.revoke(pid, jobs.list(pid)[0]["result"]["asset_id"])
                    else:
                        selected = before[-1]["version_id"]
                        asset = history.trace(pid, selected)[-1]["candidate"]["asset_id"]
                        flow.archive.revoke(pid, asset)
                return result
            return app

        with patch.dict(os.environ, ARCHFLOW_SAVE_CASE=change):
            serve([], "save_check.mjs", factory=factory)
        assert writes == ([200] if change in ("local", "local-view", "local-result") else [])
        assert len(before) == 1 + len(writes) and history.tree(pid) == before
        assert len(jobs.list(pid)) == 2 + len(writes)
        print("PASS", view, change, "no additional save or job", flush=True)
    finally:
        ws.store.engine.dispose()


if __name__ == "__main__":
    for host, mode in (("RH-P", "historical"), ("SU-P", "local"),
                       ("SU-O", "local-view"), ("RH-P", "local-result"),
                       ("RH-O", "candidate"), ("SU-O", "archive")):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp), host, mode)
