"""同一回环端口上的两个独立库。只启用命令行选定的本机模拟记录。"""
import json
from pathlib import Path
import sqlite3
import stat

from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError

from packages.A.R04c.workflow import Workflow, capability
from packages.A.R17b.preview import Preview
from packages.A.R17b.studio import studio
from .projects import ProjectError, Projects, directory
from .workbench import create


def _sources(root, records):
    if not records or len(set(records)) != len(records):
        raise ProjectError("APPROVAL_MISSING")
    repo = Path(__file__).resolve().parents[3]
    for path in (root, *records):
        if (not path.is_absolute() or str(path).startswith(("//", "\\\\"))
                or path.resolve() != path or path.is_relative_to(repo) or repo.is_relative_to(path)):
            raise ProjectError("INVALID_DIRECTORY")
    source = directory(records[0].parent)
    if root.is_relative_to(source) or source.is_relative_to(root):
        raise ProjectError("INVALID_DIRECTORY")
    # 核对期间使用只读连接。项目库和校样库不能嵌套，只接受启动参数列出的记录。
    database = directory(source / "isolated")
    store = Projects(database, read_only=True)
    try:
        flow = Workflow(store.for_owner("local"))
        pid, keys = None, []
        for path in records:
            info = path.lstat()
            if (path.parent != source or path.suffix != ".json" or ":" in path.name
                    or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                raise ProjectError("INVALID_DIRECTORY")
            data = json.loads(path.read_bytes())
            run = (data.get("record") or data["result"])["run"]
            if pid is not None and pid != run["project_id"]:
                raise ProjectError("SOURCE_MISMATCH")
            pid = run["project_id"]
            key = data["configuration"]
            config = flow.configs.load(pid, key)
            if (key in keys or config["mode"] != "simulated" or config["capability"] != capability()
                    or config["request"]["task"] != "image_to_image"):
                raise ProjectError("SOURCE_MISMATCH")
            Preview(flow, pid, key, run["run_id"]).read()
            keys.append(key)
        return database, pid, keys
    finally:
        store.engine.dispose()


def combined(root, records, ui, token, *, allow_version_save=False, resume_parents=()):
    if not token:
        raise ProjectError("APPROVAL_MISSING")
    try:
        database, pid, keys = _sources(root, records)
    except (SQLAlchemyError, sqlite3.DatabaseError, OSError, RuntimeError,
            ValueError, TypeError, LookupError, AttributeError, OverflowError) as exc:
        raise ProjectError("INVALID_STUDIO") from exc
    # 按已核验的记录名绑定配置，不将父版参数当作可读取的新文件路径。
    selected = {path.name: key for path, key in zip(records, keys)}
    parents = []
    for name, version in resume_parents:
        if not allow_version_save or name not in selected:
            raise ProjectError("APPROVAL_MISSING")
        parents.append((selected[name], version))
    images = Workflow(Projects(database).for_owner("local"))
    panel = studio(images, pid, keys, 8789, token, allow_version_save=allow_version_save,
                   resume_parents=parents)
    app = create(root)
    # 先匹配 /api/projects 与主工作台。其余路径走原校样服务，包括令牌与同源检查。
    app.mount("/projects", StaticFiles(directory=ui, html=True))
    app.mount("/", panel)
    return app
