"""从经复核的 R04c 校样配置另拟本机 SDXL 请求。无执行或持久化入口。"""
from copy import deepcopy
import json
from math import isfinite
from pathlib import Path

from packages.A.R02b import sdxl
from packages.A.R02b.compiler import InvalidBrief, compile_brief, digest, guarded, validate
from packages.A.R16b.projects import ProjectError
from packages.A.R16f import worker_guard
from .workflow import CID, capability

# 对四个权重标识按文件名排序后取规范摘要。这里不读取权重本身。
WEIGHTS = "f08791719045d29c3b7713debdb4a6eb330e746aa2143dd098eeffaeac24a51d"
MANIFEST = Path(__file__).resolve().parents[1] / "GPU" / "models.json"


def target():
    """只声明本模块准备的无控制首轮图生图参数，不代表本机已具备运行资格。"""
    model = dict(model_id=sdxl.MODEL, revision=sdxl.REVISION)
    try:
        entries = json.loads(MANIFEST.read_text("utf8"))
        weights = [dict(**model, file=r["path"], sha256=r["sha256"]) for r in entries
                   if r["repo"] == sdxl.MODEL and r["revision"] == sdxl.REVISION
                   and r["path"].endswith(".safetensors")]
        weights.sort(key=lambda x: x["file"])
        if digest(weights) != WEIGHTS:
            raise ValueError
    except (OSError, TypeError, ValueError, KeyError, AttributeError, RecursionError):
        weights = None
    if weights is None:
        # 不让文件路径或解析失败的原文随异常链返回。
        raise InvalidBrief({"/base_weights": "VERSION_STALE"})

    def field(name, kind, maximum, default=None, minimum=0):
        return dict(name=name, type=kind, minimum=minimum, maximum=maximum, default=default,
                    allowed=None, support="supported")

    cap = dict(contract="capability", contract_version="1.0", capability_id="cap_sdxldraft01",
               adapter=dict(name="sdxl-draft", version="1.0"), provider="local", mode="live",
               model=model, base_weights=weights, tasks=["image_to_image"], prompt_style="description",
               tokenizers=[dict(tokenizer=sdxl.MODEL + "/" + name, revision=sdxl.REVISION, limit=77)
                           for name in ("tokenizer", "tokenizer_2")],
               control_kinds=[], fields=[field("seed", "integer", 2**32 - 1),
                                         field("steps", "integer", 100, 20, 1),
                                         field("strength", "number", 1),
                                         field("guidance_scale", "number", 20, 5)],
               billing="free", data_egress="none",
               evidence=dict(level="documented", ref="R04c 本机 SDXL 请求草案，未执行",
                             checked_at="2026-12-27T03:33:00Z"))
    validate(cap, "capability")
    return cap


def _settings(cap, seed, options):
    if type(options) is not dict or any(type(k) is not str for k in options):
        raise InvalidBrief({"/settings": "PARAMETER_INVALID"})
    if set(options) - {"strength", "steps", "guidance_scale"}:
        raise InvalidBrief({"/settings": "FIELD_UNSUPPORTED"})
    values = dict(options, seed=seed)
    settings = []
    for f in cap["fields"]:
        name = f["name"]
        value = values.get(name, f["default"])
        path = "/settings/" + name
        if type(value) not in ((int,) if f["type"] == "integer" else (int, float)):
            raise InvalidBrief({path: "PARAMETER_INVALID"})
        if not f["minimum"] <= value <= f["maximum"] or not isfinite(value):
            raise InvalidBrief({path: "FIELD_OUT_OF_RANGE"})
        values[name] = value
        settings.append(dict(name=name, value=value,
                             source="explicit" if name == "seed" or name in options else "default"))
    # 与本机 SDXL Img2Img 的起始步换算一致，零步时无法执行去噪。
    if int(values["steps"] * values["strength"]) < 1:
        raise InvalidBrief({"/settings/strength": "按当前步数不足一步，请调整重绘强度或步数"})
    return settings


@guarded
def prepare(flow, pid, key, options, *, pe_python, model_dir, translation=None):
    """仅在受信后台使用。译稿必须由调用方从独立确认记录取回。"""
    options, translation = deepcopy(options), deepcopy(translation)
    with flow.archive.ws.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        item = flow.configs.load(pid, key)
        original = item["request"]
        brief = original["brief"]
        stored = flow.templates.load(pid, brief["design_brief_id"], brief["version"], CID)
        if (item["mode"] != "simulated" or item["capability"] != capability()
                or item["template_sha256"] != stored["snapshot_sha256"]
                or original["prompt"] != stored["prompt"]):
            raise ProjectError("VERSION_STALE")

        cap = target()
        settings = _settings(cap, original["settings"][0]["value"], options)
        snapshot = compile_brief(stored["brief"], cap, translation=translation)

        def recheck():
            if (flow.configs.load(pid, key) != item
                    or db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp):
                raise ProjectError("VERSION_STALE")
            worker_guard.ensure_available()

        prompt = sdxl.checked_prompt(snapshot, cap, pe_python=pe_python, model_dir=model_dir,
                                     translation=translation, before_measure=recheck)
        ref = item["reference"]
        view = ref["view"]
        request = dict(task="image_to_image", capability_id=cap["capability_id"],
                       source_view_id=view["source_view_id"], input_asset_id=view["normalization"]["asset_id"],
                       parent_result_id=None, brief=brief, prompt=prompt, settings=settings, controls=[])
        recheck()
        plan = dict(stage="sdxl_draft", executable=False, project_id=pid, configuration=key,
                    template_sha256=stored["snapshot_sha256"], snapshot_sha256=snapshot["snapshot_sha256"],
                    original_sha256=ref["original_sha256"], normalized_sha256=ref["normalized_sha256"],
                    capability=cap, request=request, request_sha256=digest(request))
        return dict(plan, draft_sha256=digest(plan))
