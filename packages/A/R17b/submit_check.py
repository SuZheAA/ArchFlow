"""在一次性项目中测试校样提交、迟到响应、撤权。仅使用模拟输入和无界面浏览器。"""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import threading
import time

import uvicorn

from packages.A.R04c.test_workflow import project, ready
from packages.A.R08a.history import History, MIGRATIONS
from packages.A.R16e.jobs import Jobs
from .studio import studio


def run(root, case, width):
    flow, pid = project(root)
    store = flow.archive.ws.store
    try:
        view, _, key = ready(flow, pid, case)
        store.migrate(extensions=MIGRATIONS)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            token = secrets.token_urlsafe(32)
            app = studio(flow, pid, [key], port, token, allow_version_save=True)
            revoked = threading.Event()

            @app.middleware("http")
            async def before_delivery(request, call_next):
                response = await call_next(request)
                if (request.url.path == "/api/studio/submit" and request.method == "POST"
                        and response.status_code == 200 and request.headers.get("X-Fixture") == "revoke"):
                    flow.archive.revoke(pid, view["asset_id"])
                    revoked.set()
                return response

            service = uvicorn.Server(uvicorn.Config(app, access_log=False, proxy_headers=False,
                                                   log_level="error", ws="none"))
            thread = threading.Thread(target=service.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                for _ in range(150):
                    if service.started:
                        break
                    time.sleep(.05)
                assert service.started
                subprocess.run(["node", str(Path(__file__).with_name("submit_check.mjs")), str(port), str(width)],
                               env=dict(os.environ, PREVIEW_TOKEN=token), check=True, timeout=145)
            finally:
                service.should_exit = True
                thread.join(10)
            assert revoked.is_set() and not thread.is_alive()
            jobs = Jobs(flow.archive.ws).list(pid)
            assert len(jobs) == 1 and len(jobs[0]["run"]["attempts"]) == 1
            assert not History(flow).tree(pid)
            print("PASS", case, "one persisted simulation, one attempt, no version writes", flush=True)
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    for name, size in (("RH-P", 1280), ("SU-O", 390)):
        with tempfile.TemporaryDirectory() as folder:
            run(Path(folder), name, size)
