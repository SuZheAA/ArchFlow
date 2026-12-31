"""PM 子进程：按 PX 的 S0 分阶段加载并计量一次无控制的图生图。

真实阶段只由 s0.py measure 启动，须先过全部前置检查。演练用 FakeKit，不导入 torch。
两者共用同一个调度函数和 Meter，所以演练能检验顺序、消息和失败记录，不能检验显存和数值。
"""
from __future__ import annotations

import contextlib
import gc
import hashlib
import io
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from packages.B.EXP.worker import guard as strict_guard  # noqa: E402
from packages.B.PE import env_fingerprint as pe  # noqa: E402
from packages.B.PM import worker  # noqa: E402
from packages.B.PM.worker import RUNS, STAGES, STEPS, Blank, Condition, Meter, Numeric, say  # noqa: E402

MIB = 1 << 20
GPU = pe.PROFILES["windows-gpu"]
BASE = "stable-diffusion-xl-base-1.0"
CONFIG = ROOT / "packages/A/GPU/technical.json"  # 与服务器首轮同一份参数
INPUT = ROOT / "packages/B/EXP/inputs/house-demo-01-pad512/normalized.png"  # 自制样例，可公开
DIGESTS = ("input", "embeddings", "pooled", "latent", "noise", "initial", "scheduler", "output")
REPEATED = ("input", "embeddings", "pooled", "latent", "noise", "initial", "scheduler")  # 冷热必须相同
LOADS = ("text_encoder", "text_encoder_2", "vae_encode", "unet", "vae_decode")
MIN_STD = 2  # 三个通道标准差都小于它即为近似纯色，与 EXP 相同


def guard(event, args):
    """禁止联网和启动其他程序。回环地址除外，因为 Windows 的 socketpair 靠它实现。"""
    if event in ("socket.connect", "socket.bind") and isinstance(args[1], tuple) and args[1][0] in ("127.0.0.1", "::1"):
        return
    strict_guard(event, args)


def read_input(expected: str) -> bytes:
    """只读一次。调用方须用返回的字节解码，不得再读文件。摘要不符时不回报摘要，直接失败。"""
    raw = INPUT.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise Condition()
    return raw


def expected_effective(config: dict, cap_mib: int) -> dict:
    """运行后从对象上读回的参数应有的值。"""
    return {"size": [config["size"]] * 2, "steps": config["steps"], "steps_run": STEPS, "guidance": config["guidance"],
            "scheduler": config["scheduler"], "unet_dtype": f"torch.{config['dtype']}", "vae_dtype": "torch.float32",
            "tiling": True, "tiles": config["tiles"], "cap_mib": cap_mib}


class S0Kit:
    """PX 第二节的 S0。每个阶段只让自己需要的模型进显存，结束前释放。

    热复验重做全部阶段，因为 PX 要求解码前释放主干。冷热差异只来自进程和文件缓存。
    """

    def __init__(self, job, tell=say):
        import numpy
        import torch
        self.np, self.torch, self.tell = numpy, torch, tell
        self.config = json.loads(CONFIG.read_text(encoding="utf-8"))
        self.base, self.out = Path(job["folder"]) / BASE, Path(job["out"])
        self.device, self.input_sha256 = torch.cuda, job["input_sha256"]
        if (torch.__version__, torch.cuda.get_device_name(0)) != (GPU["torch"], GPU["gpu_name"]):
            raise RuntimeError("PyTorch 版本或显卡与 PE 期望值不同")
        total = torch.cuda.get_device_properties(0).total_memory
        torch.cuda.set_per_process_memory_fraction(job["cap_mib"] * MIB / total)
        self.effective = {"cap_mib": round(torch.cuda.get_per_process_memory_fraction() * total / MIB)}

    # ---------- 共用 ----------

    def digest(self, run, name, value):
        self.tell("digest", run=run, name=name, value=value)

    def tensor(self, run, name, value):
        from packages.A.GPU.run import tensor_sha
        self.digest(run, name, tensor_sha(value))

    def finite(self, value):
        if not bool(self.torch.isfinite(value).all()):
            raise Numeric()

    def load_model(self, run, label, cls, folder, dtype):
        start = time.perf_counter_ns()
        model = cls.from_pretrained(str(self.base / folder), torch_dtype=dtype, variant="fp16", use_safetensors=True,
                                    local_files_only=True).eval()
        self.tell("load", run=run, name=label, us=(time.perf_counter_ns() - start) // 1000)
        return model

    def load_vae(self, run, label):
        from diffusers import AutoencoderKL
        vae = self.load_model(run, label, AutoencoderKL, "vae", self.torch.float32).to("cuda")
        vae.enable_tiling()
        vae.tile_sample_min_size, vae.tile_latent_min_size = self.config["tiles"]  # 默认阈值 1024，不改等于没分块
        return vae

    def release(self):
        """调用前须先删掉模型的引用。卸载钩子有循环引用，所以要显式回收。"""
        gc.collect()
        self.torch.cuda.empty_cache()

    # ---------- 阶段 ----------

    def preprocess(self, run):
        from PIL import Image
        raw = read_input(self.input_sha256)
        self.digest(run, "input", self.input_sha256)
        with Image.open(io.BytesIO(raw)) as image:
            self.pixels = self.np.array(image.convert("RGB"))

    def text(self, run):
        from transformers import CLIPTextModel, CLIPTextModelWithProjection, CLIPTokenizer
        torch, parts = self.torch, []
        for suffix, cls in (("", CLIPTextModel), ("_2", CLIPTextModelWithProjection)):
            tokenizer = CLIPTokenizer.from_pretrained(str(self.base / f"tokenizer{suffix}"), local_files_only=True)
            ids = tokenizer([self.config["prompt"], self.config["negative"]], padding="max_length", truncation=True,
                            max_length=tokenizer.model_max_length, return_tensors="pt").input_ids
            model = self.load_model(run, f"text_encoder{suffix}", cls, f"text_encoder{suffix}", torch.float16).to("cuda")
            encoded = model(ids.to("cuda"), output_hidden_states=True)
            parts.append(encoded.hidden_states[-2].cpu())
            if suffix:
                self.pooled = encoded.text_embeds.cpu()
            del model, encoded
            self.release()
        self.embeddings = torch.cat(parts, dim=-1)
        self.finite(self.embeddings)
        self.tensor(run, "embeddings", self.embeddings)
        self.tensor(run, "pooled", self.pooled)

    def encode(self, run):
        torch, vae = self.torch, self.load_vae(run, "vae_encode")
        source = torch.from_numpy(self.pixels).permute(2, 0, 1)[None].float().to("cuda") / 127.5 - 1
        # 取分布的众数而不抽样，与 packages/A/GPU/run.py 相同
        latent = vae.encode(source).latent_dist.mode() * vae.config.scaling_factor
        self.latent = latent.half().cpu().contiguous()
        del vae, source, latent
        self.release()
        self.finite(self.latent)
        self.tensor(run, "latent", self.latent)

    def load(self, run):
        from diffusers import (AutoencoderKL, EulerDiscreteScheduler, StableDiffusionXLImg2ImgPipeline, UNet2DConditionModel)
        from packages.A.GPU.run import scheduler_identity
        torch = self.torch
        unet = self.load_model(run, "unet", UNet2DConditionModel, "unet", torch.float16)
        unet.enable_group_offload(onload_device=torch.device("cuda"), offload_device=torch.device("cpu"),
                                  offload_type="block_level", num_blocks_per_group=1, use_stream=False)
        scheduler = EulerDiscreteScheduler.from_pretrained(str(self.base / "scheduler"), local_files_only=True)
        self.digest(run, "scheduler", scheduler_identity(scheduler.config))
        # 输入输出都是潜变量时，管线只读 VAE 的配置，但不接受 None。放在 meta 设备上，不占内存和显存
        with torch.device("meta"):
            shell = AutoencoderKL.from_config(AutoencoderKL.load_config(str(self.base / "vae"), local_files_only=True))
        self.pipe = StableDiffusionXLImg2ImgPipeline(vae=shell, text_encoder=None, text_encoder_2=None, tokenizer=None,
                                                     tokenizer_2=None, unet=unet, scheduler=scheduler, add_watermarker=False)
        self.pipe.set_progress_bar_config(disable=True)
        if self.pipe._execution_device.type != "cuda":
            raise RuntimeError("按块卸载没有生效")

    def denoise(self, run):
        from packages.A.GPU.run import ENCODING
        torch, config, pipe = self.torch, self.config, self.pipe
        add_noise = pipe.scheduler.add_noise

        def traced(latents, noise, timesteps):
            mixed = add_noise(latents, noise, timesteps)
            self.tensor(run, "noise", noise)
            self.tensor(run, "initial", mixed)
            return mixed

        last = time.perf_counter_ns()

        def after_step(_pipe, _index, _timestep, tensors):
            nonlocal last
            torch.cuda.synchronize()
            now = time.perf_counter_ns()
            self.tell("step", run=run, us=(now - last) // 1000)
            self.finite(tensors["latents"])
            last = time.perf_counter_ns()  # 检查和回报不计入下一步
            return tensors

        pipe.scheduler.add_noise = traced
        try:
            out = pipe(prompt_embeds=self.embeddings[:1].to("cuda"), negative_prompt_embeds=self.embeddings[1:].to("cuda"),
                       pooled_prompt_embeds=self.pooled[:1].to("cuda"), negative_pooled_prompt_embeds=self.pooled[1:].to("cuda"),
                       image=self.latent.to("cuda"), num_inference_steps=config["steps"], strength=config["strength"],
                       guidance_scale=config["guidance"], generator=torch.Generator(device="cpu").manual_seed(config["seed"]),
                       original_size=tuple(ENCODING["original_size"]), target_size=tuple(ENCODING["target_size"]),
                       crops_coords_top_left=tuple(ENCODING["crop"]), output_type="latent", callback_on_step_end=after_step).images
        finally:
            pipe.scheduler.add_noise = add_noise
        self.effective.update(steps=pipe.scheduler.num_inference_steps, steps_run=pipe.num_timesteps, guidance=pipe.guidance_scale,
                              scheduler=type(pipe.scheduler).__name__, unet_dtype=str(pipe.unet.dtype))
        self.latent = out.cpu()
        self.pipe = None
        del pipe, add_noise, traced, after_step, out
        self.release()

    def decode(self, run):
        vae = self.load_vae(run, "vae_decode")
        image = vae.decode(self.latent.to("cuda").float() / vae.config.scaling_factor, return_dict=False)[0]
        self.finite(image)
        self.pixels = (image[0].permute(1, 2, 0).float() / 2 + 0.5).clamp(0, 1).mul(255).round().byte().cpu().numpy()
        self.effective.update(size=list(self.pixels.shape[:2]), vae_dtype=str(vae.dtype), tiling=vae.use_tiling,
                              tiles=[vae.tile_sample_min_size, vae.tile_latent_min_size])
        del vae, image
        self.release()
        if self.pixels.reshape(-1, 3).std(axis=0).max() < MIN_STD:
            raise Blank()

    def save(self, run):
        from PIL import Image
        path = self.out.with_name(f"{self.out.stem}-{run}.png")
        with open(path, "xb") as handle:  # 已存在则报错，不覆盖
            Image.fromarray(self.pixels).save(handle, format="PNG")
            handle.flush()
            os.fsync(handle.fileno())
        self.digest(run, "output", hashlib.sha256(path.read_bytes()).hexdigest())
        self.tell("effective", run=run, value=self.effective)

    def steps(self, _meter, _run):
        """真实去噪由管线的回调逐步计时。"""


# ---------- 演练 ----------

class FakeKit:
    """同样的阶段和消息，数值是虚构的，不导入 torch，不分配显存。"""
    MIB = {"text": 1600, "encode": 700, "load": 0, "denoise": 3000, "decode": 1900}
    DIGESTS = {"text": ("embeddings", "pooled"), "encode": ("latent",), "load": ("scheduler",),
               "denoise": ("noise", "initial"), "save": ("output",)}
    LOADS = {"text": LOADS[:2], "encode": LOADS[2:3], "load": LOADS[3:4], "decode": LOADS[4:]}

    def __init__(self, job, tell=say):
        self.device, self.tell, self.fault = worker.FakeDevice(), tell, job["fault"]
        self.input_sha256 = job["input_sha256"]
        self.effective = expected_effective(json.loads(CONFIG.read_text(encoding="utf-8")), job["cap_mib"])

    def broken(self, run, name):
        return self.fault.get("kind") if (self.fault.get("run"), self.fault.get("stage")) == (run, name) else None

    def __getattr__(self, name):
        if name not in STAGES:
            raise AttributeError(name)

        def stage(run):
            self.device.hold(self.MIB.get(name, 0))
            kind = self.broken(run, name)
            worker.trip(kind)
            if name == "preprocess":  # 与真实执行读同一个文件，做同样的核对，只是不解码
                read_input("0" * 64 if kind == "input" else self.input_sha256)
                self.tell("digest", run=run, name="input", value=self.input_sha256)
            for label in self.LOADS.get(name, ()):
                self.tell("load", run=run, name=label, us=1000)
            for label in self.DIGESTS.get(name, ()):
                text = f"FAKE {label}" + (run if kind == "drift" else "")
                self.tell("digest", run=run, name=label, value=hashlib.sha256(text.encode()).hexdigest())
            if name == "save":
                value = dict(self.effective, steps=30) if kind == "effective" else self.effective
                self.tell("effective", run=run, value=value)
            time.sleep(0.3 if kind == "wait" else 0.01)
            if name != "denoise":
                self.device.hold(0)
        return stage

    def steps(self, meter, run):
        slow = self.broken(run, "denoise") == "slow"
        meter.steps(run, STEPS, lambda index: time.sleep(0.1 if slow and index > 1 else 0.01))
        self.device.hold(0)


def drive(kit, tell=say) -> None:
    meter = Meter(kit.device, tell)
    for run in RUNS:
        for name in STAGES:
            if isinstance(kit, FakeKit):
                kit.device.broken = kit.broken(run, name) == "sync_oom"
            with meter.stage(run, name):
                getattr(kit, name)(run)
                if name == "denoise":
                    kit.steps(meter, run)


def main() -> int:
    job = json.loads(sys.stdin.readline())
    sys.addaudithook(guard)  # 先封住网络，再导入推理库。防误用，不是沙箱
    say("hello")
    if job["kit"] == "fake":
        kit, context = FakeKit(job), contextlib.nullcontext()
    elif job["kit"] == "s0":
        kit = S0Kit(job)
        context = kit.torch.inference_mode()
    else:
        raise ValueError("未知的执行方式")
    with context:
        drive(kit)  # 出错时完整堆栈只进本机日志，类别已由 Meter 回报
    say("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
