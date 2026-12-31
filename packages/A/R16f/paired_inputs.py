"""将已核准的本机图像与一张条件图按同一份视图和简报快照复查。没有生成入口。"""
from copy import deepcopy
from hashlib import sha256
import re

import PIL
from sqlalchemy.exc import SQLAlchemyError

from packages.A.R02b import sdxl
from packages.A.R02b.compiler import InvalidBrief, TokenizerBusy, TokenizerStopped, digest, validate
from packages.A.R16b.projects import ProjectError
from packages.A.R16c.archive import check_rights
from packages.B.R04a import common
from . import worker_guard
from . import archived_control, control_inputs, sdxl_inputs, source_control as sc


# 固定 R04c 的无控制 SDXL 草案声明。摘要单独核准，不能从待验快照或请求推导。
DRAFT_CAPABILITY_SHA256 = "e1bc885436fe96ea899cb654161f3faa43a3ef9fe4b877d5d16691479b10e60a"


def _current(inputs, asset, record, snapshot, capability, settings):
    # 摘要不能区分整数与同值小数。每次重读都核对当前设置的类型与范围。
    sdxl_inputs._params(settings)
    fields = {"original_png": "original", "normalized_png": "normalized"}
    if record["kind"] == "depth":
        fields["raw"] = "source"
    check_rights(asset["rights"])
    for field, key in fields.items():
        a, b = inputs[key], inputs[field]
        check_rights(a["rights"])
        if type(b) is not bytes or a["byte_length"] != len(b) or sha256(b).hexdigest() != a["sha256"]:
            raise ValueError("asset")
    return digest([{k: v for k, v in inputs.items() if k not in fields}, asset, record,
                   snapshot, capability, settings])


def _normalized(pid, inputs):
    original, normalized, view = (inputs[k] for k in ("original", "normalized", "view"))
    validate(view, "source_view")
    archived_control._check_registration(view)
    validate(original, "asset")
    validate(normalized, "asset")
    n = view["normalization"]
    size = {"width": 1024, "height": 1024}
    origin = normalized["origin"]
    if not (pid == view["project_id"] == normalized["project_id"] == original["project_id"]
            and original["asset_id"] == view["asset_id"] == origin["parent_asset_id"]
            and original["role"] == "original" and normalized["role"] == "normalized"
            and original["media_type"] == normalized["media_type"] == "image/png"
            and normalized["asset_id"] == n["asset_id"] != original["asset_id"]
            and normalized["pixel_size"] == n["target_size"] == size
            and normalized["exif_orientation"] is None and origin["type"] == "derived"):
        raise ValueError("assets")
    src, stored, orientation = common.open_png(inputs["original_png"])
    crop = n["crop"]
    transform = common.fit(crop, size)
    params = dict(transform, exif_orientation=orientation, background=list(common.BACKGROUND), resample="lanczos")
    tool = dict(name="archflow-r04-normalize", version=f"0.1+pillow-{PIL.__version__}")
    if not (origin["tool"] == tool and stored == original["pixel_size"] and orientation == original["exif_orientation"]
            and crop["x"] + crop["width"] <= src.width and crop["y"] + crop["height"] <= src.height
            and n == dict(transform, asset_id=n["asset_id"]) and origin["params_sha256"] == digest(params)):
        raise ValueError("normalization")
    actual, shape, direction = common.open_png(inputs["normalized_png"])
    expected = common.open_png(common.render(src, transform))[0]
    if (shape != size or direction is not None or actual.mode != "RGB"
            or expected.tobytes() != actual.tobytes()):
        raise ValueError("pixels")


def inspect_paired_inputs(*, project_id, inputs, asset, record, png, snapshot, capability, settings,
                          pe_python, model_dir):
    """只核对两个独立预处理的配对。授权、项目库与版本的最终复查仍由受信调用方负责。"""
    return _inspect(project_id, inputs, asset, record, png, snapshot, capability, settings,
                    pe_python, model_dir, None)


def inspect_registered_canny(*, archive, project_id, asset, record, png, snapshot, capability, settings,
                             pe_python, model_dir):
    """后台传入已选的来源库。只读原图和归一图，条件材料仍由调用方独立核准。"""
    try:
        if record["kind"] != "canny" or record["project_id"] != project_id:
            raise ValueError("control")
        view_id = record["source_view_id"]
        ws = archive.ws
        with ws.store.engine.connect() as db:
            # 只保留观察连接，不在文件读取和 CPU 处理期间持有读事务。
            def version():
                return db.exec_driver_sql("PRAGMA data_version").scalar_one()

            before = version()

            def unchanged():
                if version() != before:
                    raise ValueError("changed")

            def read():
                if ws.open(project_id)["status"] != "active":
                    raise ValueError("archived")
                view = archive.view(project_id, view_id)
                archived_control._check_registration(view)
                original, raw = archive.read(project_id, view["asset_id"])
                normalized, data = archive.read(project_id, view["normalization"]["asset_id"])
                unchanged()
                return dict(view=view, original=original, original_png=raw,
                            normalized=normalized, normalized_png=data)

            inputs = read()
            out = _inspect(project_id, inputs, asset, record, png, snapshot, capability, settings,
                           pe_python, model_dir, unchanged)
            if (read() != inputs
                    or _current(inputs, asset, record, snapshot, capability, settings) != out["inputs_sha256"]):
                raise ValueError("changed")
            unchanged()
            worker_guard.ensure_available()
            return out
    except (worker_guard.WorkerStopped, worker_guard.WorkerBusy, TokenizerBusy, TokenizerStopped):
        raise
    except (ProjectError, SQLAlchemyError, OSError, ValueError, KeyError, TypeError, AttributeError,
            IndexError, ArithmeticError, RecursionError):
        pass
    raise InvalidBrief({"/pair": "请复核当前项目、来源登记、授权及成对输入"})


def _check_receipt(data, stage, cfg):
    if (data["stage"] != stage or data["inference"] is not False or data["executable"] is not False
            or data["classifier_free_guidance"] is not cfg or data["versions"] != sdxl_inputs._VERSIONS
            or not re.fullmatch("[0-9a-f]{64}", data["tensor_sha256"])):
        raise ValueError("receipt")


def _check_control(data, cfg, model):
    _check_receipt(data, "cpu_control_check", cfg)
    shape = data["shape"]
    if (data["model"] != model or data["guess_mode"] is not False or data["dtype"] != "float16"
            or shape != [2 if cfg else 1, 3, 1024, 1024] or any(type(n) is not int for n in shape)):
        raise ValueError("control receipt")


def _check_schedule(data, params):
    steps = params["steps"]
    effective = int(steps * params["strength"])
    expected = [float(i * (1000 // steps) + 1) for i in reversed(range(effective))]
    times = data["timesteps"]
    if (data["scheduler"] != "EulerDiscreteScheduler" or data["configs"] != sdxl_inputs._FILES
            or data["requested_steps"] != steps or data["effective_steps"] != effective
            or times != expected or any(type(t) is not float for t in times)):
        raise ValueError("image schedule")


def _inspect(project_id, inputs, asset, record, png, snapshot, capability, settings,
             pe_python, model_dir, check_project):
    try:
        live = (inputs, asset, record, snapshot, capability, settings)
        src, saved, rec, snap, cap, options = deepcopy(live)
        if digest(cap) != DRAFT_CAPABILITY_SHA256:
            raise ValueError("capability")
        key = _current(src, saved, rec, snap, cap, options)

        def recheck():
            if check_project is not None:
                check_project()
            if key != _current(*live):
                raise ValueError("changed")
            worker_guard.ensure_available()

        validate(rec, "control")
        validate(saved, "asset")
        names = ["original", "normalized"]
        if rec["kind"] == "depth":
            names.append("source")
        ids = [src[k]["asset_id"] for k in names] + [saved["asset_id"]]
        if (len(set(ids)) != len(ids) or rec["asset_id"] != saved["asset_id"]
                or rec["input_asset_id"] != src[names[-1]]["asset_id"]
                or saved["project_id"] != project_id or rec["project_id"] != project_id
                or saved["role"] != "control" or rec["source_view_id"] != src["view"]["source_view_id"]
                or type(png) is not bytes or sha256(png).hexdigest() != saved["sha256"]):
            raise ValueError("control")
        params = sdxl_inputs._params(options)
        cfg = params["guidance_scale"] > 1
        _normalized(project_id, src)
        recheck()
        env = dict(pe_python=pe_python, model_dir=model_dir)
        prompt = sdxl.checked_prompt(snap, cap, source=src["view"], asset_sha256=src["original"]["sha256"],
                                     before_measure=recheck, **env)
        if (prompt["negative"] is not None or prompt["language"] != "zh"
                or len(prompt["token_checks"]) != 2 or cap["data_egress"] != "none"
                or cap["provider"] != "local" or "image_to_image" not in cap["tasks"]):
            raise ValueError("prompt")
        recheck()
        normalized = src["normalized"]["sha256"]
        skip = {"original_png"}
        if rec["kind"] == "depth":
            skip.update(("normalized", "normalized_png"))
        # 不同参数或授权记录可能产生相同的条件图。先核对本次来源与归档，再处理图像。
        source = {k: v for k, v in src.items() if k not in skip}
        source_key = sc._binding(project_id, source, rec, saved)
        archive_key = digest([src["view"], rec, saved])
        with worker_guard.recheck_before_start(recheck):
            condition = sc.inspect_source_control(project_id=project_id, inputs=source, record=rec, asset=saved,
                                                  png=png, classifier_free_guidance=cfg, **env)
        recheck()
        model, _ = control_inputs._declaration(rec["kind"])
        _check_control(condition, cfg, model)
        if (condition["source_binding_sha256"] != source_key or condition["binding_sha256"] != archive_key
                or condition["control_sha256"] != saved["sha256"] or condition["kind"] != rec["kind"]):
            raise ValueError("control binding")
        condition_digest = digest(condition)

        def before_image():
            recheck()
            _check_control(condition, cfg, model)
            if digest(condition) != condition_digest:
                raise ValueError("condition changed")

        with worker_guard.recheck_before_start(before_image):
            image = sdxl_inputs.inspect_inputs(png=src["normalized_png"], normalized_sha256=normalized,
                                               positive=prompt["positive"], settings=options, **env)
        before_image()
        _check_receipt(image, "cpu_input_check", cfg)
        _check_schedule(image, params)
        if (any(type(image[k]) is not int for k in ("seed", "requested_steps", "effective_steps"))
                or image["normalized_sha256"] != normalized
                or image["seed"] != params["seed"]):
            raise ValueError("pair")
        out = dict(stage="cpu_pair_check", inference=False, executable=False, kind=rec["kind"],
                   inputs_sha256=key, snapshot_sha256=snap["snapshot_sha256"], checked_prompt_sha256=digest(prompt),
                   image_receipt_sha256=digest(image), control_receipt_sha256=condition_digest,
                   image_tensor_sha256=image["tensor_sha256"], control_tensor_sha256=condition["tensor_sha256"])
        return dict(out, receipt_sha256=digest(out))
    except (worker_guard.WorkerStopped, worker_guard.WorkerBusy, TokenizerBusy, TokenizerStopped):
        raise
    except (ProjectError, common.Refused, OSError, ValueError, KeyError, TypeError, AttributeError,
            IndexError, ArithmeticError, RecursionError):
        pass
    raise InvalidBrief({"/pair": "请复核项目、图像、当前授权、视图版本、提示及两组预处理结果"})
