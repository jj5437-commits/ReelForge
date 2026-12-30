# seedvr2.json — SeedVR2 超分（832×480 → 1248×720）

## 来源（真实已提交脚本，非编造）
- 主来源：`~/workspace/animal-short-drama/ep01-dabai-chi-cao/work/run_ep01_seedvr.py` 的 `wf()`（ep01 各镜超分到 1248×720，台式机 8188）。本模板与之逐节点一致，仅把输入视频名/目标宽高/fps 换成占位符。
- 变体：`~/workspace/shanhe-ruxi-mv/video/upscale_seedvr2.py`（《山河入戏》14 镜修复，x1.5 倍率版）：ImageScaleBy(scale_by=1.5) 代替 ImageScale，且**没有** SeedVR2TemporalChunk/Merge 两节点，SaveVideo format=mp4/codec=h264。两版都实测跑通；本模板取带时序分块的 ep01 版（长视频更稳）。
- SeedVR2 节点为 ComfyUI 0.50.0 **核心原生模板节点**（不在 custom_nodes，盘点已核实；2026-12-27 以原生模板装入）。
- 提交方式：POST `http://127.0.0.1:8188/prompt`；输入视频先放 input 目录，`{{FIRST_FRAME}}` 按对接约定填上传后的 clip 视频文件名（LoadVideo 的 file）。输出 `output/video/`。

## 节点清单（15 节点）
| id | class_type | 说明 |
|---|---|---|
| 1 | UNETLoader | `seedvr2_3b_int8_convrot.safetensors`（3298.1MB，diffusion_models/） |
| 2 | VAELoader | `seedvr2_ema_vae_fp16.safetensors`（478.1MB，vae/） |
| 3 | LoadVideo | file=`{{FIRST_FRAME}}` |
| 4 | GetVideoComponents | 取 images（音频未接回，超分输出无声，合成阶段再 mux 原声） |
| 5 | ImageScale | lanczos，width=`{{WIDTH}}` height=`{{HEIGHT}}`，crop=disabled（实测 1248×720） |
| 6 | SeedVR2Preprocess | |
| 7 | VAEEncode | |
| 8 | SeedVR2TemporalChunk | temporal_overlap=0，chunking_mode=auto |
| 9 | SeedVR2Conditioning | 输出 positive/negative |
| 10 | KSampler | seed=42（写死，实测值），steps=1，cfg=1.0，euler/simple，denoise=1.0 |
| 11 | SeedVR2TemporalMerge | |
| 12 | VAEDecode | |
| 13 | SeedVR2PostProcessing | color_correction_method=lab |
| 14 | CreateVideo | fps=`{{FPS}}` |
| 15 | SaveVideo | prefix=`video/shortdrama-seedvr2`（调度器可改写），format/codec=auto |

## 占位符
- 已供给：`{{FIRST_FRAME}}`（clip 视频文件名）。
- **需协调者补供给**：`{{WIDTH}}`/`{{HEIGHT}}`（目标分辨率，实测 1248/720，可固定填）、`{{FPS}}`（须与源 clip 一致：H3 源 24、美图源 25，山河脚本即按此分；填错会变速）。
- `{{SEED}}` 未用：KSampler seed 写死 42（两脚本一致）。

## 已实测 / 未验证
- 已实测：832×480→1248×720（ep01）、x1.5→720p 级（山河 14 镜）、832×480→1872×1080 一镜 5 秒耗时 620.2 秒约 5.2 秒/帧（盛装秀 K11，近景略过锐）；整片超分耗时大。
- 未验证：带音频直通（模板不接音频）、>1080p 目标、temporal_overlap≠0。
- 模型来源：**待核实**——本机脚本与记忆只记录「2026-12-27 台式机直连下载、ComfyUI 原生模板」，未找到仓库名/URL，安装包定版前须补核（不要凭文件名猜仓库）。
