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
