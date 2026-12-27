"""固定 SDXL ControlNet 的本机条件图预处理，仅用于后台核对。"""
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import subprocess

import numpy as np

from packages.A.GPU import weights
from packages.A.R02b.compiler import InvalidBrief
from . import sdxl_inputs as base


_PINS = {
    "canny": ("eb115a19a10d14909256db740ed109532ab1483c",
              "81f9bfed178f666c332892cd568a78ed8918fe08aaee994d05428a75ab44f2ca"),
    "depth": ("17bb97973f29801224cd66f192c5ffacf82648b4",
              "5cbf68b91bd3065716b88b9ef85785023fef6f59ffae2d5762b05553cef9450d"),
}


def _config(model_dir, kind):
    revision, expected = _PINS[kind]
    repo = "diffusers/controlnet-" + kind + "-sdxl-1.0"
    rows = [r for r in weights.files() if r["repo"] == repo and r["revision"] == revision]
    config, = (r for r in rows if r["path"] == "config.json")
    weight, = (r for r in rows if r["path"] == "diffusion_pytorch_model.fp16.safetensors")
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
    return dict(repo=repo, revision=revision, config_sha256=expected,
                declared_weight_sha256=weight["sha256"]), json.loads(raw)


def inspect_control(*, pe_python, model_dir, kind, png, control_sha256, classifier_free_guidance):
    """上层须另行核准来源、配准、授权、参数与掩膜。声明的权重摘要只来自固定清单。"""
    try:
        cfg = classifier_free_guidance
        if (type(cfg) is not bool or type(kind) is not str or kind not in _PINS or type(png) is not bytes
                or type(control_sha256) is not str or sha256(png).hexdigest() != control_sha256):
            raise ValueError("input")
        # IHDR 的位深和颜色类型先于解码检查，避免把扩展到 L 的低位灰度当成 8 位原件。
        if png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" or png[24:26] != b"\x08\x00":
            raise ValueError("control format")
        plane = np.asarray(base._image(png, mode="L"))
        if kind == "canny" and not np.all((plane == 0) | (plane == 255)):
            raise ValueError("edge values")
        identity, config = _config(model_dir, kind)
        packet = json.dumps(dict(control_png=b64encode(png).decode("ascii"), cfg=cfg,
                                 model=identity, config=config), sort_keys=True).encode("ascii")
        received = base._invoke(Path(pe_python), packet)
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
    except (ValueError, OSError, RuntimeError, TypeError, OverflowError, subprocess.SubprocessError):
        raise InvalidBrief({"/control": "本机条件图、配置、环境或预处理回执不一致"}) from None
