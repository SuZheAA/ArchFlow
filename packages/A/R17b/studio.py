"""只在独立模拟库启用。沿用 R17b 的本机令牌、只读原图与尝试预览。"""
import argparse
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock

from fastapi import Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from packages.A.R02b.compiler import digest
from packages.A.R04c.workflow import Workflow, CID, capability
from packages.A.R16b.projects import Projects, ProjectError
from .preview import Preview, application
from .studio_edges import EdgeRequest, preview
from .studio_templates import catalog, confirm_assets


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


async def _unambiguous(request: Request):
    # FastAPI 交给模型的是已折叠同名键的字典。只在提交和版本回执链检查缓存的原文。
    try:
        json.loads(await request.body(), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise RequestValidationError([]) from None


class Submit(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    source: int = Field(ge=0)
    configuration: str = Field(pattern="^[0-9a-f]{64}$")
    seed: int = Field(ge=0, lt=2**32)
    confirmed: bool


def studio(flow, pid, keys, port, token, *, allow_version_save=False, resume_parents=(),
           also_configurations=(), length_paths=None, draft_preview=False, input_preview=False, canny_preview=False):
    """keys 只能由本机操作者指定。客户端不能增加素材、模板或适配器。"""
    primary, alternatives = tuple(keys), tuple(also_configurations)
    if not primary or not token:
        raise ProjectError("APPROVAL_MISSING")
    sources = primary + tuple(key for _, key in alternatives)
    if alternatives:
        catalog(flow, pid, primary, sources, alternatives)
    panels = []
    app = application(panels, port, token)
    serial = Lock()
    register = choices = None
    lookup_enabled = False
    if resume_parents and not allow_version_save:
        raise ProjectError("APPROVAL_MISSING")
    if allow_version_save:
        from .studio_versions import install
        register, choices, lookup_enabled = install(
            app, flow, pid, panels, serial, sources, resume_parents, check_fields=_unambiguous)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        # 默认错误体会回显输入，NaN 和无穷大还会导致响应序列化失败。
        return Response(status_code=422)

    @app.exception_handler(sqlite3.DatabaseError)
    @app.exception_handler(SQLAlchemyError)
    @app.exception_handler(OSError)
    async def storage_error(request, exc):
        return Response(status_code=503)

    def configuration(i):
        if not 0 <= i < len(sources):
            raise ProjectError("REF_MISSING")
        config = flow.configs.load(pid, sources[i])
        req = config["request"]
        if (config["mode"] != "simulated" or config["capability"] != capability()
                or req["task"] != "image_to_image" or req["capability_id"] != CID):
            raise ProjectError("SOURCE_MISMATCH")
        return config

    def load(i):
        config = configuration(i)
        return config["request"], config["reference"]

    if canny_preview and not input_preview:
        raise ProjectError("REF_MISSING")
    if input_preview and not draft_preview:
        raise ProjectError("REF_MISSING")
    if draft_preview:
        if length_paths is None:
            raise ProjectError("REF_MISSING")
        from .studio_draft import install as install_draft
        install_draft(app, flow, pid, sources, load, serial, length_paths, inputs=input_preview, canny=canny_preview)

    if length_paths is not None:
        from .studio_lengths import install as install_lengths
        install_lengths(app, flow, pid, sources, load, serial, length_paths)

    @app.get("/api/studio/sources")
    def count(menu: bool = False):
        if menu and alternatives:
            return catalog(flow, pid, primary, sources, alternatives, omit_denied=True)
        return len(sources)

    @contextmanager
    def reading(index, response=None):
        # 提示、父版选择与原图均依赖同一组已登记输入。
        with flow.archive.ws.store.engine.connect() as db:
            stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
            req, ref = load(index)
            view = ref["view"]
            assets = {view["asset_id"], view["normalization"]["asset_id"]}
            yield req, ref, assets
            expiry = confirm_assets(flow, pid, db, stamp, assets)
            if response is not None:
                response.headers["X-Source-Expires-Ms"] = "none" if expiry is None else str(expiry)

    @app.get("/api/studio/source")
    def source(index: int, response: Response):
        with reading(index, response) as (req, ref, assets):
            view = ref["view"]
            result = dict(configuration=sources[index], host=view["host"]["kind"],
                          projection=view["projection"], sha256=ref["original_sha256"],
                          version=req["brief"]["version"], prompt=req["prompt"]["positive"],
                          seed=req["settings"][0]["value"], model=capability()["model"]["model_id"])
            if length_paths is not None:
                result["length_preview"] = True
            if draft_preview:
                result["draft_preview"] = True
            if input_preview:
                result["input_preview"] = True
            if canny_preview:
                result["canny_preview"] = True
            if lookup_enabled:
                result["lookup_project"] = pid
            if choices:
                parents = choices(sources[index], assets)
                if parents:
                    result["parents"] = parents
            return result

    @app.get("/api/studio/image")
    def original(index: int):
        with reading(index) as (_, ref, _assets):
            row, data = flow.archive.read(pid, ref["view"]["asset_id"])
            if row["sha256"] != ref["original_sha256"]:
                raise ProjectError("DIGEST_MISMATCH")
            return Response(data, media_type=row["media_type"])

    @app.post("/api/studio/edges")
    def edges(body: EdgeRequest):
        with serial:
            if (body.source >= len(sources) or sources[body.source] != body.configuration
                    or body.low >= body.high):
                raise ProjectError("PARAMETER_INVALID")
            return preview(flow.archive, pid, load, body)

    @app.post("/api/studio/submit", dependencies=[Depends(_unambiguous)])
    def submit(body: Submit):
        with serial:
            config = configuration(body.source)
            if not body.confirmed or body.configuration != sources[body.source]:
                raise ProjectError("SOURCE_MISMATCH")
            # 固定已确认的完整快照。原图摘要不包含相机，任务请求也只记录视图号。
            req = config["request"]
            settings = [dict(name="seed", value=body.seed, source="explicit")]
            expected = digest(dict(config, request=dict(req, settings=settings)))
            brief = req["brief"]
            key = flow.configure(pid, brief["design_brief_id"], brief["version"],
                                 req["source_view_id"], body.seed)
            if key != expected:
                raise ProjectError("SOURCE_MISMATCH")
            item, created = flow.submit(pid, key, "studio-" + key)
            rid = item["run"]["run_id"]
            panel = Preview(flow, pid, key, rid)
            state = panel.execute(1) if created else panel.read()
            slot = next((i for i, p in enumerate(panels) if isinstance(p, Preview) and p.rid == rid),
                        len(panels))
            if slot == len(panels):
                panels.append(panel)
            current = state["attempts"][-1]
            result = dict(slot=slot, run=rid, created=created, configuration=key,
                          status=current["status"], simulated=True)
            if current["status"] == "running":
                result.update(project=pid, attempt=current["number"])
            if register is not None and current["status"] == "succeeded":
                register(slot, state["effective"], sources[body.source])
                result.update(can_save=True, attempt=state["effective"])
            return result

    @app.get("/studio")
    def page():
        return FileResponse(Path(__file__).with_name("studio.html"))

    @app.get("/studio.js")
    def script():
        return FileResponse(Path(__file__).with_name("studio.js"), media_type="text/javascript")

    @app.get("/studio.css")
    def style():
        return FileResponse(Path(__file__).with_name("studio.css"), media_type="text/css")

    return app


def main():
    cli = argparse.ArgumentParser(description="仅对已备份的独立 R04c 模拟库写入校样", allow_abbrev=False)
    cli.add_argument("root", type=Path)
    cli.add_argument("records", nargs="+")
    cli.add_argument("--port", type=int, default=8731)
    cli.add_argument("--allow-simulated-write", action="store_true", required=True)
    cli.add_argument("--also-configuration", nargs=2, action="append", default=[],
                     metavar=("RECORD", "CONFIGURATION"),
                     help="为所选记录开放同一模板的其他已存版本，须同视图同种子，可重复")
    cli.add_argument("--sdxl-lengths", nargs=2, type=Path, metavar=("PE_PYTHON", "MODEL_ROOT"),
                     help="启用本机 SDXL 长度预览，仅接受受信 PE 解释器和底模目录绝对路径")
    cli.add_argument("--sdxl-canny", action="store_true",
                     help="启用本机 Canny 条件张量核对，须启用 --sdxl-inputs")
    cli.add_argument("--sdxl-inputs", action="store_true",
                     help="启用独立 CPU 输入核对，须提供 --sdxl-draft，不加载权重")
    cli.add_argument("--sdxl-draft", action="store_true",
                     help="同时启用只读图生图草案，须提供 --sdxl-lengths")
    cli.add_argument("--allow-version-save", action="store_true",
                     help="仅在已准备好 R08a 的隔离库启用版本保存，不迁移数据库")
    cli.add_argument("--resume-parent", nargs=2, action="append", default=[], metavar=("RECORD", "VERSION"),
                     help="为已选任务指定完整的历史父版号，可重复，不自动选中")
    args = cli.parse_args()
    if any(name not in args.records for name, _ in args.also_configuration):
        cli.error("补充配置须绑定已选择的任务文件")
    if args.resume_parent and (not args.allow_version_save or
                               any(name not in args.records for name, _ in args.resume_parent)):
        cli.error("恢复父版须启用版本保存并指定已选任务文件")
    if args.sdxl_canny and not args.sdxl_inputs:
        cli.error("核对边缘张量须启用输入核对")
    if args.sdxl_inputs and not args.sdxl_draft:
        cli.error("核对输入须启用草案")
    if args.sdxl_draft and not args.sdxl_lengths:
        cli.error("核对草案须提供本机分词路径")
    if args.sdxl_lengths and any(not p.is_absolute() or p.anchor.startswith(("//", "\\\\"))
                                 for p in args.sdxl_lengths):
        cli.error("请使用本机 PE 解释器及模型目录绝对路径")
    root = args.root
    db = root / "isolated"
    if (not root.is_absolute() or not (db / "archflow.db").is_file()
            or not 1024 <= args.port <= 65535):
        cli.error("请核对本地模拟库和端口")
    try:
        projects = Projects(db)
        if not (db / "archflow.db").stat().st_size:
            cli.error("项目库为空")
        flow = Workflow(projects.for_owner("local"))
        pid, keys = None, []
        for name in args.records:
            path = root / name
            if (Path(name).name != name or ":" in name or not name.endswith(".json")
                    or not path.is_file() or path.resolve() != path):
                cli.error("请选择本目录的任务 JSON 文件")
            data = json.loads(path.read_bytes())
            run = (data.get("record") or data["result"])["run"]
            if pid is not None and pid != run["project_id"]:
                cli.error("请选择同一项目中的记录")
            pid = run["project_id"]
            key = data["configuration"]
            flow.configs.load(pid, key)
            Preview(flow, pid, key, run["run_id"]).read()
            keys.append(key)
        token = token_urlsafe(32)
        selected = dict(zip(args.records, keys))
        parents = [(selected[name], version) for name, version in args.resume_parent]
        also = [(selected[name], key) for name, key in args.also_configuration]
        app = studio(flow, pid, keys, args.port, token, allow_version_save=args.allow_version_save,
                     resume_parents=parents, also_configurations=also,
                     length_paths=args.sdxl_lengths, draft_preview=args.sdxl_draft,
                     input_preview=args.sdxl_inputs, canny_preview=args.sdxl_canny)
    except (ProjectError, SQLAlchemyError, sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, AttributeError):
        cli.error("读取失败，请核对项目、记录、授权和所需的库版本")
    import uvicorn
    print(f"本机离线模拟 http://127.0.0.1:{args.port}/studio#{token}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
