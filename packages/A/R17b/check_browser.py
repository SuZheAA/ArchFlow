"""在临时库内生成成功、可重试和不可重试任务，退出时关闭本地服务。"""
from pathlib import Path
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time

import uvicorn

from .preview import Preview, application
from .test_attempt_preview import panel, ready


def check(root):
    failed, _ = panel(root, "SU-P", True)
    flow, pid = failed.flow, failed.pid
    _, _, key = ready(flow, pid, "RH-O")
    item, _ = flow.submit(pid, key, "second")
    rid = item["run"]["run_id"]
    flow.execute(pid, key, rid, 1)
    blocked, _ = flow.submit(pid, key, "third")
    failed_id = blocked["run"]["run_id"]
    flow._bound(pid, key).receive(pid, failed_id, 1, "blocked", error=dict(
        code="SOURCE_MISMATCH", message="fixture-detail", field=None, stage="inference", retryable=False))
    panels = [failed, Preview(flow, pid, key, rid), Preview(flow, pid, key, failed_id)]
    try:
        serve(panels, "check.mjs")
    finally:
        flow.archive.ws.store.engine.dispose()


def check_pair(root):
    from packages.A.R17c.test_reopen import prepared, Version

    history, pid, parent, child = prepared(root)
    try:
        panels = [Version(history.flow, pid, v) for v in (parent, child)]
        for width in (1280, 390):
            serve(panels, "check_pair.mjs", width=width)
    finally:
        history.ws.store.engine.dispose()


def serve(panels, script, *, factory=None, width=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        token = secrets.token_urlsafe(32)
        app = application(panels, port, token) if factory is None else factory(port, token)
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error", proxy_headers=False))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.1)
            if not server.started:
                raise RuntimeError("本地服务启动失败")
            args = ["node", str(Path(__file__).with_name(script)), str(port)]
            if width is not None:
                args.append(str(width))
            subprocess.run(args,
                           env=dict(os.environ, PREVIEW_TOKEN=token), check=True, timeout=90)
        finally:
            server.should_exit = True
            worker.join(5)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        check(Path(folder))
    with tempfile.TemporaryDirectory() as folder:
        check_pair(Path(folder))
