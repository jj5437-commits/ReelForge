# h3_triprism_i2v.json — H3 triprism 首尾帧图生视频（空镜/远景/舞蹈）

## 来源（真实已提交脚本，非编造）
- 主来源：`~/workspace/animal-short-drama/theme-mv/work/run_mv_tri.py` 的 `wf()`（《天台五小只》主题歌 MV，2026-12-29 正在台式机 8188 上跑；盘点时 GET /queue 抓到正在执行的 S9 镜工作流与本模板逐节点一致，length=192、steps=12）。只读参考，未动该脚本与输出。
- 同构脚本：`~/workspace/animal-short-drama/ep01-dabai-chi-cao/work/run_ep01_tri.py` 及各集 `run_ep*_tri.py`（第 1–10 集已交付）；`~/workspace/goals/h3-topaz/hidden_files/run_h3_sample.py`（8 步小样）；原始 UI 工作流 `~/workspace/user/files/10-H3.json`（UI 格式，未用作模板来源）。
- 提交方式：POST `http://127.0.0.1:8188/prompt`；首/尾帧图先放 input 目录，填文件名。输出 `output/video/<prefix>_00001_.mp4`，24fps，自带音频轨（CreateVideo 接 VAEDecodeAudio）。

## 两种已验证变体（重要）
1. **首尾帧版（本模板）**：节点 11 = `MiniMaxH3ImageToVideo`（clip/vae/prompt/width/height/length/first_frame/last_frame）。主题歌 MV 17 镜在用。
2. **参考图版（ep01–ep10 各集在用）**：节点 11 换成 `MiniMaxH3ReferenceToVideo`，inputs 为 clip/prompt/width/height/length/vae/audio_vae/`ref_images.ref_image_0`=[首帧]/ref_image_size="match"，无尾帧、无节点 21；其余节点完全相同。调度器在无尾帧图时可二选一：
   - 删节点 21 且删节点 11 的 `last_frame` 输入（**未真机验证**，ImageToVideo 的 last_frame 是否可选未确认）；
   - 或切到参考图版节点 11（已验证，推荐）。

## 节点清单（21 节点）
| id | class_type | 归属 |
|---|---|---|
| 1 | UNETLoader | 核心；`H3\Sulphur3_10ErosMax_SingularityV2_TriPRISM_TurboFusion_realism_int8_convrot.safetensors`（20082.2MB，diffusion_models/H3/，注意子目录前缀 `H3\`） |
| 2 | ModelAttentionBackend | 核心（不在 custom_nodes）；attention="comfy kitchen attention" |
| 3 | MiniMaxLowVRAMAttention | ComfyUI-KJNodes；head_chunks=4 |
| 4 | MiniMaxChunkFeedForward | 插件（KJNodes/YCNodes 一带，未逐一核实到文件）；chunks=2 |
| 5 | BlockSparseAttention | selflift-Avatar；spark-attn，keep_percent=20 |
| 6 | MiniMaxH3SigmaShift | 插件；shift_video=12 / shift_audio=3 |
| 7 | H3ClipLoaderAny | ComfyUI-H3-Multishot；`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`（14960.4MB），type=minimax |
| 8/9 | VAELoader | 核心；video vae int8（2680.8MB）/ audio vae fp32（577.2MB） |
| 10/21 | LoadImage | 核心；首帧/尾帧 |
| 11 | MiniMaxH3ImageToVideo | ComfyUI-KJNodes（minimax_nodes.py） |
| 12 | H3FreeTextEncoder | ComfyUI-H3-Multishot |
| 13 | ConditioningZeroOut | 核心 |
| 14 | KSamplerSelect | 核心；euler |
| 15 | BasicScheduler | 核心；simple，steps=12（小样曾用 8），denoise=1.0；注意 model 接节点 1 原始模型、非节点 6 |
| 16 | SelfLiftAvatarH3Sampler | selflift-Avatar；transition_step=8、lowres_scale=0.6、upscaler_model=`minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors`（658.6MB，latent_upscale_models/）、cfg=1.0 |
| 17/18 | VAEDecode / VAEDecodeAudio | 核心 |
| 19 | CreateVideo | 核心；fps=24.0（写死，H3 实测均为 24） |
| 20 | SaveVideo | 核心；prefix=`video/shortdrama-h3tri`（调度器可改写） |

## 占位符
- `{{PROMPT}}`、`{{FIRST_FRAME}}`、`{{LAST_FRAME}}`（无尾帧时见上变体处理）、`{{SEED}}`、`{{WIDTH}}`、`{{HEIGHT}}`、`{{FRAMES}}`（后四者数值，调度器转 int）。
- 实测参数：832×480、length 124（小样）/192（MV，8 秒）/288（ep01 S2，12 秒）、steps=12、transition_step=8。832×480/8 步约 100 秒/124 帧（12-27 小样记录）。

## 已实测 / 未验证
- 已实测：832×480 首尾帧与参考图两变体、12 步、length 至 288、24fps 带音频输出；RTX 3060 12GB 上显存近满（盘点时 11423/12288 MiB）。
- 未验证：删 last_frame 的单首帧 ImageToVideo、非 832×480 分辨率、steps≠12 的质量、length 上限。
- 模型来源：triprism 主模型 hf-mirror `OliviaRossi/Minimax-H3-Sulphur3-10Erosmax-SingularityV2-TriPrism-TurboFusion`；latent upscaler hf-mirror `LBH-123-AI/Minimax_h3_latent_Upscaler`（均见台式机 `dl_h3_models.py`）；clip/双 VAE 来自 ModelScope `Comfy-Org/MiniMax-H3`（见台式机 `dl_h3.bat`）。盘上另有未被本工作流使用的 H3 LoRA（ref2v turbo fusion / pi_h3 adapter / realism 等），不属必需下载。
