"""项目索引和文件目录边界。授权主体只能由本机服务注入。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import sqlite3
import json
import stat
import re
from secrets import token_hex
from unicodedata import category, normalize

from alembic import command
from alembic.config import Config
import sqlalchemy as sa
from sqlalchemy.pool import NullPool


class ProjectError(Exception):
    pass


class RollbackJournalError(ProjectError):
    """非空回滚日志必须连同数据库保留，不能由应用猜测能否丢弃。"""


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def name_of(value):
    if not isinstance(value, str):
        raise ProjectError("INVALID_NAME")
    value = normalize("NFC", value.strip())
    if (not 1 <= len(value) <= 200 or not any(c.isprintable() and not c.isspace() for c in value)
            or any(category(c) in ("Cc", "Cs") for c in value)):
        raise ProjectError("INVALID_NAME")
    return value


def public(row):
    return {"contract": "project", "contract_version": "1.0",
            **{key: row[key] for key in ("project_id", "name", "status", "created_at", "updated_at")}}


def directory(path):
    if path.is_symlink() or path.is_junction() or not path.is_dir() or path.resolve() != path:
        raise ProjectError("INVALID_DIRECTORY")
    return path


def _check_write_target(connection, root):
    """新库才能启用 WAL。每次重连都核对基础表，避免错库被自动迁移。"""
    def matches(rows, names):
        # 列名、非空约束、首列主键，均来自 0001 和 Alembic 版本表。
        return [(r[1], r[3], r[5]) for r in rows] == [
            (name, 1, int(i == 0)) for i, name in enumerate(names)]

    if connection.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        if connection.execute("PRAGMA page_count").fetchone()[0] or any(root.glob("prj_*")):
            raise ProjectError("INVALID_DATABASE")
        if connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise ProjectError("WAL_REQUIRED")
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
    # 初次建库中断可留下空 WAL 库，完整回退后只剩空的版本表。
    if tables <= {"alembic_version"}:
        if (any(root.glob("prj_*")) or connection.execute("PRAGMA application_id").fetchone()[0]
                or connection.execute("PRAGMA user_version").fetchone()[0]
                or connection.execute("SELECT 1 FROM sqlite_master WHERE type IN ('view','trigger')").fetchone()):
            raise ProjectError("INVALID_DATABASE")
        if not tables:
            if connection.execute("SELECT 1 FROM sqlite_master").fetchone():
                raise ProjectError("INVALID_DATABASE")
            return
    if ("alembic_version" not in tables
            or not matches(connection.execute("PRAGMA table_info(alembic_version)"), ["version_num"])):
        raise ProjectError("INVALID_DATABASE")
    versions = connection.execute("SELECT version_num FROM alembic_version LIMIT 2").fetchall()
    if not versions and tables == {"alembic_version"}:
        return
    names = ["project_id", "owner", "name", "status", "created_at", "updated_at"]
    if ("projects" not in tables or len(versions) != 1 or not versions[0][0]
            or not matches(connection.execute("PRAGMA table_info(projects)"), names)):
        raise ProjectError("INVALID_DATABASE")


class Projects:
    def __init__(self, root, *, read_only=False):
        path = Path(root)
        if not path.is_absolute() or str(path).startswith(("//", "\\\\")):
            raise ProjectError("LOCAL_DISK_REQUIRED")
        self.read_only = read_only
        if not read_only:
            path.mkdir(parents=True, exist_ok=True)
        self.root = directory(path)
        db = self.root / "archflow.db"
        self._guard(db)

        def connect():
            pending = self._guard(db)
            if read_only:
                # mode=ro 保留 SQLite 对其他连接提交的可见性，禁止用 immutable 跳过 WAL。
                return sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, check_same_thread=False)
            if pending:
                # 即使没执行写语句，最后一个读写连接关闭时也可能把日志合入误选的主库。
                # 先用只读连接看见全部提交。真正建连后仍按原规则重新检查。
                check = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
                try:
                    if check.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                        raise ProjectError("INVALID_DATABASE")
                    _check_write_target(check, self.root)
                finally:
                    check.close()
                self._guard(db)
            return sqlite3.connect(db, check_same_thread=False)

        self.engine = sa.create_engine("sqlite://", creator=connect, poolclass=NullPool)

        @sa.event.listens_for(self.engine, "connect")
        def configure(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=5000")
            if read_only:
                connection.execute("PRAGMA query_only=ON")
                if connection.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                    raise ProjectError("WAL_REQUIRED")
            else:
                try:
                    _check_write_target(connection, self.root)
                except Exception:
                    connection.close()
                    raise

    def _guard(self, db):
        directory(self.root)
        size = 0
        pending = False
        for check in (db, db.with_name("archflow.db-wal"), db.with_name("archflow.db-shm"),
                      db.with_name("archflow.db-journal")):
            # SQLite 会在最后一个连接关闭时删除日志。一次取样，禁止跟随链接。
            try:
                info = check.lstat()
            except FileNotFoundError:
                continue
            # Linux 的日志在 lstat 时若正好被解除链接，可见 0 个目录项。
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise ProjectError("INVALID_DATABASE")
            # 本项目使用 WAL。打开误选库前拒绝非空回滚日志，防止 SQLite 自动恢复并改写它。
            if check.name == "archflow.db-journal" and info.st_nlink and info.st_size:
                raise RollbackJournalError("INVALID_DATABASE")
            if check == db and info.st_nlink:
                size = info.st_size
            if check.name == "archflow.db-wal" and info.st_nlink and info.st_size:
                pending = True
        # 主库与非空 WAL 必须成对。即使只读连接也不能拿空文件试开日志。
        if not size and (pending or self.read_only or any(self.root.glob("prj_*"))):
            raise ProjectError("DATABASE_RECOVERY_REQUIRED")
        return pending

    def require_write(self):
        if self.read_only:
            raise ProjectError("READ_ONLY")

    def migrate(self, *, rollback=False, extensions=(), target=None):
        self.require_write()
        config = Config()
        location = Path(__file__).resolve().parent / "migrations"
        config.set_main_option("script_location", str(location).replace("%", "%%"))
        versions = [location / "versions", *map(Path, extensions)]
        if not all(path.is_dir() and path.is_absolute() and os.pathsep not in str(path)
                   for path in versions):
            raise ProjectError("INVALID_MIGRATION_PATH")
        config.set_main_option("path_separator", "os")
        paths = os.pathsep.join(map(str, versions))
        config.set_main_option("version_locations", paths.replace("%", "%%"))
        with self.engine.begin() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            config.attributes["connection"] = conn
            if rollback:
                command.downgrade(config, target or "base")
            else:
                command.upgrade(config, target or "head")

    def for_owner(self, principal):
        if not isinstance(principal, str) or not re.fullmatch(r"[a-z0-9_-]{1,128}", principal):
            raise ProjectError("AUTH_DENIED")
        return Workspace(self, principal)


class Workspace:
    def __init__(self, store, owner):
        self.store = store
        self.owner = owner

    def list(self):
        with self.store.engine.connect() as conn:
            rows = conn.execute(sa.text("SELECT * FROM projects WHERE owner=:owner "
                                        "ORDER BY updated_at DESC, project_id"), {"owner": self.owner})
            return [public(row) for row in rows.mappings()]

    def create(self, value):
        self.store.require_write()
        name = name_of(value)
        key, now = "prj_" + token_hex(12), timestamp()
        row = dict(project_id=key, owner=self.owner, name=name, status="active",
                   created_at=now, updated_at=now)
        folder = self.store.root / key
        directory(self.store.root)
        folder.mkdir()
        try:
            with self.store.engine.begin() as conn:
                for kind in ("files", "tasks"):
                    (folder / kind).mkdir()
                conn.execute(sa.text("INSERT INTO projects "
                                     "(project_id,owner,name,status,created_at,updated_at) VALUES "
                                     "(:project_id,:owner,:name,:status,:created_at,:updated_at)"), row)
        except Exception:
            # 仅移除本次创建的空目录，异常文件保留供排查。
            for item in (folder / "tasks", folder / "files", folder):
                try:
                    item.rmdir()
                except OSError:
                    pass
            raise
        return public(row)

    def _row(self, conn, key):
        if not isinstance(key, str) or not re.fullmatch(r"prj_[0-9a-z]{8,32}", key):
            raise ProjectError("PROJECT_NOT_FOUND")
        row = conn.execute(sa.text("SELECT * FROM projects WHERE project_id=:key AND owner=:owner"),
                           {"key": key, "owner": self.owner}).mappings().first()
        if row is None:
            raise ProjectError("PROJECT_NOT_FOUND")
        return row

    def open(self, key):
        with self.store.engine.connect() as conn:
            row = self._row(conn, key)
            directory(directory(self.store.root) / key)
            return public(row)

    def update(self, key, *, expected, name=None, archive=False):
        self.store.require_write()
        with self.store.engine.begin() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = self._row(conn, key)
            if row["updated_at"] != expected:
                raise ProjectError("VERSION_STALE")
            if row["status"] != "active":
                raise ProjectError("PROJECT_ARCHIVED")
            if bool(archive) == (name is not None):
                raise ProjectError("INVALID_CHANGE")
            if archive and sa.inspect(conn).has_table("runs"):
                # 与任务认领同一写事务。兼容尚未安装 0003 的项目库。
                records = conn.exec_driver_sql(
                    "SELECT record FROM runs WHERE project_id=?", (key,))
                for raw, in records:
                    try:
                        status = json.loads(raw)["run"]["status"]
                    except (TypeError, KeyError, ValueError) as exc:
                        raise ProjectError("STATE_INCONSISTENT") from exc
                    if status == "running":
                        raise ProjectError("PROJECT_HAS_RUNNING_JOB")
            now = timestamp()
            if now <= expected:
                # 时间戳同时用作乐观锁，时钟回拨时仍须单调递增。
                prior = datetime.fromisoformat(expected)
                now = (prior + timedelta(microseconds=1)).isoformat(
                    timespec="microseconds").replace("+00:00", "Z")
            params = dict(name=row["name"] if archive else name_of(name), key=key, owner=self.owner,
                          status="archived" if archive else "active", now=now)
            conn.execute(sa.text("UPDATE projects SET name=:name,status=:status,updated_at=:now "
                                 "WHERE project_id=:key AND owner=:owner"), params)
            return public(self._row(conn, key))

    def scope(self, key, kind):
        self.store.require_write()
        if kind not in ("files", "tasks"):
            raise ProjectError("INVALID_DIRECTORY")
        if self.open(key)["status"] != "active":
            raise ProjectError("PROJECT_ARCHIVED")
        return directory(self.store.root / key / kind)
