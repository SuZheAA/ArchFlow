"""本地预览。工作区与配置由可信调用方指定，浏览器只能按序号查看。"""
import argparse
from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from threading import Lock

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from sqlalchemy.exc import SQLAlchemyError

from packages.A.R02b.compiler import InvalidBrief, digest, validate
from packages.A.R04c import workflow
from packages.A.R17a.configuration import inspect_source
from packages.A.R16b.projects import ProjectError, Projects
from packages.A.R16c.archive import check_rights
from packages.A.R16e.jobs import Jobs


def _check_request_types(request):
    # 规范摘要可能把整数与等值小数视为相同。归档、旧能力和活动任务均须核对。
    brief = request["brief"]
    settings = request["settings"]
    if (type(brief["version"]) is not int or not 1 <= brief["version"] < 2**53
            or type(settings) is not list or len(settings) != 1
            or settings[0]["name"] != "seed" or settings[0]["source"] != "explicit"
            or type(settings[0]["value"]) is not int or not 0 <= settings[0]["value"] < 2**32):
        raise ProjectError("SOURCE_MISMATCH")


def _check_history(item):
    """原图和旧尝试也会展示任务信息，必须先核对整条登记。"""
    run = item["run"]
    validate(run, "run")
    attempts = run["attempts"]
    if not attempts or run["status"] != attempts[-1]["status"]:
        raise ProjectError("STATE_INCONSISTENT")
    seen = set()
    owners = {}
    for n, attempt in enumerate(attempts, 1):
        aid = attempt["attempt_id"]
        running = attempt["status"] == "running"
        receipt, late = attempt["receipt_id"], attempt["late_receipt_ids"]
        if (type(attempt["attempt_no"]) is not int or attempt["attempt_no"] != n
                or not aid.strip() or aid in seen
                or (n < len(attempts) and attempt["status"] != "failed")
                or running != (receipt is None) or (running and late)):
            raise ProjectError("STATE_INCONSISTENT")
        seen.add(aid)
        # 契约已限制迟到列表内不重复。本次终态回执可以在同次迟到列表出现一次。
        for rid in late + ([] if receipt is None else [receipt]):
            if not rid.strip() or owners.setdefault(rid, n) != n:
                raise ProjectError("STATE_INCONSISTENT")

    effective, result, output = run["effective_attempt_no"], item["result"], item["output"]
    if run["status"] != "succeeded":
        if effective is not None or result is not None or output is not None:
            raise ProjectError("STATE_INCONSISTENT")
        return
    validate(result, "result")
    validate(output, "asset")
    if (type(effective) is not int or effective != len(attempts)
            or not result["simulated"] or result["status"] != "valid"
            or result["project_id"] != run["project_id"] or result["run_id"] != run["run_id"]
            or type(result["attempt_no"]) is not int or result["attempt_no"] != effective
            or output["project_id"] != run["project_id"] or output["role"] != "output"
            or output["asset_id"] != result["asset_id"]
            or type(output["origin"]["attempt_no"]) is not int
            or output["origin"] != dict(type="run_output", run_id=run["run_id"], attempt_no=effective)):
        raise ProjectError("SOURCE_MISMATCH")


class Preview:
    def __init__(self, flow, pid, key, rid):
        self.flow, self.pid, self.key, self.rid = flow, pid, key, rid

    def read(self, number=None, image=None, *, display=None):
        try:
            archive = self.flow.archive
            with archive.ws.store.engine.connect() as db:
                stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
                assets = []
                result = self._read(number, image, assets)
                # 本地配置变化不会递增数据库版本。读完图片后、核对授权前重读快照。
                self.flow.configs._stored(self.pid, self.key)
                # 多次读取之间可能发生撤权或迟到回执。自然到期不会改变数据库版本。
                rights = [archive._get(db, self.pid, aid)["rights"] for aid in assets]
                for permission in rights:
                    check_rights(permission)
                if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
                    raise ProjectError("STATE_INCONSISTENT")
                if display is not None:
                    _limit(display, rights)
                return result
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError, OverflowError) as exc:
            raise ProjectError("STATE_INCONSISTENT") from exc

    def _read(self, number, image, assets):
        flow, pid = self.flow, self.pid
        archived = flow.archive.ws.open(pid)["status"] == "archived"
        config = flow.configs._stored(pid, self.key)
        req = config["request"]
        stale = not archived and req["capability_id"] != workflow.CID
        if not archived and not stale:
            try:
                item = flow._bound(pid, self.key).read(pid, self.rid)
            except ProjectError as exc:
                if str(exc) != "VERSION_STALE":
                    raise
                stale = True
        if archived or stale:
            # 原配置仍须与任务、视图和现有授权一致，不重建旧执行环境。
            item = Jobs(flow.archive.ws).read(pid, self.rid)
            brief = req["brief"]
            snap = flow.templates.load(pid, brief["design_brief_id"], brief["version"],
                                       req["capability_id"])
            if (req != item["run"]["request"] or config["mode"] != "simulated"
                    or config["schema_version"] != 1 or req["task"] != "image_to_image"
                    or req["controls"] or req["parent_result_id"] is not None
                    or snap["snapshot_sha256"] != config["template_sha256"]
                    or snap["prompt"] != req["prompt"]
                    or snap["versions"]["capability"] != [req["capability_id"], digest(config["capability"])]):
                raise ProjectError("SOURCE_MISMATCH")
        run = item["run"]
        _check_request_types(req)
        _check_request_types(run["request"])
        if (run["project_id"] != pid or run["run_id"] != self.rid
                or item["mode"] != "simulated"):
            raise ProjectError("SOURCE_MISMATCH")
        _check_history(item)
        view = flow.archive.view(pid, run["request"]["source_view_id"])
        # 任务核对完成后又读取了一次登记。返回原图前仍须绑定刚才核对的视图。
        if not (archived or stale) and digest(view) != digest(config["reference"]["view"]):
            raise ProjectError("SOURCE_MISMATCH")
        if archived or stale:
            ref = config["reference"]
            if (req["input_asset_id"] != view["normalization"]["asset_id"]
                    or ref != inspect_source(flow.archive, pid, view, snap["brief"])):
                raise ProjectError("SOURCE_MISMATCH")
        attempts = run["attempts"]
        if number is None:
            number = len(attempts)
        if type(number) is not int or not 1 <= number <= len(attempts):
            raise ProjectError("REF_MISSING")
        current = attempts[number-1]
        effective = run["effective_attempt_no"]
        valid = effective == number
        original, raw = flow.archive.read(pid, view["asset_id"])
        if original["role"] != "original" or ((archived or stale) and original["sha256"] != ref["original_sha256"]):
            raise ProjectError("SOURCE_MISMATCH")
        assets.extend((view["asset_id"], view["normalization"]["asset_id"]))
        if image == "original":
            return original, raw
        result = item["result"]
        output = None
        if valid:
            output, data = flow.archive.read(pid, result["asset_id"])
            if (output["role"] != "output" or output["origin"]["run_id"] != self.rid
                    or output["origin"]["attempt_no"] != number or output != item["output"]):
                raise ProjectError("SOURCE_MISMATCH")
            assets.append(result["asset_id"])
            if image == "output":
                return output, data
        if image is not None:
            raise ProjectError("REF_MISSING")
        return dict(run=self.rid, archived=archived, stale=stale, host=view["host"]["kind"], projection=view["projection"],
                    simulated=True, original=original["pixel_size"],
                    output=output["pixel_size"] if valid else None,
                    original_sha256=original["sha256"],
                    output_sha256=output["sha256"] if valid else None,
                    selected=number, effective=effective,
                    retryable=bool(not archived and not stale and number == len(attempts) and run["status"] == "failed"
                                   and current["error"] and current["error"]["retryable"]),
                    attempts=[dict(number=a["attempt_no"], status=a["status"],
                                   error=a["error"]["code"] if a["error"] else None,
                                   late=len(a["late_receipt_ids"])) for a in attempts])

    def execute(self, number):
        """仅当同次失败已入账且当前授权和来源仍可验证，才返回可见状态。"""
        try:
            self.flow.execute(self.pid, self.key, self.rid, number)
        except ProjectError as exc:
            if str(exc) not in {"SOURCE_MISMATCH", "REF_MISSING", "VERSION_STALE", "DIGEST_MISMATCH"}:
                raise
            state = self.read()
            last = state["attempts"][-1]
            if (state["archived"] or state["stale"] or state["retryable"]
                    or last["number"] != number or last["status"] != "failed"
                    or last["error"] != str(exc)):
                raise
            return state
        # 超时回执和下一次认领可先于本次计算返回。仅刷新才能选择后续尝试。
        state = self.read()
        if state["selected"] != number:
            raise ProjectError("STATE_INCONSISTENT")
        return state

    def retry(self, expected):
        state = self.read(expected)
        if not state["retryable"]:
            raise ProjectError("STATE_INCONSISTENT")
        self.flow.retry(self.pid, self.key, self.rid, expected)
        return self.execute(expected + 1)


def _limit(reply, rights):
    # 不向页面发送授权原文。绝对时间防止标签页挂起，剩余时长防止客户端时钟回拨。
    if not rights:
        raise ProjectError("STATE_INCONSISTENT")
    end = min((int(datetime.fromisoformat(r["expires_at"]).timestamp() * 1000)
               for r in rights if r["expires_at"]), default=None)
    remaining = None
    if end is not None:
        remaining = end - int(datetime.now(timezone.utc).timestamp() * 1000)
        if remaining <= 0:
            raise ProjectError("AUTH_DENIED")
    reply.headers["X-Preview-Expires-Ms"] = str(end) if end is not None else "none"
    reply.headers["X-Preview-Remaining-Ms"] = str(remaining) if remaining is not None else "none"


def _display(panel, number, reply):
    if isinstance(panel, Preview):
        return panel.read(number, display=reply)
    # R17c 的父版可能使用不同的原件、归一图和输出。与读取状态共用一次变更检查。
    try:
        history, pid = panel.history, panel.pid
        flow = history.flow
        with history.ws.store.engine.connect() as db:
            stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
            result = panel.read(number)
            if result["version"] != panel.version:
                raise ProjectError("STATE_INCONSISTENT")
            assets = set()
            for node in history.trace(pid, panel.version):
                ref = node["candidate"]
                req = flow.configs._stored(pid, ref["configuration"])["request"]
                assets.update((ref["original_id"], req["input_asset_id"], ref["asset_id"]))
            rights = [flow.archive._get(db, pid, aid)["rights"] for aid in assets]
            for permission in rights:
                check_rights(permission)
            if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
                raise ProjectError("VERSION_STALE")
            _limit(reply, rights)
            return result
    except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ProjectError("STATE_INCONSISTENT") from exc


def application(previews, port, token):
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    origin = f"http://127.0.0.1:{port}"
    lock = Lock()

    @app.middleware("http")
    async def protect(request: Request, call_next):
        headers = request.headers
        if (headers.get("host") != origin[7:] or headers.get("origin", origin) != origin
                or headers.get("sec-fetch-site", "none") not in ("none", "same-origin")
                or (request.method == "POST" and headers.get("origin") != origin)
                or (request.url.path.startswith("/api/") and not compare_digest(
                    headers.get("x-preview", "").encode(), token.encode()))):
            return Response(status_code=403)
        response = await call_next(request)
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "default-src 'self'; img-src blob:; "
                                 "base-uri 'none'; frame-ancestors 'none'; object-src 'none'"})
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_parameter(request, exc):
        # 本机预览也不回显输入的参数值。
        return Response(status_code=422)

    @app.exception_handler(sqlite3.DatabaseError)
    @app.exception_handler(SQLAlchemyError)
    @app.exception_handler(OSError)
    async def storage_error(request, exc):
        # 重试提交后读回也可能失败。此处不能推断写入状态，更不能代为重试。
        return Response(status_code=503)

    @app.exception_handler(InvalidBrief)
    @app.exception_handler(ProjectError)
    async def problem(request, exc):
        return Response(status_code=409)

    def pick(slot):
        if not 0 <= slot < len(previews):
            raise ProjectError("REF_MISSING")
        return previews[slot]

    @app.get("/api/count")
    def count():
        return len(previews)

    @app.get("/api/compare/{left}/{right}/summary")
    def summary(left: int, right: int):
        with lock:
            compare = getattr(pick(left), "compare", None)
            if compare is None:
                raise ProjectError("SOURCE_MISMATCH")
            return compare(pick(right))

    @app.get("/api/{slot}")
    def state(slot: int, response: Response, number: int | None = None):
        with lock:
            return _display(pick(slot), number, response)

    @app.get("/api/{slot}/{number}/{image}")
    def picture(slot: int, number: int, image: str):
        with lock:
            row, raw = pick(slot).read(number, image)
            return Response(raw, media_type=row["media_type"])

    @app.post("/api/{slot}/{number}/retry")
    def retry(slot: int, number: int):
        with lock:
            return pick(slot).retry(number)

    @app.get("/")
    def page():
        return FileResponse(Path(__file__).with_name("index.html"))

    @app.get("/preview.js")
    def script():
        return FileResponse(Path(__file__).with_name("preview.js"), media_type="text/javascript")

    @app.get("/preview.css")
    def style():
        return FileResponse(Path(__file__).with_name("preview.css"), media_type="text/css")

    return app


def main():
    import uvicorn
    cli = argparse.ArgumentParser()
    cli.add_argument("root", type=Path, help="R04c 本机示例库上级目录")
    cli.add_argument("records", nargs="+", help="同一项目中的任务 JSON 文件名")
    cli.add_argument("--port", type=int, default=8717)
    args = cli.parse_args()
    db = args.root / "isolated"
    if not (db / "archflow.db").is_file() or not 1024 <= args.port <= 65535:
        cli.error("请检查数据库与端口")
    flow = workflow.Workflow(Projects(db).for_owner("local"))
    panels = []
    for name in args.records:
        if Path(name).name != name or not name.endswith(".json"):
            cli.error("只提供文件名")
        entry = json.loads((args.root/name).read_bytes())
        run = (entry.get("record") or entry["result"])["run"]
        if panels and panels[0].pid != run["project_id"]:
            cli.error("不能同时打开多个项目")
        panel = Preview(flow, run["project_id"], entry["configuration"], run["run_id"])
        try:
            panel.read()
        except ProjectError:
            cli.error("无法核验任务，请检查原编译器、模板、文件和当前授权")
        panels.append(panel)
    token = token_urlsafe(32)
    print(f"本机预览 http://127.0.0.1:{args.port}/#{token}", flush=True)
    uvicorn.run(application(panels, args.port, token), host="127.0.0.1",
                port=args.port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
