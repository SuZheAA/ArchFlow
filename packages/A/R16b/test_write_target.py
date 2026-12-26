"""误选数据库时不得切换日志模式、写入项目或升级其他程序的表。"""
import asyncio
from contextlib import closing
import sqlite3

import httpx
import pytest
from sqlalchemy.exc import DatabaseError

from packages.A.R16b.projects import Projects, ProjectError
from packages.A.R16b.routes import local_app


def unrelated(db, wal):
    with closing(sqlite3.connect(db)) as conn:
        if wal:
            assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        conn.execute("CREATE TABLE unrelated (value TEXT)")
        conn.execute("INSERT INTO unrelated VALUES ('保留')")
        conn.commit()
    return db.read_bytes()


@pytest.mark.parametrize("wal", [False, True])
@pytest.mark.parametrize("operation", ["list", "migrate", "demo"])
def test_other_database_unchanged(tmp_path, wal, operation):
    db = tmp_path / "archflow.db"
    original = unrelated(db, wal)
    store = Projects(tmp_path)
    with pytest.raises(ProjectError, match="INVALID_DATABASE"):
        if operation == "demo":
            local_app(tmp_path, "local")
        elif operation == "migrate":
            store.migrate()
        else:
            store.for_owner("local").list()
    assert db.read_bytes() == original
    assert list(tmp_path.iterdir()) == [db]


def test_reconnect_after_swap_refuses_existing_tables(tmp_path):
    app = local_app(tmp_path, "local")

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://127.0.0.1") as client:
            row = (await client.post("/api/projects", json={"name": "原项目"})).json()
            db = tmp_path / "archflow.db"
            backup = db.rename(tmp_path / "saved")
            unrelated(db, True)
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("CREATE TABLE alembic_version(version_num TEXT)")
                conn.execute("INSERT INTO alembic_version VALUES ('0001')")
                conn.execute("CREATE TABLE projects(project_id TEXT, owner TEXT)")
                conn.commit()
            before = db.read_bytes()
            result = await client.get("/api/projects")
            assert result.status_code == 409 and result.json() == {"detail": "INVALID_DATABASE"}
            assert (await client.post("/api/projects", json={"name": "拒绝"})).status_code == 409
            assert db.read_bytes() == before
            assert [p.name for p in tmp_path.glob("prj_*")] == [row["project_id"]]
            backup.replace(db)
            assert (await client.get("/api/projects")).json() == [row]
    asyncio.run(check())


def test_refuse_non_wal_project_without_converting(tmp_path):
    store = Projects(tmp_path)
    store.migrate()
    db = tmp_path / "archflow.db"
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    before = db.read_bytes()
    with pytest.raises(ProjectError, match="INVALID_DATABASE"):
        store.migrate()
    assert db.read_bytes() == before


def test_non_sqlite_file_retained(tmp_path):
    db = tmp_path / "archflow.db"
    original = b"not a project database" * 100
    db.write_bytes(original)
    # 保留数据库异常类型，调用方据此区别文件损坏和选错库。
    with pytest.raises(DatabaseError):
        Projects(tmp_path).migrate()
    assert db.read_bytes() == original


@pytest.mark.parametrize("statement", [
    "PRAGMA user_version=7",
    "PRAGMA application_id=1",
    "CREATE VIEW reminder AS SELECT 1",
    "CREATE TABLE alembic_version(version_num TEXT)",
])
def test_not_a_clean_rollback(tmp_path, statement):
    db = tmp_path / "archflow.db"
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(statement)
        connection.commit()
    original = db.read_bytes()
    with pytest.raises(ProjectError, match="INVALID_DATABASE"):
        Projects(tmp_path).migrate()
    assert db.read_bytes() == original
