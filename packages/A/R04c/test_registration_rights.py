"""标准图落盘后到期，原件保留，登记和新文件回滚。"""
from datetime import datetime

import pytest
from sqlalchemy import event

from packages.A.R04c.test_workflow import project, stage, w
from packages.A.R16b.projects import ProjectError, Projects
from packages.A.R16c import archive


@pytest.mark.parametrize("case", ["RH-P", "SU-P", "RH-O", "SU-O"])
def test_registration_deadline(tmp_path, monkeypatch, case):
    flow, pid = project(tmp_path)
    orig, host, meta, reg, anchors = stage(flow, pid, case)
    ws = flow.archive.ws
    folder = ws.scope(pid, "files")
    original_path = folder / orig["asset_id"]
    original = original_path.read_bytes()
    deadline = orig["rights"]["expires_at"]

    class Clock(datetime):
        expired = False

        @classmethod
        def now(cls, tz=None):
            if cls.expired:
                return datetime.fromisoformat(deadline).astimezone(tz)
            return datetime.now(tz)

    def after_view(conn, cursor, statement, params, context, many):
        if statement.startswith("INSERT INTO source_views"):
            assert len(list(folder.iterdir())) == 2
            Clock.expired = True

    monkeypatch.setattr(archive, "datetime", Clock)
    event.listen(ws.store.engine, "after_cursor_execute", after_view)
    try:
        with pytest.raises(ProjectError, match="^AUTH_DENIED$"):
            flow.archive.register(pid, orig["asset_id"], host, meta, reg, anchors)
    finally:
        event.remove(ws.store.engine, "after_cursor_execute", after_view)
    assert Clock.expired
    reopened = Projects(tmp_path).for_owner("local")
    assert w.Workflow(reopened).archive.list(pid) == [orig]
    assert list(folder.iterdir()) == [original_path] and original_path.read_bytes() == original
    with reopened.store.engine.connect() as db:
        assert db.exec_driver_sql("SELECT COUNT(*) FROM source_views").scalar_one() == 0
