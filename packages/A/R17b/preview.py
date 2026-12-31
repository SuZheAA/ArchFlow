"""本地预览。工作区与配置由可信调用方指定，浏览器只能按序号查看。"""
import argparse
import json
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from threading import Lock

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse

from packages.A.R02b.compiler import InvalidBrief, digest
from packages.A.R04c import workflow
from packages.A.R17a.configuration import inspect_source
from packages.A.R16b.projects import ProjectError, Projects
from packages.A.R16e.jobs import Jobs


class Preview:
    def __init__(self, flow, pid, key, rid):
        self.flow, self.pid, self.key, self.rid = flow, pid, key, rid

    def read(self, number=None, image=None):
        try:
            return self._read(number, image)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            raise ProjectError("STATE_INCONSISTENT") from exc

    def _read(self, number, image):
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
        if (run["project_id"] != pid or run["run_id"] != self.rid
                or item["mode"] != "simulated"):
            raise ProjectError("SOURCE_MISMATCH")
        view = flow.archive.view(pid, run["request"]["source_view_id"])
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
        if current["attempt_no"] != number:
            raise ProjectError("STATE_INCONSISTENT")
        effective = run["effective_attempt_no"]
        valid = effective == number
        original, raw = flow.archive.read(pid, view["asset_id"])
        if original["role"] != "original" or ((archived or stale) and original["sha256"] != ref["original_sha256"]):
            raise ProjectError("SOURCE_MISMATCH")
        if image == "original":
            return original, raw
        result = item["result"]
        output = None
        if valid:
            if (run["status"] != "succeeded" or current["status"] != "succeeded"
                    or not result or not result["simulated"] or result["status"] != "valid"
                    or result["project_id"] != pid or result["run_id"] != self.rid
                    or result["attempt_no"] != number or not item["output"]
                    or item["output"]["asset_id"] != result["asset_id"]):
                raise ProjectError("SOURCE_MISMATCH")
            output, data = flow.archive.read(pid, result["asset_id"])
            if (output["role"] != "output" or output["origin"]["run_id"] != self.rid
                    or output["origin"]["attempt_no"] != number or output != item["output"]):
                raise ProjectError("SOURCE_MISMATCH")
            if image == "output":
                return output, data
        if image is not None:
            raise ProjectError("REF_MISSING")
        if valid != (current["status"] == "succeeded"):
            raise ProjectError("STATE_INCONSISTENT")
        return dict(run=self.rid, archived=archived, stale=stale, host=view["host"]["kind"], projection=view["projection"],
                    simulated=True, original=original["pixel_size"],
                    output=output["pixel_size"] if valid else None,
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
        return self.read()

    def retry(self, expected):
        state = self.read(expected)
        if not state["retryable"]:
            raise ProjectError("STATE_INCONSISTENT")
        self.flow.retry(self.pid, self.key, self.rid, expected)
        return self.execute(expected + 1)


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
    def state(slot: int, number: int | None = None):
        with lock:
            return pick(slot).read(number)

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
