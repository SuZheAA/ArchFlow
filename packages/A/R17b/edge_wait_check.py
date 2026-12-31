"""在临时模拟库的边缘预览解码等待期间撤销父版与原件授权。"""
import asyncio
from pathlib import Path
import tempfile

from packages.A.R08a.history import History, MIGRATIONS
from packages.A.R16e.jobs import Jobs
from .check_browser import serve
from .studio import studio
from .test_studio import AUTH, body, client
from .test_studio_templates import setup_project
from .test_studio_versions import SUBMIT, SAVE, decision, enabled


async def save_once(flow, pid, key):
    async with client(enabled(flow, pid, key)) as c:
        c.headers.update(AUTH)
        row = (await c.post(SUBMIT, json=body(key, 8))).json()
        return (await c.post(SAVE, json=decision(row))).json()["version"]


def run(folder, host):
    flow, pid, keys, second = setup_project(folder, host)
    store = flow.archive.ws.store
    try:
        store.migrate(extensions=MIGRATIONS)
        version = asyncio.run(save_once(flow, pid, keys[0]))
        history = History(flow)
        before = history.tree(pid)
        assets = {"parent": history.trace(pid, version)[0]["candidate"]["asset_id"],
                  "original": flow.configs.load(pid, keys[0])["reference"]["view"]["asset_id"]}
        seen = []

        def factory(port, token):
            app = studio(flow, pid, keys, port, token, allow_version_save=True,
                         resume_parents=[(keys[0], version)], also_configurations=[(keys[0], second)])

            # 仅在此测试实例拦截明确标注的成功请求，让浏览器和测试库同步。
            @app.middleware("http")
            async def fixture(request, call_next):
                response = await call_next(request)
                kind = request.headers.get("X-Fixture")
                if (request.url.path == "/api/studio/sources" and response.status_code == 200
                        and kind in assets and request.headers.get("X-Preview") == token):
                    flow.archive.revoke(pid, assets[kind])
                    seen.append(kind)
                return response
            return app

        serve([], "edge_wait_check.mjs", factory=factory)
        assert seen == ["parent", "original"]
        assert history.tree(pid) == before and len(before) == 1
        assert len(Jobs(flow.archive.ws).list(pid)) == 1
        print("PASS", host, "unchanged single version and single job", flush=True)
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    for prefix in ("RH", "SU"):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp), prefix)
