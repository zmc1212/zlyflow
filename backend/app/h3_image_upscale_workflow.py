"""H3 图像高清修复工作流（单张输入 → latent upscale → 高清输出）。

直接用 MiniMax H3 的 3D latent upscaler 把原图编码到 latent 空间、
放大、再 VAE 解码回像素空间。全程不经过采样器，纯 latent 变换，
成本极低（单张 1086×1448 → 2176×2880 实测约 30 秒 / RTX 4080 16GB）。

关键点：远端 ComfyUI 装了 ultralytics 后它 monkey-patch 了 PIL Image.open，
导致标准 LoadImage 节点在加载任何图片前都会先 import pi_heif。
因此用 ComfyUI-Easy-Use 的 `easy loadImageBase64` 作为输入——
它自己从 base64 → np.frombuffer → PIL Image.fromarray，
完全不走 Image.open，绕开 ultralytics 的 patch。

节点结构：
  easy loadImageBase64 → VAELoader → VAEEncode
  → LatentUpscaleModelLoader → MiniMaxH3LatentUpscaleWithModel
  → VAEDecode → SaveImage

全部 node_id 在本文件中集中定义，与 /prompt API 提交格式一致。
"""

from __future__ import annotations

from typing import Any

H3_IMAGE_UPSCALE_OUTPUT_NODE = "7"
H3_IMAGE_UPSCALE_FILENAME_PREFIX = "image/ZLY_AI_VIDEO_STUDIO_H3_Image_Upscale"

# 与 minimax_h3_refine_workflow.py 共用的 latent upscaler 权重
H3_IMAGE_UPSCALE_MODEL = "minimax_h3_latent_upscaler_3d_bf16.safetensors"
# MiniMax H3 Image 的 VAE（fp16，远端已存在）
H3_IMAGE_UPSCALE_VAE = "minimax_h3_image_vae_fp16.safetensors"


def build_h3_image_upscale_workflow(
    image_base64: str,
    *,
    width: int,
    height: int,
    filename_prefix: str = H3_IMAGE_UPSCALE_FILENAME_PREFIX,
) -> dict[str, dict[str, Any]]:
    """构建 H3 图像高清修复 ComfyUI API graph。

    Args:
        image_base64: 原始图片的 base64 字符串（不含 data: 前缀）。
        width: 目标输出宽度（像素）。
        height: 目标输出高度（像素）。
        filename_prefix: ComfyUI 输出文件名前缀。

    Returns:
        可直接 POST 到 /prompt 的 dict（node_id → {class_type, inputs}）。
    """
    w = width
    h = height
    # 保证是 latent 对齐的偶数
    w = max(32, w // 32 * 32)
    h = max(32, h // 32 * 32)

    return {
        "1": {
            "class_type": "easy loadImageBase64",
            "inputs": {
                "base64_data": image_base64,
                "image_output": "Hide",
                "save_prefix": "h3_upscale_input",
            },
        },
        "2": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": H3_IMAGE_UPSCALE_VAE},
        },
        "3": {
            "class_type": "VAEEncode",
            "inputs": {
                "pixels": ["1", 0],
                "vae": ["2", 0],
            },
        },
        "4": {
            "class_type": "LatentUpscaleModelLoader",
            "inputs": {"model_name": H3_IMAGE_UPSCALE_MODEL},
        },
        "5": {
            "class_type": "MiniMaxH3LatentUpscaleWithModel",
            "inputs": {
                "model": ["4", 0],
                "samples": ["3", 0],
                "width": w,
                "height": h,
            },
        },
        "6": {
            "class_type": "VAEDecode",
            "inputs": {
                "samples": ["5", 0],
                "vae": ["2", 0],
            },
        },
        "7": {
            "class_type": "SaveImage",
            "inputs": {
                "images": ["6", 0],
                "filename_prefix": filename_prefix,
            },
        },
    }
