"""受信后台只读复核一组已审批的 Canny 登记和原校样回执。没有生成或写库入口。"""
from copy import deepcopy
from hashlib import sha256
import re

from packages.A.R02b.compiler import compile_brief, digest, guarded, validate
from packages.A.R16b.projects import ProjectError
from packages.A.R16c.archive import check_rights
from packages.A.R16f import paired_inputs, worker_guard
from packages.B.R04a.control import content_box
from packages.B.R05a.edge import PX_CANNY

from .sdxl_canny import _control_expectation, _extract
from .sdxl_check import _image_expectation, _same_receipt
from .sdxl_draft import prepare
from .workflow import CID


def _bound_snapshot(flow, pid, draft, view):
    # 模板可复用。来源只绑定到临时副本，不覆盖原模板或草案的摘要。
    req = draft["request"]
    ref = req["brief"]
    stored = flow.templates.load(pid, ref["design_brief_id"], ref["version"], CID)
    if (stored["snapshot_sha256"] != draft["template_sha256"]
            or stored["brief"]["source_view_id"] is not None
            or req["source_view_id"] != view["source_view_id"]
            or req["input_asset_id"] != view["normalization"]["asset_id"]
            or req["prompt"]["language"] != "zh" or req["prompt"]["negative"] is not None
            or req["parent_result_id"] is not None or req["controls"]):
        raise ProjectError("SOURCE_MISMATCH")
    bound = dict(stored["brief"], source_view_id=req["source_view_id"])
    return compile_brief(bound, draft["capability"], source=view, asset_sha256=draft["original_sha256"])


def _expected_pair(flow, pid, ref, draft, snapshot, record, asset, png, canny_receipt_sha256):
    view = ref["view"]
    original, _ = flow.archive.read(pid, view["asset_id"])
    normalized, data = flow.archive.read(pid, view["normalization"]["asset_id"])
    params = record["canny"]
    low, high = params["low_threshold"], params["high_threshold"]
    if (type(low) is not int or type(high) is not int
            or not _same_receipt(params, dict(PX_CANNY, low_threshold=low, high_threshold=high))):
        raise ProjectError("CONTROL_MISMATCH")
    fresh, count, extraction, mask = _extract(flow, pid, ref, low, high, asset["sha256"])
    if fresh != png:
        raise ProjectError("CONTROL_MISMATCH")
    image, base = _image_expectation(draft, data)
    control, receipt = _control_expectation(base, png, count, extraction, low, high, asset["sha256"])
    if receipt["receipt_sha256"] != canny_receipt_sha256:
        raise ProjectError("VERSION_STALE")

    # 同图、同张量不等于同一登记。分别核对来源、条件材料和实际有效区。
    source = dict(view=view, original=original, normalized=normalized)
    x0, y0, x1, y1 = content_box(view["normalization"])
    valid = (x1 - x0) * (y1 - y0)
    condition = dict(control, mask_pixels_sha256=mask, content_box=[x0, y0, x1, y1],
                     valid_pixels=valid, valid_black_pixels=valid - count,
                     binding_sha256=digest([view, record, asset]),
                     source_binding_sha256=digest([source, record, asset]))
    req = draft["request"]
    inputs = digest([source, asset, record, snapshot, draft["capability"], req["settings"]])
    expected = dict(stage="cpu_pair_check", inference=False, executable=False, kind="canny",
                    inputs_sha256=inputs, snapshot_sha256=snapshot["snapshot_sha256"],
                    checked_prompt_sha256=digest(req["prompt"]), image_receipt_sha256=digest(image),
                    control_receipt_sha256=digest(condition), image_tensor_sha256=image["tensor_sha256"],
                    control_tensor_sha256=control["tensor_sha256"])
    return dict(expected, receipt_sha256=digest(expected))


@guarded
def verify_registered(flow, pid, key, options, *, draft_sha256, canny_receipt_sha256,
                      registration_sha256, record, asset, png, pe_python, model_dir):
    """三项摘要从已核准记录独立取得。环境路径只能由受信后台提供。"""
    if any(type(h) is not str or not re.fullmatch("[0-9a-f]{64}", h)
           for h in (draft_sha256, canny_receipt_sha256, registration_sha256)):
        raise ProjectError("PARAMETER_INVALID")
    worker_guard.ensure_available()
    live = record, asset
    record, asset, options = deepcopy((record, asset, options))
    validate(record, "control")
    validate(asset, "asset")
    check_rights(asset["rights"])
    if (digest([record, asset]) != registration_sha256 or record["kind"] != "canny"
            or record["project_id"] != pid or asset["project_id"] != pid
            or record["asset_id"] != asset["asset_id"] or asset["role"] != "control"
            or type(png) is not bytes or asset["sha256"] != sha256(png).hexdigest()):
        raise ProjectError("CONTROL_MISMATCH")
    env = dict(pe_python=pe_python, model_dir=model_dir)
    with flow.archive.ws.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        item = flow.configs.load(pid, key)
        ref = item["reference"]
        view = ref["view"]
        if (record["source_view_id"] != view["source_view_id"]
                or record["input_asset_id"] != view["normalization"]["asset_id"]):
            raise ProjectError("SOURCE_MISMATCH")

        def current():
            # 上层也检查外部登记的原对象，防止等待执行槽时撤权或替换登记。
            worker_guard.ensure_available()
            if (not _same_receipt(flow.configs.load(pid, key), item)
                    or not _same_receipt(live[0], record) or not _same_receipt(live[1], asset)
                    or db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp):
                raise ProjectError("VERSION_STALE")
            check_rights(asset["rights"])

        draft = prepare(flow, pid, key, options, **env)
        if draft["draft_sha256"] != draft_sha256:
            raise ProjectError("VERSION_STALE")
        snapshot = _bound_snapshot(flow, pid, draft, view)
        expected = _expected_pair(flow, pid, ref, draft, snapshot, record, asset, png, canny_receipt_sha256)
        current()
        with worker_guard.recheck_before_start(current):
            actual = paired_inputs.inspect_registered_canny(
                archive=flow.archive, project_id=pid, record=record, asset=asset, png=png,
                snapshot=snapshot, capability=draft["capability"], settings=draft["request"]["settings"], **env)
        if not _same_receipt(actual, expected):
            raise ProjectError("CONTROL_MISMATCH")
        current()
        result = dict(stage="sdxl_registered_canny_verified", inference=False, executable=False,
                      draft_sha256=draft_sha256, canny_receipt_sha256=canny_receipt_sha256,
                      registration_sha256=registration_sha256, bound_snapshot_sha256=expected["snapshot_sha256"],
                      pair_receipt_sha256=expected["receipt_sha256"])
        worker_guard.ensure_available()
        return dict(result, receipt_sha256=digest(result))
