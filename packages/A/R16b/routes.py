"""本机单用户路由。项目号随请求携带，不维护全局当前项目。"""
import sqlite3

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import OperationalError

from .projects import ProjectError, Projects


class NewProject(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected: str
    name: str | None = None
    archive: bool = False


def install(app, store, principal, *, archive_guard=None):
    workspace = store.for_owner(principal)
    api = APIRouter(prefix="/api/projects")

    @app.exception_handler(sqlite3.OperationalError)
    @app.exception_handler(OperationalError)
    async def database_error(request: Request, exc):
        error = exc.orig if isinstance(exc, OperationalError) else exc
        # 扩展错误码低 8 位为 SQLite 主错误码。不要依赖驱动的本地化报错文字。
        if isinstance(error, sqlite3.OperationalError):
            code = getattr(error, "sqlite_errorcode", 0) & 255
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return JSONResponse({"detail": "DATABASE_BUSY"}, status_code=503,
                                    headers={"Cache-Control": "no-store"})
        raise exc

    @app.exception_handler(ProjectError)
    async def rejected(request: Request, exc: ProjectError):
        status = {"PROJECT_HAS_RUNNING_JOB": 423, "PROJECT_NOT_FOUND": 404, "INVALID_NAME": 422, "INVALID_CHANGE": 422,
                  "AUTH_DENIED": 403, "VERSION_STALE": 409}.get(str(exc), 409)
        return JSONResponse({"detail": str(exc)}, status_code=status)

    @api.get("")
    def projects():
        return workspace.list()

    @api.get("/{project_id}")
    def read(project_id: str):
        return workspace.open(project_id)

    @api.post("", status_code=201)
    def create(body: NewProject):
        return workspace.create(body.name)

    @api.patch("/{project_id}")
    def change(project_id: str, body: Change):
        if body.archive and archive_guard:
            with archive_guard(project_id):
                return workspace.update(project_id, **body.model_dump())
        return workspace.update(project_id, **body.model_dump())

    app.include_router(api)


def local_app(root, principal):
    store = Projects(root)
    store.migrate()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    install(app, store, principal)
    return app
