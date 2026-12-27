"""临时合成夹具，测量下载只在本机内存中比对。"""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import threading
import time

import uvicorn

from packages.A.R04c.test_workflow import FIELDS, project, stage
from .measurement import Projects, Workflow, compare, load_pair, measure


def synthetic(writer, pid, case, model="a" * 64):
    orig, host, meta, reg, points = stage(writer, pid, case)
    meta["source_model_sha256"] = model
    view = writer.archive.register(pid, orig["asset_id"], host, meta, reg, points)
    fields = dict(FIELDS, view=view["view_type"], projection=view["projection"])
    brief = writer.templates.save(pid, fields)["brief"]
    return writer.configure(pid, brief["design_brief_id"], 1, view["source_view_id"], 42)


def check(flow, pid, keys, name):
    token = secrets.token_urlsafe(32)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = measure(flow, pid, keys, port, token)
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
            result = subprocess.run(["node", str(Path(__file__).with_name("measure_check.mjs")), str(port), name],
                                    env=dict(os.environ, PREVIEW_TOKEN=token), stdout=subprocess.PIPE,
                                    check=True, timeout=150)
            items, _ = load_pair(flow, pid, keys)
            rows = result.stdout.splitlines()
            assert len(rows) == 2
            for row in rows:
                reports = compare(items, row)
                assert all(r["differences"][-1]["source_px"] is None for r in reports)
            print(name, "1280 / 390 OK")
        finally:
            server.should_exit = True
            worker.join(8)


if __name__ == "__main__":
    for prefix, name in (("RH", "Rhino"), ("SU", "SketchUp")):
        with tempfile.TemporaryDirectory() as folder:
            writer, pid = project(Path(folder))
            store = Projects(Path(folder), read_only=True)
            try:
                keys = [synthetic(writer, pid, prefix + suffix) for suffix in ("-P", "-O")]
                check(Workflow(store.for_owner("local")), pid, keys, name)
            finally:
                store.engine.dispose()
                writer.archive.ws.store.engine.dispose()
