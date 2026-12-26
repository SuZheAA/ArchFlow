"""临时自造数据库与本机浏览器，仅运行模拟。"""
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
from packages.A.R08a.history import MIGRATIONS
from .studio import studio


def check(flow, pid, keys, name, running=None, *, versions=False):
    token = secrets.token_urlsafe(32)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = studio(flow, pid, keys, port, token, allow_version_save=versions)
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error", proxy_headers=False))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.1)
            if not server.started:
                raise RuntimeError("启动超时")
            subprocess.run(["node", str(Path(__file__).with_name("studio_check.mjs")), str(port), name],
                           env=dict(os.environ, PREVIEW_TOKEN=token, STUDIO_RUNNING=running or "",
                                    STUDIO_VERSIONS="1" if versions else ""),
                           check=True, timeout=150)
        finally:
            server.should_exit = True
            worker.join(8)


if __name__ == "__main__":
    for prefix, name in (("RH", "Rhino"), ("SU", "SketchUp")):
        with tempfile.TemporaryDirectory() as folder:
            flow, pid = project(Path(folder))
            try:
                keys = [ready(flow, pid, prefix + suffix)[2] for suffix in ("-P", "-O")]
                item, created = flow.submit(pid, keys[0], "studio-" + keys[0])
                assert created
                running = f"{pid} {keys[0]} {item['run']['run_id']}"
                check(flow, pid, keys, name, running)
                flow.archive.ws.store.migrate(extensions=MIGRATIONS)
                check(flow, pid, keys, name, running, versions=True)
            finally:
                flow.archive.ws.store.engine.dispose()
