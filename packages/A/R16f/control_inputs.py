"""固定 SDXL ControlNet 的本机条件图预处理，仅用于后台核对。"""
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import subprocess

import numpy as np

from packages.A.GPU import weights
from packages.A.R02b.compiler import InvalidBrief
from . import worker_guard
from . import sdxl_inputs as base


_PINS = {
    "canny": ("eb115a19a10d14909256db740ed109532ab1483c",
              "81f9bfed178f666c332892cd568a78ed8918fe08aaee994d05428a75ab44f2ca"),
    "depth": ("17bb97973f29801224cd66f192c5ffacf82648b4",
              "5cbf68b91bd3065716b88b9ef85785023fef6f59ffae2d5762b05553cef9450d"),
}


def _declaration(kind):
    revision, expected = _PINS[kind]
    repo = "diffusers/controlnet-" + kind + "-sdxl-1.0"
    rows = [r for r in weights.files() if r["repo"] == repo and r["revision"] == revision]
    config, = (r for r in rows if r["path"] == "config.json")
    weight, = (r for r in rows if r["path"] == "diffusion_pytorch_model.fp16.safetensors")
    return dict(repo=repo, revision=revision, config_sha256=expected,
                declared_weight_sha256=weight["sha256"]), config


def _config(model_dir, kind):
    identity, config = _declaration(kind)
    repo, expected = identity["repo"], identity["config_sha256"]
    root = Path(model_dir)
    if (not root.is_absolute() or root.anchor.startswith(("//", "\\\\"))
            or root.resolve(strict=True) != root or root.name != "stable-diffusion-xl-base-1.0"):
        raise ValueError("directory")
    path = root.parent / repo.split("/")[1] / config["path"]
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size != config["bytes"]:
        raise ValueError("control file")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("digest")
    return identity, json.loads(raw)


def _gray(png):
    # Pillow 会扩展低位灰度，须先看 PNG 的 IHDR。
    if (type(png) is not bytes or png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            or png[24:26] != b"\x08\x00"):
        raise ValueError("control format")
    return np.asarray(base._image(png, mode="L"))


def _mask_stats(png, mask_png, mask_pixels_sha256, content_box):
    try:
        if (type(content_box) not in (list, tuple) or len(content_box) != 4
                or any(type(v) is not int for v in content_box)):
            raise ValueError("box")
        x0, y0, x1, y1 = content_box
        if not (0 <= x0 < x1 <= 1024 and 0 <= y0 < y1 <= 1024):
            raise ValueError("box")
        mask = _gray(mask_png)
        if (type(mask_pixels_sha256) is not str or sha256(mask.tobytes()).hexdigest() != mask_pixels_sha256
                or not np.all((mask == 0) | (mask == 255))):
            raise ValueError("mask")
        valid = int(np.count_nonzero(mask))
        if not valid or valid != np.count_nonzero(mask[y0:y1, x0:x1]):
            raise ValueError("padding")
        plane = _gray(png)
        if not plane.any() or np.any((mask == 0) & (plane != 0)):
            raise ValueError("depth")
        black = valid - int(np.count_nonzero(plane))
    except (ValueError, TypeError):
        raise InvalidBrief({"/depth": "深度图、有效掩膜或内容框不一致"}) from None
    return dict(mask_pixels_sha256=mask_pixels_sha256, content_box=[x0, y0, x1, y1],
                valid_pixels=valid, valid_black_pixels=black)


def inspect_masked_depth(*, pe_python, model_dir, png, control_sha256, classifier_free_guidance,
                         mask_png, mask_pixels_sha256, content_box):
    """对照已复核的 R05b 掩膜像素摘要和内容框。掩膜仅作核验，不传给模型。"""
    stats = _mask_stats(png, mask_png, mask_pixels_sha256, content_box)
    result = inspect_control(pe_python=pe_python, model_dir=model_dir, kind="depth", png=png,
                             control_sha256=control_sha256, classifier_free_guidance=classifier_free_guidance)
    return dict(result, **stats)


def inspect_control(*, pe_python, model_dir, kind, png, control_sha256, classifier_free_guidance):
    """上层须另行核准来源、配准、授权、参数与掩膜。声明的权重摘要只来自固定清单。"""
    try:
        cfg = classifier_free_guidance
        if (type(cfg) is not bool or type(kind) is not str or kind not in _PINS or type(png) is not bytes
                or type(control_sha256) is not str or sha256(png).hexdigest() != control_sha256):
            raise ValueError("input")
        plane = _gray(png)
        if kind == "canny" and not np.all((plane == 0) | (plane == 255)):
            raise ValueError("edge values")
        identity, config = _config(model_dir, kind)
        packet = json.dumps(dict(control_png=b64encode(png).decode("ascii"), cfg=cfg,
                                 model=identity, config=config), sort_keys=True).encode("ascii")
        received = worker_guard.invoke(base._invoke, Path(pe_python), packet)
        # 逐平面计算摘要。条件值是 0 到 1，非原图的 -1 到 1。
        one = (plane.astype(np.float32) / 255).astype("<f2").tobytes()
        shape = [2 if cfg else 1, 3, 1024, 1024]
        tensor = sha256()
        for _ in range(shape[0] * shape[1]):
            tensor.update(one)
        expected = dict(binding=sha256(packet).hexdigest(), shape=shape, tensor=tensor.hexdigest())
        if (json.dumps(received, sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True)
                or _config(model_dir, kind) != (identity, config)):
            raise ValueError("receipt")
        return dict(stage="cpu_control_check", executable=False, inference=False,
                    versions=dict(base._VERSIONS), kind=kind, model=identity, control_sha256=control_sha256,
                    classifier_free_guidance=cfg, guess_mode=False, shape=shape, dtype="float16",
                    tensor_sha256=tensor.hexdigest())
    except (worker_guard.WorkerStopped, worker_guard.WorkerBusy):
        raise
    except (ValueError, OSError, RuntimeError, TypeError, OverflowError, subprocess.SubprocessError):
        pass
    raise InvalidBrief({"/control": "本机条件图、配置、环境或预处理回执不一致"})
