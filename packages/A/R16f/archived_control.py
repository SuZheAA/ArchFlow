"""把已完成来源复核的条件图、掩膜和归档记录绑定到本机预处理回执。"""
from copy import deepcopy
from hashlib import sha256

from packages.A.R02b.compiler import InvalidBrief, clean, digest, validate
from packages.A.R16b.projects import ProjectError
from packages.A.R16c.archive import check_rights, inspect_image
from . import worker_guard
from . import control_inputs as ci


def _check_registration(view):
    proof = view["verification"]
    ref = proof["registration_ref"]
    if proof["status"] != "verified" or not isinstance(ref, str) or not clean(ref):
        raise ValueError("registration")


def _check(project_id, view, record, asset, params, png):
    validate(view, "source_view")
    _check_registration(view)
    validate(record, "control")
    validate(asset, "asset")
    check_rights(asset["rights"])
    origin = asset["origin"]
    norm = view["normalization"]
    kind = record["kind"]
    if not (project_id == view["project_id"] == record["project_id"] == asset["project_id"]
            and record["source_view_id"] == view["source_view_id"]
            and record["asset_id"] == asset["asset_id"] != record["input_asset_id"]
            and origin["type"] == "derived" and origin["parent_asset_id"] == record["input_asset_id"]
            and origin["tool"] == record["processor"] and digest(params) == origin["params_sha256"]
            and params["normalization"] == norm and params[kind] == record[kind]):
        raise ValueError("binding")
    if kind == "canny":
        if record["input_asset_id"] != norm["asset_id"]:
            raise ValueError("normalized image")
    elif (kind != "depth" or record["depth"]["origin"] != "host_channel"
          or record["depth"]["export_batch"] != view["host"]["export_batch"]):
        raise ValueError("depth source")
    if not (type(png) is bytes and asset["role"] == "control"
            and asset["byte_length"] == len(png) and asset["sha256"] == sha256(png).hexdigest()
            and asset["media_type"] == "image/png" and asset["exif_orientation"] is None
            and asset["pixel_size"] == norm["target_size"] == {"width": 1024, "height": 1024}
            and inspect_image(png, 1024**2) == ("image/png", asset["pixel_size"], None)):
        raise ValueError("file")
    x, y = norm["offset"]["x"], norm["offset"]["y"]
    return x, y, x + norm["scaled_size"]["width"], y + norm["scaled_size"]["height"]


def inspect_archived_control(*, project_id, view, record, asset, params, png, mask_png,
                             pe_python, model_dir, classifier_free_guidance):
    """调用前由后台核对 R05a/b 原件、来源授权和配准。仅处理单张已登记条件图。"""
    try:
        originals = [view, record, asset, params]
        v, r, a, p = deepcopy(originals)
        box = _check(project_id, v, r, a, p, png)
        if type(mask_png) is not bytes or inspect_image(mask_png, 1024**2) != ("image/png", a["pixel_size"], None):
            raise ValueError("mask file")
        stats = ci._mask_stats(png, mask_png, p["mask_pixels_sha256"], box)
        if r["kind"] == "canny" and stats["valid_pixels"] != (box[2] - box[0]) * (box[3] - box[1]):
            raise ValueError("edge coverage")

        expected = digest([v, r, a, p])

        def recheck_archive():
            check_rights(asset["rights"])
            if digest(originals) != expected:
                raise ValueError("changed")

        with worker_guard.recheck_before_start(recheck_archive):
            result = ci.inspect_control(kind=r["kind"], png=png, control_sha256=a["sha256"],
                                        pe_python=pe_python, model_dir=model_dir,
                                        classifier_free_guidance=classifier_free_guidance)
        recheck_archive()
        return dict(result, binding_sha256=digest([v, r, a]), **stats)
    except (worker_guard.WorkerStopped, worker_guard.WorkerBusy):
        raise
    except (ProjectError, ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError):
        pass
    raise InvalidBrief({"/control": "请核对视图、条件图、掩膜、资产授权与预处理环境"})
