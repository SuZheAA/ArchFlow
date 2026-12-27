"""只按当前登记配置复算，浏览器不能提交提示、译文、路径或能力声明。"""
from pydantic import Field

from packages.A.R02b.compiler import InvalidBrief
from packages.A.R04c.sdxl_draft import prepare
from packages.A.R16b.projects import ProjectError
from .studio_lengths import LengthRequest


class DraftRequest(LengthRequest):
    seed: int = Field(ge=0, lt=2**32)
    strength: float = Field(gt=0, le=1, allow_inf_nan=False)
    steps: int = Field(default=20, ge=1, le=100)
    guidance_scale: float = Field(default=5, ge=0, le=20, allow_inf_nan=False)


def install(app, flow, pid, sources, load, serial, paths):
    python, model = paths

    @app.post("/api/studio/sdxl-draft")
    def check(body: DraftRequest):
        if body.source >= len(sources) or body.configuration != sources[body.source]:
            raise ProjectError("SOURCE_MISMATCH")
        options = body.model_dump(exclude_unset=True, include={"strength", "steps", "guidance_scale"})
        with serial:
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
