"""在临时库内核对校样提交期间指定父版的授权变化，不使用真实素材。"""
import asyncio
from pathlib import Path
import tempfile

from packages.A.R04c.test_workflow import project, ready
from packages.A.R08a.history import History, MIGRATIONS
from packages.A.R16e.jobs import Jobs
from .check_browser import serve
from .source_check import save_once
from .studio import studio


def run(folder, view):
    flow, pid = project(folder)
    store = flow.archive.ws.store
    try:
        key = ready(flow, pid, view)[2]
        store.migrate(extensions=MIGRATIONS)
        version = asyncio.run(save_once(flow, pid, key))
        history = History(flow)
        before = history.tree(pid)
        asset = history.trace(pid, version)[0]["candidate"]["asset_id"]
        seen = []

        def factory(port, token):
            app = studio(flow, pid, [key], port, token, allow_version_save=True,
                         resume_parents=[(key, version)])

            @app.middleware("http")
            async def fixture(request, call_next):
                response = await call_next(request)
                if (request.url.path == "/api/studio/submit" and response.status_code == 200
                        and request.headers.get("X-Fixture") == "revoke"
                        and request.headers.get("X-Preview") == token):
                    # 只撤销历史版本的结果，当前原件和新任务仍然有效。
                    flow.archive.revoke(pid, asset)
                    seen.append("parent")
                return response
            return app

        serve([], "parent_check.mjs", factory=factory)
        assert seen == ["parent"]
        assert history.tree(pid) == before and len(before) == 1
        assert len(Jobs(flow.archive.ws).list(pid)) == 2
        print("PASS", view, "one version, two jobs including setup", flush=True)
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    for host in ("RH-P", "SU-O"):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp), host)
