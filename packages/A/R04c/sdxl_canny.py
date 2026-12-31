"""用同一张登记图重算预览边缘，配对核对 SDXL 图像与 ControlNet 条件输入。"""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import re

from PIL import Image

from packages.A.GPU import weights
from packages.A.R02b.compiler import digest, guarded
from packages.A.R16f import worker_guard
from packages.A.R16b.projects import ProjectError, timestamp
from packages.A.R16e.jobs import uid
from packages.A.R16f import control_inputs, sdxl_inputs
from packages.A.R16f.control_inputs import inspect_control
from packages.B.R05a import edge
from .sdxl_check import _current_source, _same_receipt, _tensor_digest, verify
from .sdxl_draft import prepare


def _extract(flow, pid, ref, low, high, expected):
    view = ref["view"]
    original, _ = flow.archive.read(pid, view["asset_id"])
    normalized, raw = flow.archive.read(pid, view["normalization"]["asset_id"])
    if original["sha256"] != ref["original_sha256"] or normalized["sha256"] != ref["normalized_sha256"]:
        raise ProjectError("DIGEST_MISMATCH")
    params = dict(edge.PX_CANNY, low_threshold=low, high_threshold=high)
    ids = dict(control_id=uid("ctl"), asset_id=uid("ast"), created_at=timestamp())
    inputs = view, original, normalized, raw
    out = edge.extract(*inputs, params, ids)
    ctl, asset, png = out["control"], out["control_asset"], out["control_png"]
    if (out["errors"] or out["pending"] or not ctl or not asset or not png
            or ctl["canny"] != params or asset["sha256"] != expected or sha256(png).hexdigest() != expected
            or edge.recheck(ctl, asset, png, *inputs)):
        raise ProjectError("CONTROL_MISMATCH")
    with Image.open(BytesIO(png)) as im:
        count = im.histogram()[255]
    if not count:
        raise ProjectError("CONTROL_MISMATCH")
    extraction = digest(dict(params=out["params"], tool=edge.TOOL))
    return png, count, extraction, out["params"]["mask_pixels_sha256"]


def _canny_model():
    """只读仓库锁定的声明，不加载权重或从网络取文件。"""
    repo = "diffusers/controlnet-canny-sdxl-1.0"
    # 小配置的 SHA-256 固定在 R16f，权重的 SHA-256 固定在模型清单。
    try:
        revision, config = control_inputs._PINS["canny"]
        weight, = (r["sha256"] for r in weights.files()
                   if r["repo"] == repo and r["revision"] == revision
                   and r["path"] == "diffusion_pytorch_model.fp16.safetensors")
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        # 文件错误及清单内容不进入上层异常链。
        pass
    else:
        if all(type(h) is str and re.fullmatch("[a-f0-9]{64}", h) for h in (weight, config)):
            return dict(repo=repo, revision=revision, config_sha256=config, declared_weight_sha256=weight)
    raise ProjectError("CONTROL_MISMATCH")


def _control_expectation(base, png, count, extraction, low, high, edge_sha256):
    cfg = base["classifier_free_guidance"]
    batches = 2 if cfg else 1
    expected = dict(stage="cpu_control_check", executable=False, inference=False,
                    versions=dict(sdxl_inputs._VERSIONS), kind="canny", model=_canny_model(),
                    control_sha256=edge_sha256, classifier_free_guidance=cfg, guess_mode=False,
                    shape=[batches, 3, 1024, 1024], dtype="float16",
                    tensor_sha256=_tensor_digest(png, batches=batches))
    record = dict(stage="sdxl_canny_verified", executable=False, inference=False,
                  draft_sha256=base["draft_sha256"], input_receipt_sha256=base["receipt_sha256"],
                  low=low, high=high, edge_sha256=edge_sha256, edge_pixels=count,
                  extraction_sha256=extraction, control_receipt_sha256=digest(expected),
                  tensor_sha256=expected["tensor_sha256"], classifier_free_guidance=cfg)
    return expected, dict(record, receipt_sha256=digest(record))


@guarded
def verify_canny(flow, pid, key, options, *, draft_sha256, input_receipt_sha256, low, high,
                 edge_sha256, pe_python, model_dir):
    """对照已看过的边缘和输入回执，不把条件写入原无控制草案。"""
    if (type(low) is not int or type(high) is not int or not 0 <= low < high <= edge.MAX_THRESHOLD
            or any(type(v) is not str or not re.fullmatch("[a-f0-9]{64}", v)
                   for v in (draft_sha256, input_receipt_sha256, edge_sha256))):
        raise ProjectError("PARAMETER_INVALID")
    options = deepcopy(options)
    env = dict(pe_python=pe_python, model_dir=model_dir)
    with flow.archive.ws.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        item = flow.configs.load(pid, key)
        ref = item["reference"]
        png, count, extraction, _ = _extract(flow, pid, ref, low, high, edge_sha256)
        base = verify(flow, pid, key, options, draft_sha256, **env)
        if (base["receipt_sha256"] != input_receipt_sha256 or base["normalized_sha256"] != ref["normalized_sha256"]
                or base["original_sha256"] != ref["original_sha256"]
                or db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp):
            raise ProjectError("VERSION_STALE")
        expected, record = _control_expectation(base, png, count, extraction, low, high, edge_sha256)

        def recheck():
            _current_source(flow, pid, key, db, stamp, ref)

        with worker_guard.recheck_before_start(recheck):
            result = inspect_control(kind="canny", png=png, control_sha256=edge_sha256,
                                     classifier_free_guidance=base["classifier_free_guidance"], **env)
        if not _same_receipt(result, expected):
            raise ProjectError("CONTROL_MISMATCH")
        if (prepare(flow, pid, key, options, **env)["draft_sha256"] != draft_sha256
                or flow.configs.load(pid, key) != item
                or db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp):
            raise ProjectError("VERSION_STALE")
        worker_guard.ensure_available()
        return record
