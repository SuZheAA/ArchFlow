from concurrent.futures import ThreadPoolExecutor

import pytest

from packages.A.R04c.recover import confirm
from packages.A.R04c.test_workflow import project, ready, w, ProjectError, Projects
from packages.A.R16e.jobs import Jobs


def test_interrupted_simulation_after_restart(tmp_path):
    flow, pid = project(tmp_path)
    _, _, key = ready(flow, pid, "RH-P")
    _, _, wrong = ready(flow, pid, "SU-O")
    original = flow.submit(pid, key, "lost")[0]
    rid = original["run"]["run_id"]
    ws = Projects(tmp_path).for_owner("local")
    restarted = w.Workflow(ws)
    for config, number in [(wrong, 1), (key, 2), (key, True), (key, 0)]:
        with pytest.raises(ProjectError):
            confirm(restarted, pid, config, rid, number)
    assert Jobs(ws).read(pid, rid) == original

    def attempt(_):
        try:
            return confirm(restarted, pid, key, rid, 1)
        except ProjectError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == ["STATE_INCONSISTENT", "failed"]
    assert Jobs(ws).read(pid, rid)["run"]["attempts"][0]["late_receipt_ids"] == []
    restarted.retry(pid, key, rid, 1)
    with pytest.raises(ProjectError):
        confirm(restarted, pid, key, rid, 1)
    restarted.execute(pid, key, rid, 2)
    saved = Jobs(ws).read(pid, rid)
    with pytest.raises(ProjectError):
        confirm(restarted, pid, key, rid, 2)
    assert Jobs(ws).read(pid, rid) == saved and saved["run"]["status"] == "succeeded"


def test_revoked_interruption_is_metadata_only(tmp_path, monkeypatch):
    flow, pid = project(tmp_path)
    view, _, key = ready(flow, pid, "RH-P")
    rid = flow.submit(pid, key, "lost")[0]["run"]["run_id"]
    flow.archive.revoke(pid, view["asset_id"])
    with monkeypatch.context() as m:
        m.setattr(flow.archive, "read", lambda *a: pytest.fail("不能读取图像"))
        assert confirm(flow, pid, key, rid, 1) == "failed"
    with pytest.raises(ProjectError):
        flow.retry(pid, key, rid, 1)
    ws = flow.archive.ws
    assert ws.update(pid, expected=ws.open(pid)["updated_at"], archive=True)["status"] == "archived"
