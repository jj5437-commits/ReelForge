# flux_klein_lockface.json — FLUX Klein 锁脸关键帧

## 来源（真实已提交脚本，非编造）
- 台式机 `C:\Users\xiaohu\run_flux3_sample.py`（2026-12-29 10:22，沈疏桐定妆照锁脸小样，78 秒/张、显存峰值约 7GB、左眼下痣保留，用户已确认纳入流程）。本模板与该脚本的 `wf` 字典逐节点一致，仅把 prompt / 参考图 / seed 换成占位符。
- 提交方式：POST `http://127.0.0.1:8188/prompt`，body `{"prompt": <本模板>}`；参考图须先放进 ComfyUI input 目录（8188 实例 base-directory 的 `input/`），`{{REF_IMAGE}}` 填文件名。
- 安装来源：台式机 `C:\Users\xiaohu\install_flux3.bat`——GGUF 节点 `git clone https://github.com/molbal/ComfyUI-GGUF` + `pip install gguf`；三件套模型从 hf-mirror 仓库 `webmp3/Sakura-FLUX.3-Image-Klein-GGUF` 下载。

## 节点清单（10 节点）
| id | class_type | 归属 | 说明 |
|---|---|---|---|
| 1 | UnetLoaderGGUF | custom_nodes/ComfyUI-GGUF (molbal) | `Sakura-FLUX.3-Image-Klein-Q6_K-4.35GiB.gguf`（4457.2MB，实测在 `models/diffusion_models/`；install bat 原写 `models/unet/`，现盘上在 diffusion_models，extra_model_paths 未映射 unet，安装包应放 diffusion_models） |
| 2 | CLIPLoader | ComfyUI 核心 | `Qwen3-VL-4B-Instruct-bf16-8.27GiB.safetensors`（8464.5MB，text_encoders/），type=`flux3` |
| 3 | VAELoader | 核心 | `flux2-vae.safetensors`（320.6MB，vae/） |
| 4 | CLIPTextEncode | 核心 | `{{PROMPT}}` |
| 11 | LoadImage | 核心 | `{{REF_IMAGE}}` 定妆照 |
| 32 | ConditioningZeroOut | 核心 | 负向=正向清零，无独立负向提示词 |
| 17 | ReferenceMultiLatent | 核心（不在 custom_nodes） | resolution=resize、megapixels=1.0，images.image0=参考图；输出 positive/negative/latent |
| 7 | KSampler | 核心 | seed=`{{SEED}}`，steps=16，cfg=1.0，euler/simple，denoise=1.0 |
| 8 | VAEDecode | 核心 | |
| 9 | SaveImage | 核心 | filename_prefix=`flux3_klein_lockface`（调度器可改写） |

## 占位符
- 已供给可用：`{{PROMPT}}`、`{{REF_IMAGE}}`、`{{SEED}}`（数值，调度器转 int）。
- `{{WIDTH}}`/`{{HEIGHT}}`：原工作流没有宽高输入，输出尺寸由参考图 + `resolution.megapixels=1.0` 决定，模板未使用这两个占位符；如需指定输出尺寸，未验证（需改 ReferenceMultiLatent 参数并真机试）。
- `{{FRAMES}}`：图片工位不用。

## 已实测 / 未验证
- 已实测：单参考图锁脸换场景换服装（沈疏桐小样 1 张）；steps=16/cfg=1.0/megapixels=1.0 组合。
- 未验证：多参考图（images.image1…）、非 1.0 megapixels、批量连续生成时的显存/耗时、与 H3 模型同实例切换时的卸载行为（8188 同实例跑 H3+FLUX，切换靠 ComfyUI 自动卸载，未做压力测试）。
