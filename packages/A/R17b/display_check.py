"""浏览器中压缩合成版本的剩余显示时间，不修改工作区或系统时钟。"""
from pathlib import Path
import tempfile

from packages.A.R17b.check_browser import serve
from packages.A.R17c.test_reopen import prepared, Version


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        history, pid, parent, child = prepared(Path(folder))
        try:
            panels = [Version(history.flow, pid, v) for v in (parent, child)]
            serve(panels, "view_check.mjs")
            # 两种宽度各自启动计时测试，保留每个浏览器进程的时限。
            for width in (1280, 390):
                serve(panels, "display_check.mjs", width=width)
        finally:
            history.ws.store.engine.dispose()
