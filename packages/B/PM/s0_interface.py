"""对照已安装的 Diffusers 核对 S0 用到的接口。由 test_s0.InterfaceTest 逐项放进独立子进程运行。

这里会导入推理库并建 meta 结构，所以文件名不带 test_，免得被测试发现机制载入父进程。
是否缺库由父进程判断。到了这里，导入失败就是错误，不得跳过。
"""
import inspect
import unittest
from unittest import mock


class InterfaceChecks(unittest.TestCase):
    """对照已安装的 Diffusers 核对接口。只建极小的空结构，不做前向计算，不读权重。"""

    def test_signatures(self):
        import torch
        from diffusers import AutoencoderKL, StableDiffusionXLImg2ImgPipeline as Pipeline, UNet2DConditionModel
        call = set(inspect.signature(Pipeline.__call__).parameters)
        self.assertLessEqual({"prompt_embeds", "negative_prompt_embeds", "pooled_prompt_embeds", "negative_pooled_prompt_embeds", "image",
                              "num_inference_steps", "strength", "guidance_scale", "generator", "original_size", "target_size",
                              "crops_coords_top_left", "output_type", "callback_on_step_end"}, call)
        self.assertLessEqual({"onload_device", "offload_device", "offload_type", "num_blocks_per_group", "use_stream"},
                             set(inspect.signature(UNet2DConditionModel.enable_group_offload).parameters))
        self.assertTrue(isinstance(Pipeline.num_timesteps, property) and isinstance(Pipeline.guidance_scale, property))
        self.assertTrue(hasattr(AutoencoderKL, "enable_tiling") and hasattr(torch.cuda, "get_per_process_memory_fraction"))

    def test_pipeline_accepts_config_only_vae(self):
        """管线接受 meta 设备上的 VAE，执行设备取自主干的卸载设置。"""
        import torch
        from diffusers import AutoencoderKL, EulerDiscreteScheduler, StableDiffusionXLImg2ImgPipeline, UNet2DConditionModel
        with torch.device("meta"):
            shell = AutoencoderKL.from_config(dict(AutoencoderKL(block_out_channels=(8,), norm_num_groups=4).config))
        unet = UNet2DConditionModel(block_out_channels=(8, 8), norm_num_groups=4, cross_attention_dim=8, attention_head_dim=2,
                                    down_block_types=("DownBlock2D", "CrossAttnDownBlock2D"), up_block_types=("CrossAttnUpBlock2D", "UpBlock2D"))
        with mock.patch.object(torch.accelerator, "current_accelerator", return_value=torch.device("cuda")):  # 只用来取模块名
            unet.enable_group_offload(onload_device=torch.device("cpu"), offload_device=torch.device("cpu"), offload_type="block_level",
                                      num_blocks_per_group=1, use_stream=False)
        pipe = StableDiffusionXLImg2ImgPipeline(vae=shell, text_encoder=None, text_encoder_2=None, tokenizer=None, tokenizer_2=None,
                                                unet=unet, scheduler=EulerDiscreteScheduler(), add_watermarker=False)
        self.assertEqual({p.device.type for p in shell.parameters()}, {"meta"})
        self.assertEqual(pipe._execution_device.type, "cpu")
        self.assertIsNotNone(pipe.vae.config.scaling_factor)
