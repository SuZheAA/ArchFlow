import sqlite3
from contextlib import closing

import pytest
from sqlalchemy.exc import OperationalError

from packages.A.R16b.projects import ProjectError, Projects


def test_reader_does_not_initialize(tmp_path):
    root = tmp_path / "missing"
    with pytest.raises(ProjectError, match="INVALID_DIRECTORY"):
        Projects(root, read_only=True)
    assert not root.exists()
    db = tmp_path / "archflow.db"
    for empty in (False, True):
        if empty:
            db.touch()
        with pytest.raises(ProjectError, match="DATABASE_RECOVERY_REQUIRED"):
            Projects(tmp_path, read_only=True)
        assert db.exists() == empty
        if empty:
            assert db.read_bytes() == b""


def test_non_wal_header_unchanged(tmp_path):
    db = tmp_path / "archflow.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE unrelated (x)")
    before = db.read_bytes()
    store = Projects(tmp_path, read_only=True)
    with pytest.raises(ProjectError, match="WAL_REQUIRED"):
        store.for_owner("local").list()
    assert db.read_bytes() == before
    assert list(tmp_path.iterdir()) == [db]


def test_reader_observes_wal_and_refuses_writes(tmp_path):
    root = tmp_path / "设计 #1 %20 & 文件"
    rw = Projects(root)
    rw.migrate()
    writer = rw.for_owner("local")
    one = writer.create("已有")
    key = one["project_id"]
    ro = Projects(root, read_only=True)
    reader = ro.for_owner("local")
    assert reader.open(key) == one
    assert not ro.for_owner("other").list()
    with ro.engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA query_only").scalar_one() == 1
        before = conn.exec_driver_sql("PRAGMA data_version").scalar_one()
        newer = writer.update(key, name="改名", expected=one["updated_at"])
        assert conn.exec_driver_sql("PRAGMA data_version").scalar_one() != before
        assert reader.list() == [newer]
        # 单靠 query_only 可以被连接自己关闭。底层仍须拒绝写入。
        conn.exec_driver_sql("PRAGMA query_only=OFF")
        with pytest.raises(OperationalError, match="readonly"):
            conn.exec_driver_sql("DELETE FROM projects")
    for change in (ro.migrate, lambda: reader.create("拒绝"),
                   lambda: reader.update(key, archive=True, expected=newer["updated_at"]),
                   lambda: reader.scope(key, "files")):
        with pytest.raises(ProjectError, match="READ_ONLY"):
            change()
    assert writer.list() == [newer]
    assert list(root.glob("prj_*")) == [root / key]


def test_missing_database_on_reconnect(tmp_path):
    Projects(tmp_path).migrate()
    reader = Projects(tmp_path, read_only=True).for_owner("local")
    assert reader.list() == []
    db = tmp_path / "archflow.db"
    db.rename(tmp_path / "backup")
    with pytest.raises(ProjectError, match="DATABASE_RECOVERY_REQUIRED"):
        reader.list()
    assert not db.exists()
