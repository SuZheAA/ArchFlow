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
