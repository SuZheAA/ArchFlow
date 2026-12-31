"""在临时模拟库的保存和回执查询等待期间撤权或归档。"""
import asyncio
import os
from unittest.mock import patch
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


def run(folder, host, change):
    flow, pid, keys, _ = setup_project(folder, host)
    ws = flow.archive.ws
    try:
        ws.store.migrate(extensions=MIGRATIONS)
        version = asyncio.run(save_once(flow, pid, keys[0]))
        history = History(flow)
        assets = {"parent": history.trace(pid, version)[0]["candidate"]["asset_id"],
                  "original": flow.configs.load(pid, keys[0])["reference"]["view"]["asset_id"]}
        before = []
        writes = []

        def factory(port, token):
            app = studio(flow, pid, keys, port, token, allow_version_save=True,
                         resume_parents=[(keys[0], version)])

            # 此钩子只在临时测试库生效。等待浏览器读到两次成功响应，再改变权限。
            @app.middleware("http")
            async def fixture(request, call_next):
                result = await call_next(request)
                if request.url.path == SAVE:
                    writes.append(result.status_code)
                if (request.url.path == "/api/studio/sources" and result.status_code == 200
                        and request.headers.get("X-Fixture") == change
                        and request.headers.get("X-Preview") == token and not before):
                    before.extend(history.tree(pid))
                    if change == "archive":
                        ws.update(pid, expected=ws.open(pid)["updated_at"], archive=True)
                    else:
                        flow.archive.revoke(pid, assets[change])
                return result
            return app

        with patch.dict(os.environ, ARCHFLOW_RECEIPT_CASE=change):
            serve([], "receipt_check.mjs", factory=factory)
        assert writes == [200, 200] and len(before) == 3
        assert history.tree(pid) == before and len(Jobs(ws).list(pid)) == 3
        assert [row["parent"] for row in before[1:]] == [version, version]
        print("PASS", host, change, "two saves, three jobs and unchanged three versions", flush=True)
    finally:
        ws.store.engine.dispose()


if __name__ == "__main__":
    for prefix, kind in (("RH", "parent"), ("SU", "original"), ("RH", "archive")):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp), prefix, kind)
