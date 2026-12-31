"""只在临时测试库占写锁，检查服务不会自行补做写操作。"""
import asyncio
from contextlib import closing
import sqlite3

import httpx
from sqlalchemy.exc import OperationalError

from packages.A.R16b.routes import local_app
from packages.A.R16b.workbench import create


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                             base_url="http://127.0.0.1")


def refused(response):
    assert response.status_code == 503
    assert response.json() == {"detail": "DATABASE_BUSY"}
    assert response.headers["cache-control"] == "no-store"


def test_held_writer_then_manual_retry(tmp_path):
    app = create(tmp_path)

    async def check():
        async with client(app) as c:
            root = "/api/projects"
            row = (await c.post(root, json={"name": "原项目"})).json()
            url = root + "/" + row["project_id"]
            change = {"name": "修改后", "expected": row["updated_at"]}
            with closing(sqlite3.connect(tmp_path / "archflow.db")) as writer:
                writer.execute("BEGIN IMMEDIATE")
                assert (await c.get(url)).json() == row
                refused(await c.patch(url, json=change))
                assert (await c.get(url)).json() == row
                writer.rollback()
            assert (await c.get(url)).json() == row
            assert (await c.patch(url, json=change)).json()["name"] == "修改后"
            assert (await c.patch(url, json=change)).status_code == 409
    asyncio.run(check())


def test_native_wrapped_and_unrelated_errors(tmp_path):
    app = local_app(tmp_path, "local")

    @app.get("/probe/{code}")
    def probe(code: int):
        error = sqlite3.OperationalError("untrusted database is locked")
        error.sqlite_errorcode = code
        if code == sqlite3.SQLITE_LOCKED:
            raise error
        raise OperationalError("statement", {"private": "test"}, error)

    async def check():
        async with client(app) as c:
            for code in (sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_BUSY_SNAPSHOT):
                refused(await c.get(f"/probe/{code}"))
            other = await c.get(f"/probe/{sqlite3.SQLITE_IOERR}")
            assert other.status_code == 500 and "DATABASE_BUSY" not in other.text
            assert "untrusted" not in other.text and "private" not in other.text
    asyncio.run(check())
