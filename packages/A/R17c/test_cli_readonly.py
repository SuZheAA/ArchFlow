"""命令行只读保护，全部使用临时自造库。"""
from contextlib import closing
import json
import sqlite3
import sys

import pytest

from packages.A.R16b.projects import Projects
from packages.A.R17c.reopen import main
from packages.A.R17c.test_reopen import prepared


@pytest.mark.parametrize("kind", ["foreign", "old", "empty_project"])
def test_refuses_without_mutating(tmp_path, monkeypatch, capsys, kind):
    db = tmp_path / "archflow.db"
    if kind == "foreign":
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE unrelated (x)")
        hint = "日志模式"
    elif kind == "old":
        Projects(tmp_path).migrate()
        hint = "版本表"
    else:
        db.touch()
        (tmp_path / ("prj_" + "a"*24)).mkdir()
        hint = "为空"
    before = db.read_bytes()
    monkeypatch.setattr(sys, "argv", ["reopen", str(tmp_path), "prj_" + "a"*24, "b"*64])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert db.read_bytes() == before
    assert hint in captured.err and "备份" in captured.err and not captured.out
    assert "Traceback" not in captured.err and str(tmp_path) not in captured.err


def test_cli_uses_read_only_database(tmp_path, monkeypatch, capsys):
    root = tmp_path / "工作库 #1 %20"
    _, pid, first, last = prepared(root)
    db = root / "archflow.db"
    before = db.read_bytes()
    seen = []
    connect = sqlite3.connect

    def observe(*args, **kwargs):
        seen.append(kwargs.get("uri") is True and str(args[0]).endswith("?mode=ro"))
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", observe)
    monkeypatch.setattr(sys, "argv", ["reopen", str(root), pid, first, last])
    main()
    assert seen and all(seen)
    assert db.read_bytes() == before
    rows = json.loads(capsys.readouterr().out)
    assert [row["version"] for row in rows] == [first, last]
    assert [row["settings"][0]["value"] for row in rows] == [42, 17]
    assert all(row["simulated"] for row in rows)


@pytest.mark.parametrize("fault", ["absent", "newer"])
@pytest.mark.parametrize("with_parent", [False, True])
def test_cli_template_mismatch_is_not_a_concurrent_write(tmp_path, monkeypatch, capsys, fault, with_parent):
    from packages.A.R16g.templates import EDITABLE
    from packages.A.R17c.reopen import Version
    from packages.A.R16b.projects import ProjectError

    history, pid, parent, child = prepared(tmp_path)
    flow = history.flow
    panel = Version(flow, pid, child)
    original = panel.restore()
    brief = original["template"]["brief"]
    bid = brief["design_brief_id"]
    fields = {k: v for k, v in brief.items() if k in EDITABLE}
    fields["site"] = "庭院北侧"
    current = flow.templates.save(pid, fields, bid, 1)
    assert current["brief"]["version"] == 2
    assert panel.restore()["template"] == original["template"]

    # 只在临时自造库模拟丢失和误置，保留合法新版。
    with history.ws.store.engine.begin() as db:
        if fault == "absent":
            result = db.exec_driver_sql(
                "UPDATE templates SET brief_id=? WHERE project_id=? AND brief_id=? AND version=1",
                ("unavailable", pid, bid))
            code = "REF_MISSING"
        else:
            next_record = db.exec_driver_sql(
                "SELECT record FROM templates WHERE project_id=? AND brief_id=? AND version=2",
                (pid, bid)).scalar_one()
            result = db.exec_driver_sql(
                "UPDATE templates SET record=? WHERE project_id=? AND brief_id=? AND version=1",
                (next_record, pid, bid))
            code = "VERSION_STALE"
        assert result.rowcount == 1
    with pytest.raises(ProjectError, match=code):
        panel.restore()
    args = ["reopen", str(tmp_path), pid, child]
    monkeypatch.setattr(sys, "argv", args + (["--with-parent"] if with_parent else []))
    with pytest.raises(SystemExit) as exc:
        main()
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not captured.out
    assert "原提示模板" in captured.err and "完整备份" in captured.err
    assert "读取期间检测到版本变动" not in captured.err
    assert not any(text in captured.err for text in (str(tmp_path), pid, bid, child, parent, "庭院北侧"))
