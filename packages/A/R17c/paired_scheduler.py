"""核对既有 SDXL 技术批次的 Euler 调度器。无需安装推理库或读取模型目录。"""
from packages.A.GPU.analysis import require

# 文件版本由 GPU/models.json 的 Git blob 固定，文件摘要与 R16f 小文件核验一致。
CONFIG_SHA = "af3e45a949aff8b8341ab8b811429ec03fee857a700a1d9477363e4fff9666e2"
NORMALIZED_SHA = "6e8a88720ad33383c68bf68b2781d9c9ee64ebcee332f6cc6ae70e6b9733187f"

# 以下为固定修订在 Diffusers 0.35.1 中解析出的运行参数，用于复算两种摘要。
# _diffusers_version 是上游配置的写入版本，与本机解析库版本含义不同。
_DEFAULTS = dict(final_sigmas_type="zero", rescale_betas_zero_snr=False,
                 sigma_max=None, sigma_min=None, timestep_type="discrete",
                 use_beta_sigmas=False, use_exponential_sigmas=False)


def euler(order):
    require(isinstance(order, list) and all(isinstance(s, str) for s in order)
            and sorted(order) == sorted(_DEFAULTS), "scheduler defaults")
    return dict(
        _class_name="EulerDiscreteScheduler", _diffusers_version="0.19.0.dev0",
        num_train_timesteps=1000, steps_offset=1, timestep_spacing="leading",
        beta_schedule="scaled_linear", beta_start=0.00085, beta_end=0.012, trained_betas=None,
        interpolation_type="linear", use_karras_sigmas=False, prediction_type="epsilon",
        set_alpha_to_one=False, clip_sample=False, sample_max_value=1.0, skip_prk_steps=True,
        _use_default_values=list(order), **_DEFAULTS,
    )


def verify(models, settings, rows, digest):
    config, = [m for m in models if m["path"] == "scheduler/scheduler_config.json"]
    require(config["sha256"] == CONFIG_SHA, "scheduler file")
    canonical = euler(sorted(_DEFAULTS))
    require(settings["scheduler"] == canonical["_class_name"] and
            digest(canonical) == NORMALIZED_SHA, "scheduler profile")
    for row in rows:
        # 仅默认字段名的枚举顺序可变，每条原摘要仍须匹配该条记录的顺序。
        original = euler(row["scheduler_defaults"])
        require(row["scheduler"] == NORMALIZED_SHA and
                row["scheduler_raw"] == digest(original), "scheduler evidence")
