"""单独运行。仅测试 Windows 本机自造目录与浏览器，不接收已有库。"""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

from packages.A.R04c.demo import demo
from packages.A.R04c.workflow import Workflow
from packages.A.R08a.history import History, MIGRATIONS
from .lifecycle import available
from .projects import Projects


def check(root, source, records, host, parent=None):
    if available():
        raise RuntimeError("端口已占用")
    args = [sys.executable, "-B", "-m", "packages.A.R16b.demo", "--workbench",
            str(root / "projects"), "--allow-simulated-write", "--allow-version-save"]
    for name in records:
        args += ["--studio-record", str(source / name)]
    if parent:
        args += ["--resume-parent", records[0], parent]
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(args, stdout=log, stderr=log, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        try:
            for _ in range(250):
                if proc.poll() is not None or available():
                    break
                time.sleep(.2)
            if proc.poll() is not None or not available():
                raise RuntimeError("工作台未启动")
            log.seek(0)
            match = re.search(rb"8789/projects/#([A-Za-z0-9_-]{43})", log.read())
            if not match:
                raise RuntimeError("缺本次入口")
            js = Path(__file__).with_name("studio_entry_check.mjs")
            env = dict(os.environ, STUDIO_PARENT=parent or "",
                       ARCHFLOW_CI=str(Path(sys.prefix).parent / "engineering/ci"))
            result = subprocess.run(["node", str(js), host], input=match[1], env=env, timeout=140,
                                    stderr=subprocess.PIPE)
            if result.returncode:
                raise RuntimeError(result.stderr.replace(match[1], b"[hidden]").decode("utf-8", "replace")[:1200])
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.CTRL_BREAK_EVENT)
                proc.wait(timeout=12)
        log.seek(0)
        text = log.read()
        if available() or b"Application shutdown complete" not in text or b"Traceback" in text:
            raise RuntimeError("工作台没有正常退出")


if __name__ == "__main__":
    if sys.platform != "win32":
        raise SystemExit("仅用于 Windows 本机")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        source = root / "source"
        demo(source)
        store = Projects(source / "isolated")
        store.migrate(extensions=MIGRATIONS)
        store.engine.dispose()
        records = ["RH-P.json", "RH-O.json"]
        check(root, source, records, "Rhino")
        pid = json.loads((source / records[0]).read_bytes())["record"]["run"]["project_id"]
        store = Projects(source / "isolated", read_only=True)
        try:
            history = History(Workflow(store.for_owner("local")))
            parent = history.tree(pid)[0]["version_id"]
            check(root, source, records, "Rhino", parent)
            assert [n["parent"] for n in history.tree(pid)[4:]] == [parent, None, parent, None]
        finally:
            store.engine.dispose()
