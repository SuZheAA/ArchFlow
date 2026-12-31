"""本机临时模拟库。核对校样服务重启后的精确查找和迟到响应。"""
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from packages.A.R04c import workflow
from packages.A.R08a.history import History
from packages.A.R16e.jobs import Jobs
from .check_browser import serve
from .studio import studio
from .test_resume_parent import initial
from .test_studio_locate import forbidden, request_for


def run(folder, case):
    flow, pid, key, first, second = initial(folder, case)
    ws = flow.archive.ws
    try:
        history = History(flow)
        versions, tasks = history.tree(pid), Jobs(ws).list(pid)
        saved = request_for(history, pid, second)
        marker = "|".join(("AFV1", pid, key, saved["configuration"], saved["run_id"], "1", first))
        sent = []

        def factory(port, token):
            app = studio(flow, pid, [key], port, token, allow_version_save=True, resume_parents=[(key, first if case == 'RH-P' else second)])

            @app.middleware("http")
            async def observe(request, call_next):
                if request.method == "POST":
                    sent.append(request.url.path)
                return await call_next(request)
            return app

        with patch.dict(os.environ, AF_LOCATE_RECORD=marker, AF_LOCATE_EXPECT=second, AF_LOCATE_CASE=case), \
                patch.object(workflow, "simulate", forbidden), patch.object(History, "save", forbidden):
            serve([], "locate_check.mjs", factory=factory)
        assert sent[-1] == "/api/studio/submit" and len(sent) >= 3
        assert set(sent[:-1]) == {"/api/studio/locate/0"}
        assert history.tree(pid) == versions and Jobs(ws).list(pid) == tasks
        print("PASS", case, "lookup only before explicit marker check, unchanged jobs and versions", flush=True)
    finally:
        ws.store.engine.dispose()


if __name__ == "__main__":
    for kind in ("RH-P", "SU-O"):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp), kind)
