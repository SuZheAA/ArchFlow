"""用同一张登记图重算预览边缘，配对核对 SDXL 图像与 ControlNet 条件输入。"""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import re

from PIL import Image

from packages.A.R02b.compiler import digest, guarded
from packages.A.R16b.projects import ProjectError, timestamp
from packages.A.R16e.jobs import uid
from packages.A.R16f.control_inputs import inspect_control
from packages.B.R05a import edge
from .sdxl_check import verify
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
    return png, count, digest(dict(params=out["params"], tool=edge.TOOL))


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
        png, count, extraction = _extract(flow, pid, ref, low, high, edge_sha256)
        base = verify(flow, pid, key, options, draft_sha256, **env)
        if (base["receipt_sha256"] != input_receipt_sha256 or base["normalized_sha256"] != ref["normalized_sha256"]
                or base["original_sha256"] != ref["original_sha256"]
                or db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp):
            raise ProjectError("VERSION_STALE")
        cfg = base["classifier_free_guidance"]
        result = inspect_control(kind="canny", png=png, control_sha256=edge_sha256,
                                 classifier_free_guidance=cfg, **env)
        if (result["stage"] != "cpu_control_check" or result["inference"] is not False
                or result["executable"] is not False or result["kind"] != "canny"
                or result["control_sha256"] != edge_sha256 or result["classifier_free_guidance"] is not cfg
                or not re.fullmatch("[0-9a-f]{64}", result["tensor_sha256"])):
            raise ProjectError("CONTROL_MISMATCH")
        record = dict(stage="sdxl_canny_verified", executable=False, inference=False,
                      draft_sha256=draft_sha256, input_receipt_sha256=input_receipt_sha256,
                      low=low, high=high, edge_sha256=edge_sha256, edge_pixels=count,
                      extraction_sha256=extraction, control_receipt_sha256=digest(result),
                      tensor_sha256=result["tensor_sha256"], classifier_free_guidance=cfg)
        if (prepare(flow, pid, key, options, **env)["draft_sha256"] != draft_sha256
                or flow.configs.load(pid, key) != item
                or db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp):
            raise ProjectError("VERSION_STALE")
        return dict(record, receipt_sha256=digest(record))
