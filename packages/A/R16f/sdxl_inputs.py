"""SDXL 首轮图生图输入核对。只运行 CPU 预处理，不加载权重或推理。"""
from base64 import b64decode, b64encode
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from PIL import Image

# 与仓库 GPU/models.json 中同一固定修订对应的三个小文件，逐件核对本机副本。
_FILES = {
    "model_index.json": "6d7b93508390ab91ac5bfbe4aeb4dc2d83f7bb1b05fb069d714b5b0c75f70d44",
    "scheduler/scheduler_config.json": "af3e45a949aff8b8341ab8b811429ec03fee857a700a1d9477363e4fff9666e2",
    "vae/config.json": "0b331c8ac22ded5f9997a144a575c1d113d6169aff262c353f39015bd24a6264",
}
_VERSIONS = {"torch": "2.6.0+cu124", "diffusers": "0.35.1", "transformers": "4.55.4"}


def _configs(root):
    if (not root.is_absolute() or root.anchor.startswith(("//", "\\\\"))
            or root.resolve(strict=True) != root):
        raise ValueError("model directory")
    data = {}
    for name, expected in _FILES.items():
        path = root / name
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 16384:
            raise ValueError("model file")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != expected:
            raise ValueError("model digest")
        data[name] = json.loads(raw)
    return data


def _image(raw, *, mode="RGB"):
    # Pillow 在打开和延迟解码时都可能抛出底层解析器的异常。仅在解码边界统一失败。
    try:
        with Image.open(BytesIO(raw), formats=["PNG"]) as im:
            if im.size != (1024, 1024) or im.mode != mode or im.is_animated or "transparency" in im.info:
                raise ValueError("normalized image")
            return Image.frombytes(mode, im.size, im.tobytes())
    except MemoryError:
        raise
    except Exception:
        raise ValueError("normalized image") from None


def _prepare_control(packet, data, torch, processor):
    from diffusers import StableDiffusionXLControlNetImg2ImgPipeline as Pipeline

    config = data["config"]
    if (config["_class_name"] != "ControlNetModel" or config["conditioning_channels"] != 3
            or config["controlnet_conditioning_channel_order"] != "rgb"
            or config["in_channels"] != 4 or config["cross_attention_dim"] != 2048
            or config["global_pool_conditions"] is not False):
        raise ValueError("control config")
    image = _image(b64decode(data["control_png"], validate=True), mode="L")
    context = SimpleNamespace(control_image_processor=processor(
        vae_scale_factor=8, do_convert_rgb=True, do_normalize=False))
    tensor = Pipeline.prepare_control_image(
        context, image=image, width=1024, height=1024, batch_size=1, num_images_per_prompt=1,
        device="cpu", dtype=torch.float16, do_classifier_free_guidance=data["cfg"], guess_mode=False)
    shape = [2 if data["cfg"] else 1, 3, 1024, 1024]
    if (torch.cuda.is_initialized() or tensor.device.type != "cpu" or tensor.dtype != torch.float16
            or list(tensor.shape) != shape):
        raise ValueError("control tensor")
    return dict(binding=sha256(packet).hexdigest(), shape=shape,
                tensor=sha256(tensor.contiguous().numpy().tobytes()).hexdigest())


def _worker(packet):
    # 仅由隔离 PE 进程调用。使用本地已核对的配置，不实例化网络或完整管线。
    from importlib.metadata import version
    from inspect import signature
    if os.environ.get("CUDA_VISIBLE_DEVICES") != "-1" or any(version(k) != v for k, v in _VERSIONS.items()):
        raise ValueError("environment")
    import torch
    from diffusers import EulerDiscreteScheduler, StableDiffusionXLImg2ImgPipeline as Pipeline
    from diffusers.image_processor import VaeImageProcessor

    data = json.loads(packet)
    if "control_png" in data:
        return _prepare_control(packet, data, torch, VaeImageProcessor)
    configs = data["configs"]
    if configs["model_index.json"]["scheduler"] != ["diffusers", "EulerDiscreteScheduler"]:
        raise ValueError("scheduler")
    params = data["params"]
    image = _image(b64decode(data["png"], validate=True))
    generator = torch.Generator(device="cpu").manual_seed(params["seed"])
    call = dict(prompt=data["positive"], image=image, generator=generator,
                strength=params["strength"], guidance_scale=params["guidance_scale"],
                num_inference_steps=params["steps"], original_size=(1024, 1024),
                target_size=(1024, 1024), crops_coords_top_left=(0, 0), num_images_per_prompt=1)
    # __call__ 接受 **kwargs，必须核对显式形参，避免拼写错误被吞掉。
    spec = signature(Pipeline.__call__)
    if not set(call) <= set(spec.parameters):
        raise ValueError("signature")
    scheduler = EulerDiscreteScheduler.from_config(configs["scheduler/scheduler_config.json"])
    context = SimpleNamespace(scheduler=scheduler)
    spec.bind(context, **call)
    Pipeline.check_inputs(context, call["prompt"], None, call["strength"], call["num_inference_steps"], None)
    factor = 2 ** (len(configs["vae/config.json"]["block_out_channels"]) - 1)
    tensor = VaeImageProcessor(vae_scale_factor=factor).preprocess(image)
    scheduler.set_timesteps(call["num_inference_steps"], device="cpu")
    times, actual = Pipeline.get_timesteps(context, call["num_inference_steps"], call["strength"], "cpu")
    if (torch.cuda.is_initialized() or factor != 8 or tensor.device.type != "cpu"
            or tensor.dtype != torch.float32 or tensor.shape != (1, 3, 1024, 1024)
            or scheduler.order != 1 or actual != len(times) or scheduler.begin_index != params["steps"] - actual):
        raise ValueError("layout")
    return dict(binding=sha256(packet).hexdigest(), seed=generator.initial_seed(),
                timesteps=times.tolist(), tensor=sha256(tensor.contiguous().numpy().tobytes()).hexdigest())


def _invoke(python, packet):
    if not python.is_absolute() or python.anchor.startswith(("//", "\\\\")) or not python.is_file():
        raise ValueError("interpreter")
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP") if k in os.environ}
    env.update(CUDA_VISIBLE_DEVICES="-1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
               DIFFUSERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", OMP_NUM_THREADS="2",
               OPENBLAS_NUM_THREADS="2", USE_TF="0", USE_FLAX="0")
    with TemporaryDirectory() as tmp:
        env["HF_HOME"] = tmp
        proc = subprocess.run([str(python), "-I", "-B", "-X", "utf8", str(Path(__file__).resolve())],
                              env=env, cwd=tmp, input=packet, capture_output=True, check=True, timeout=90)
    return json.loads(proc.stdout)


def _params(settings):
    params = {}
    names = ("seed", "steps", "strength", "guidance_scale")
    if type(settings) is not list or len(settings) != len(names):
        raise ValueError("settings")
    for name, row in zip(names, settings):
        if type(row) is not dict or set(row) != {"name", "value", "source"} or row["name"] != name:
            raise ValueError("setting")
        v = row["value"]
        if row["source"] != "explicit" and not (row["source"] == "default"
                and name in ("steps", "guidance_scale") and v == (20 if name == "steps" else 5)):
            raise ValueError("setting source")
        if type(v) not in ((int,) if name in ("seed", "steps") else (int, float)):
            raise ValueError("setting type")
        params[name] = v
    if not (0 <= params["seed"] < 2**32 and 1 <= params["steps"] <= 100
            and 0 < params["strength"] <= 1 and 0 <= params["guidance_scale"] <= 20
            and int(params["strength"] * params["steps"]) >= 1):
        raise ValueError("range")
    return params


def inspect_inputs(*, pe_python, model_dir, png, normalized_sha256, positive, settings):
    """仅由受信后端在核准本机用途后调用。上层仍须核准来源、词表、提示与使用期限。"""
    import numpy as np
    from packages.A.R02b.compiler import InvalidBrief
    from . import worker_guard

    try:
        params = _params(settings)
        if (type(positive) is not str or not positive.strip() or type(png) is not bytes
                or sha256(png).hexdigest() != normalized_sha256):
            raise ValueError("input")
        pixels = np.asarray(_image(png), dtype=np.float32)
        # 基于原像素独立重建 NCHW 小端 FP32，不信任子进程返回的摘要。
        expected = ((pixels / 255) * 2 - 1).transpose(2, 0, 1).astype("<f4")
        tensor = sha256(expected.tobytes()).hexdigest()
        configs = _configs(Path(model_dir))
        packet = json.dumps(dict(png=b64encode(png).decode("ascii"), positive=positive,
                                 params=params, configs=configs), sort_keys=True).encode("ascii")
        received = worker_guard.invoke(_invoke, Path(pe_python), packet)
        steps = params["steps"]
        effective = int(steps * params["strength"])
        # 固定 Euler leading、训练步 1000、偏移 1。只适用该固定调度配置。
        times = [float(i * (1000 // steps) + 1) for i in reversed(range(effective))]
        expected_receipt = dict(binding=sha256(packet).hexdigest(), seed=params["seed"],
                                timesteps=times, tensor=tensor)
        if (json.dumps(received, sort_keys=True, allow_nan=False) != json.dumps(expected_receipt, sort_keys=True)
                or _configs(Path(model_dir)) != configs):
            raise ValueError("receipt")
        return dict(stage="cpu_input_check", executable=False, inference=False, versions=dict(_VERSIONS),
                    scheduler="EulerDiscreteScheduler", configs=dict(_FILES), requested_steps=steps,
                    effective_steps=effective, timesteps=times, seed=params["seed"],
                    classifier_free_guidance=params["guidance_scale"] > 1,
                    tensor_sha256=tensor, normalized_sha256=normalized_sha256)
    except (worker_guard.WorkerStopped, worker_guard.WorkerBusy):
        raise
    except (ValueError, OSError, RuntimeError, TypeError, OverflowError,
            Image.DecompressionBombError, subprocess.SubprocessError):
        pass
    raise InvalidBrief({"/inputs": "本机 SDXL 输入、配置、环境或预处理回执不一致"})


if __name__ == "__main__":
    json.dump(_worker(sys.stdin.buffer.read()), sys.stdout, allow_nan=False)
