"""只按当前登记配置复算，浏览器不能提交提示、译文、路径或能力声明。"""
from fastapi import Request, Response
from pydantic import Field

from packages.A.R02b.compiler import InvalidBrief, TokenizerBusy, TokenizerStopped
from packages.A.R04c.sdxl_draft import prepare
from packages.A.R16b.projects import ProjectError
from packages.A.R16f import worker_guard
from .studio_lengths import LengthRequest, _preview


class DraftRequest(LengthRequest):
    seed: int = Field(ge=0, lt=2**32)
    strength: float = Field(gt=0, le=1, allow_inf_nan=False)
    steps: int = Field(default=20, ge=1, le=100)
    guidance_scale: float = Field(default=5, ge=0, le=20, allow_inf_nan=False)


class InputRequest(DraftRequest):
    draft_sha256: str = Field(pattern="^[0-9a-f]{64}$")


class CannyRequest(InputRequest):
    input_receipt_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    edge_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    low: int = Field(ge=0, le=32766)
    high: int = Field(ge=1, le=32767)


def install(app, flow, pid, sources, load, serial, paths, *, inputs=False, canny=False):
    python, model = paths

    @app.post("/api/studio/sdxl-draft")
    async def check(body: DraftRequest, request: Request):
        if body.source >= len(sources) or body.configuration != sources[body.source]:
            raise ProjectError("SOURCE_MISMATCH")
        return await _preview(request, serial, run_check, body)

    def run_check(body):
        options = body.model_dump(exclude_unset=True, include={"strength", "steps", "guidance_scale"})
        request, ref = load(body.source)
        if request["settings"][0]["value"] != body.seed:
            raise ProjectError("SOURCE_MISMATCH")
        identity = dict(source=body.source, configuration=body.configuration,
                        original_sha256=ref["original_sha256"], seed=body.seed,
                        options=options, executable=False)
        if int(body.strength * body.steps) < 1:
            return dict(identity, stage="insufficient_steps")
        try:
            plan = prepare(flow, pid, body.configuration, options, pe_python=python, model_dir=model)
        except (worker_guard.WorkerBusy, worker_guard.WorkerStopped, TokenizerBusy, TokenizerStopped):
            raise
        except InvalidBrief as exc:
            if set(exc.problems) != {"/prompt/positive"}:
                raise ProjectError("VERSION_STALE") from None
            if load(body.source) != (request, ref):
                raise ProjectError("VERSION_STALE") from None
            return dict(identity, stage="too_long")
        q = plan["request"]
        return dict(identity, stage=plan["stage"], draft_sha256=plan["draft_sha256"],
                    request_sha256=plan["request_sha256"], settings=q["settings"],
                    counts=[row["positive"] for row in q["prompt"]["token_checks"]])

    if not inputs:
        return

    @app.post("/api/studio/sdxl-inputs")
    async def inputs_check(body: InputRequest, request: Request):
        if body.source >= len(sources) or body.configuration != sources[body.source]:
            raise ProjectError("SOURCE_MISMATCH")
        return await _preview(request, serial, run_inputs_check, body)

    def run_inputs_check(body):
        from packages.A.R04c.sdxl_check import verify

        options = body.model_dump(exclude_unset=True, include={"strength", "steps", "guidance_scale"})
        request, ref = load(body.source)
        if request["settings"][0]["value"] != body.seed:
            raise ProjectError("SOURCE_MISMATCH")
        try:
            record = verify(flow, pid, body.configuration, options, body.draft_sha256,
                            pe_python=python, model_dir=model)
        except (worker_guard.WorkerBusy, worker_guard.WorkerStopped, TokenizerBusy, TokenizerStopped):
            raise
        except InvalidBrief as exc:
            if set(exc.problems) == {"/worker"}:
                return Response(status_code=503, headers={"X-Preprocess": "stopped"})
            raise ProjectError("VERSION_STALE") from None
        if (record["original_sha256"] != ref["original_sha256"]
                or record["normalized_sha256"] != ref["normalized_sha256"]
                or load(body.source) != (request, ref)):
            raise ProjectError("VERSION_STALE")
        return dict(source=body.source, configuration=body.configuration, record=record)

    if not canny:
        return

    @app.post("/api/studio/sdxl-canny")
    async def canny_check(body: CannyRequest, request: Request):
        if body.source >= len(sources) or body.configuration != sources[body.source]:
            raise ProjectError("SOURCE_MISMATCH")
        return await _preview(request, serial, run_canny_check, body)

    def run_canny_check(body):
        from packages.A.R04c.sdxl_canny import verify_canny

        options = body.model_dump(exclude_unset=True, include={"strength", "steps", "guidance_scale"})
        request, ref = load(body.source)
        if request["settings"][0]["value"] != body.seed:
            raise ProjectError("SOURCE_MISMATCH")
        try:
            record = verify_canny(
                flow, pid, body.configuration, options, draft_sha256=body.draft_sha256,
                input_receipt_sha256=body.input_receipt_sha256, edge_sha256=body.edge_sha256,
                low=body.low, high=body.high, pe_python=python, model_dir=model)
        except (worker_guard.WorkerBusy, worker_guard.WorkerStopped, TokenizerBusy, TokenizerStopped):
            raise
        except InvalidBrief as exc:
            if set(exc.problems) == {"/worker"}:
                return Response(status_code=503, headers={"X-Preprocess": "stopped"})
            raise ProjectError("VERSION_STALE") from None
        if load(body.source) != (request, ref):
            raise ProjectError("VERSION_STALE")
        return dict(source=body.source, configuration=body.configuration, record=record)
