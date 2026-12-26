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


@pytest.mark.parametrize("ours", [False, True])
def test_uncheckpointed_wal_preserved_on_refusal(tmp_path, ours):
    # 仅为重现最后一笔已提交事务尚未回写的状态，所有连接均在夹具内。
    folder = tmp_path / "source"
    folder.mkdir()
    path = folder / "archflow.db"
    if ours:
        Projects(folder).migrate()
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        if ours:
            connection.execute("INSERT INTO projects VALUES ('prj_test','local','记录','active','t','t')")
        else:
            connection.execute("CREATE TABLE other (value TEXT)")
            connection.execute("INSERT INTO other VALUES ('记录')")
        connection.commit()
        db, wal = (tmp_path / n for n in ("archflow.db", "archflow.db-wal"))
        db.write_bytes(path.read_bytes())
        wal.write_bytes(path.with_name(wal.name).read_bytes())
    before = db.read_bytes(), wal.read_bytes()
    assert before[1]
    app = Projects(tmp_path)
    if ours:
        with app.engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT name FROM projects").scalar_one() == "记录"
    else:
        for _ in range(2):
            with pytest.raises(ProjectError, match="INVALID_DATABASE"):
                app.migrate()
            assert db.read_bytes() == before[0]
            assert wal.read_bytes() == before[1]
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True)) as conn:
            assert conn.execute("SELECT value FROM other").fetchone()[0] == "记录"


def test_restore_vacuum_copy_only_after_explicit_wal_on_fresh_copy(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    store = Projects(source)
    store.migrate()
    row = store.for_owner("local").create("住宅")
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    db = snapshot / "archflow.db"
    with closing(sqlite3.connect(source / "archflow.db")) as con:
        con.execute("VACUUM INTO ?", (str(db),))
    before = db.read_bytes()
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True)) as con:
        if con.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
            pytest.skip("此 SQLite 版本保留 WAL")
    with pytest.raises(ProjectError, match="INVALID_DATABASE"):
        Projects(snapshot).migrate()
    from shutil import copytree
    working = tmp_path / "working"
    copytree(snapshot, working)
    copytree(source / row["project_id"], working / row["project_id"])
    with closing(sqlite3.connect((working / "archflow.db").as_uri()+"?mode=rw", uri=True)) as con:
        assert con.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
        assert con.execute("SELECT project_id FROM projects").fetchall() == [(row["project_id"],)]
        assert con.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    assert Projects(working).for_owner("local").open(row["project_id"]) == row
    assert db.read_bytes() == before



@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("access", ["readonly", "write", "reconnect"])
def test_missing_main_preserves_pending_wal(tmp_path, missing, access):
    target = tmp_path / "interrupted"
    target.mkdir()
    db, wal = target / "archflow.db", target / "archflow.db-wal"
    store = Projects(target) if access == "reconnect" else None
    source = tmp_path / "original.db"
    with closing(sqlite3.connect(source)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        conn.execute("CREATE TABLE items(value TEXT)")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        intact = source.read_bytes()
        conn.execute("INSERT INTO items VALUES ('已经提交')")
        conn.commit()
        wal.write_bytes((tmp_path / "original.db-wal").read_bytes())
    if not missing:
        db.touch()
    before = {p.name: p.read_bytes() for p in target.iterdir()}
    assert len(before[wal.name]) > 32
    try:
        with pytest.raises(ProjectError, match="DATABASE_RECOVERY_REQUIRED"):
            if store is None:
                store = Projects(target, read_only=(access == "readonly"))
            store.for_owner("local").list()
    finally:
        assert before == {p.name: p.read_bytes() for p in target.iterdir()}
    # 仅在新建的测试目录里与同一时点的正确主库配对，验证被保留的提交。
    restored = tmp_path / "restored"
    restored.mkdir()
    (restored / db.name).write_bytes(intact)
    (restored / wal.name).write_bytes(wal.read_bytes())
    with closing(sqlite3.connect(restored / db.name)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("SELECT value FROM items").fetchall() == [("已经提交",)]
