"""在受信后台拿到当前归档后，重算来源并核对条件图。只返回本机 CPU 检查回执。"""
from copy import deepcopy
from hashlib import sha256

from packages.A.R02b.compiler import InvalidBrief, digest, validate
from packages.A.R16b.projects import ProjectError
from packages.A.R16c.archive import check_rights
from packages.B.R04a import common, control
from packages.B.R05a import edge
from packages.B.R05b import depth
from . import worker_guard
from . import archived_control as ac


def _binding(project_id, inputs, record, asset):
    ac._check_registration(inputs["view"])
    kind = record["kind"]
    if kind == "canny":
        parent, field, extra = "normalized", "normalized_png", set()
    elif kind == "depth" and record["depth"]["origin"] == "host_channel":
        parent, field, extra = "source", "raw", {"description", "registration", "probes"}
    else:
        raise ValueError("kind")
    if set(inputs) != {"view", "original", parent, field} | extra or type(inputs[field]) is not bytes:
        raise ValueError("inputs")
    original, source, view = inputs["original"], inputs[parent], inputs["view"]
    for a in (original, source, asset):
        check_rights(a["rights"])
    if not (project_id == view["project_id"] == original["project_id"] == source["project_id"]
            == record["project_id"] == asset["project_id"]
            and original["role"] == "original" and original["asset_id"] == view["asset_id"]
            and record["input_asset_id"] == source["asset_id"]
            and record["asset_id"] == asset["asset_id"]
            and len({original["asset_id"], source["asset_id"], asset["asset_id"]}) == 3
            and record["source_view_id"] == view["source_view_id"]
            and len(inputs[field]) == source["byte_length"]
            and sha256(inputs[field]).hexdigest() == source["sha256"]):
        raise ValueError("source")
    # 原始二进制按已复核的资产摘要绑定。视图、登记、探针和当前授权也纳入摘要。
    return digest([{k: v for k, v in inputs.items() if k != field}, record, asset])


def _recompute(inputs, record, asset, png):
    parent, field = ("normalized", "normalized_png") if record["kind"] == "canny" else ("source", "raw")
    source = inputs[parent]
    if (source["media_type"] != "image/png"
            or ac.inspect_image(inputs[field], common.MAX_PIXELS)
            != ("image/png", source["pixel_size"], source["exif_orientation"])):
        raise ValueError("source file")
    ids = {k: record[k] for k in control.ID_KEYS}
    if record["kind"] == "canny":
        result = edge.extract(**inputs, canny=record["canny"], ids=ids)
    else:
        d = record["depth"]
        span = [d["near"], d["far"]] if d["scale"] == "metric" else None
        result = depth.prepare(**inputs, ids=ids, span=span)
    if (result["errors"] or result["pending"] or digest(result["control"]) != digest(record)
            or control.compare(result, record, asset, png)):
        raise ValueError("recompute")
    return result


def inspect_source_control(*, project_id, inputs, record, asset, png, pe_python, model_dir,
                           classifier_free_guidance):
    """inputs 是 R05a/b 的已登记输入。调用方负责原始导图、项目库与 IF 的复核。"""
    try:
        src, rec, saved = deepcopy((inputs, record, asset))
        validate(rec, "control")
        validate(saved, "asset")
        if type(png) is not bytes or sha256(png).hexdigest() != saved["sha256"]:
            raise ValueError("png")
        binding = _binding(project_id, src, rec, saved)
        fresh = _recompute(src, rec, saved, png)

        def recheck_source():
            if _binding(project_id, inputs, record, asset) != binding:
                raise ValueError("source changed")

        recheck_source()
        archive_key = digest([src["view"], rec, saved])
        with worker_guard.recheck_before_start(recheck_source):
            result = ac.inspect_archived_control(
                project_id=project_id, view=src["view"], record=rec, asset=saved, png=png,
                mask_png=fresh["mask_png"], params=fresh["params"], pe_python=pe_python,
                model_dir=model_dir, classifier_free_guidance=classifier_free_guidance)
        recheck_source()
        if result["binding_sha256"] != archive_key:
            raise ValueError("source changed")
        return dict(result, source_binding_sha256=binding)
    except (worker_guard.WorkerStopped, worker_guard.WorkerBusy):
        raise
    except (ProjectError, common.Refused, ValueError, KeyError, TypeError, AttributeError,
            IndexError, ArithmeticError, RecursionError):
        pass
    raise InvalidBrief({"/control": "请复查当前来源、授权、条件图和本机预处理记录"})
