"""隔离的 SQLite 误选场景。中断子进程产生未提交的真实回滚日志。"""
from contextlib import closing
import sqlite3
import subprocess
import sys

import pytest

from packages.A.R16b.projects import Projects, ProjectError


@pytest.mark.parametrize("mode", ["read", "write", "reconnect"])
def test_hot_journal_is_preserved(tmp_path, mode):
    store = Projects(tmp_path) if mode == "reconnect" else None
    db = tmp_path / "archflow.db"
    journal = tmp_path / "archflow.db-journal"
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
        con.execute("CREATE TABLE unrelated (value BLOB)")
        con.executemany("INSERT INTO unrelated VALUES (zeroblob(8192))", [()] * 32)
        con.commit()
    cold = db.read_bytes()
    code = """
import os, sqlite3, sys
con = sqlite3.connect(sys.argv[1])
con.execute("PRAGMA cache_size=3")
con.execute("PRAGMA synchronous=FULL")
con.execute("BEGIN IMMEDIATE")
con.execute("UPDATE unrelated SET value=randomblob(8192)")
os._exit(83)
"""
    assert subprocess.run([sys.executable, "-I", "-c", code, str(db)], timeout=20).returncode == 83
    hot = db.read_bytes()
    log = journal.read_bytes()
    assert hot != cold and len(log) > 512
    try:
        with pytest.raises(ProjectError, match="INVALID_DATABASE"):
            if store is None:
                store = Projects(tmp_path, read_only=(mode == "read"))
            store.for_owner("local").list()
    finally:
        assert db.read_bytes() == hot and journal.read_bytes() == log
    # 只在测试库显式执行 SQLite 恢复，验证保留的日志可用。
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT count(*) FROM unrelated WHERE value=zeroblob(8192)").fetchone() == (32,)
        assert con.execute("PRAGMA integrity_check").fetchall() == [("ok",)]



@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("options", [[], ["--workbench"]])
def test_startup_journal_preserves_directory_and_explains_recovery(tmp_path, first, options, monkeypatch, capsys):
    from packages.A.R16b import demo

    root = tmp_path / "previous"
    root.mkdir()
    if first:
        (root / "archflow.db").touch()
    else:
        with closing(sqlite3.connect(root / "archflow.db")) as c:
            c.execute("CREATE TABLE unrelated (value TEXT)")
    (root / "archflow.db-journal").write_bytes(b"interrupted")
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    (tmp_path / "engineering/ci/node_modules").mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "runtime"))
    monkeypatch.setattr(demo.subprocess, "run", lambda *a, **kw: None)
    monkeypatch.setattr(demo.uvicorn, "run", lambda *a, **kw: pytest.fail("不得启动"))
    monkeypatch.setattr(sys, "argv", ["demo", str(root), *options])
    with pytest.raises(SystemExit) as err:
        demo.main()
    captured = capsys.readouterr()
    assert err.value.code == 2 and "回滚日志" in captured.err
    assert "首次建库" in captured.err and "新空目录" in captured.err and "完整备份" in captured.err
    assert "Traceback" not in captured.err and str(tmp_path) not in captured.err
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before
    replacement = Projects(tmp_path / "fresh")
    replacement.migrate()
    assert replacement.for_owner("local").list() == []
    replacement.engine.dispose()
