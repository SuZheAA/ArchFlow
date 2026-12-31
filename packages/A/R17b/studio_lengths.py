"""对校样的已存文字做本机长度预览。不给前端文件路径或模型执行权限。"""
from pydantic import BaseModel, ConfigDict, Field

from packages.A.R02b.compiler import InvalidBrief
from packages.A.R02b.sdxl import preview_lengths
from packages.A.R04c.workflow import capability
from packages.A.R16b.projects import ProjectError


class LengthRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    source: int = Field(ge=0)
    configuration: str = Field(pattern="^[0-9a-f]{64}$")


def install(app, flow, pid, sources, load, serial, paths):
    python, model = paths

    @app.post("/api/studio/lengths")
    def lengths(body: LengthRequest):
        if body.source >= len(sources) or body.configuration != sources[body.source]:
            raise ProjectError("SOURCE_MISMATCH")
        with serial, flow.archive.ws.store.engine.connect() as db:
            stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
            request, ref = load(body.source)
            brief = request["brief"]
            snapshot = flow.templates.load(pid, brief["design_brief_id"], brief["version"],
                                           request["capability_id"])
            if snapshot["prompt"] != request["prompt"]:
                raise ProjectError("VERSION_STALE")
            try:
                report = preview_lengths(snapshot, capability(), pe_python=python, model_dir=model)
            except InvalidBrief:
                raise ProjectError("TOKENIZER_UNAVAILABLE") from None
            # 分词可能耗时，返回前重读文件、权限与配置，并检查其它连接的提交。
            if (load(body.source) != (request, ref)
                    or db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp):
                raise ProjectError("VERSION_STALE")
            return dict(source=body.source, configuration=body.configuration, report=report)
