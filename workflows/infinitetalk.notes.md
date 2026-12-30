# infinitetalk.json — 美图 InfiniteTalk 音频驱动对白/演唱（单段版）

## 来源（真实已提交脚本，非编造）
- `~/workspace/yizhan-tingfeng-mv-v02/infinitetalk/run_it_batch.py` 的 `build()`（《一盏听风》MV 17 个人物镜全量批次，2026-12-26 跑完）与 `run_sample.py`（KF07 小样，SEG_LENS=[81,81,81,41]）。本模板 = build() 在单段（seg_lens 只有一段）时的展开结果，节点 id 沿用原脚本（段节点 100–105、输出 900/901）。
- 原始 UI 模板 `~/workspace/yizhan-tingfeng-mv-v02/infinitetalk/template.json` 是 UI 格式（nodes/links），未用作模板来源；台式机 `E:\InfiniteTalk\sample_workflow.json` 是 run_sample.py 写出的 API 格式小样工作流。
- 服务：8189 是**第二个 ComfyUI 实例**（同一份 E:\ComfyUI-0.50.0 代码），启动命令见台式机 `C:\Users\xiaohu\run_comfy_it.bat`：
  `python.exe E:\ComfyUI-0.50.0\main.py --base-directory E:\InfiniteTalk --port 8189 --listen 127.0.0.1 --disable-all-custom-nodes`
  即美图全部节点为 ComfyUI 核心原生节点（WanInfiniteTalkToVideo 等不在 custom_nodes 里，盘点已核实），模型/input/output 都在 base 目录 `E:\InfiniteTalk\` 下。盘点时 8189 未在监听（美图批次需单独启动，与 8188 不能同时吃满显存，调度器须串行切换）。
- 提交方式：POST `http://127.0.0.1:8189/prompt`；首帧图与音频先放 `E:\InfiniteTalk\input\`，填文件名。输出 `E:\InfiniteTalk\output\video\`，25fps，音频轨=驱动音频原样 mux。

## 长音频必须分段链式展开（调度器职责，模板本身只是单段）
单段上限 81 帧（25fps 约 3.24 秒）。`prep_it_batch.py` 的分段规则（实测）：
- frames = ceil(时长×25)；末段长度必须 4n+1，否则 audio embed 帧数不能被 4 整除报错（KF02/KF03 末段 66 帧实测失败），向上补 0–3 帧、合成时裁掉。
- seg_lens(frames)：≤81 → [frames]；否则首段 81，其后每段贡献 72 新帧（段长 81、含 9 帧 motion 上下文），末段 = 剩余+9。
- build() 展开：每段一组节点（WanInfiniteTalkToVideo/CFGGuider/BasicScheduler/RandomNoise/SamplerCustomAdvanced/VAEDecode，id 从 100 起每段 +10）；第 2 段起 WanInfiniteTalkToVideo 增加 `previous_frames`=[上一段合并图,0]；段解码后用 ImageFromBatch(batch_index=9, length=段长-9) 切掉上下文帧，再 BatchImagesNode 与之前合并。seed 每段 +1。
- 驱动音频须整段一次喂入（LoadAudio 全长），分段靠 previous_frames 续接，不要切音频。无人声段须先在驱动音频里数字静音并核对歌词/台词时间轴（站立教训）。

## 节点清单（20 节点，单段）
| id | class_type | 说明 |
|---|---|---|
| 1 | UNETLoader | `wan2.1_i2v_480p_14B_fp8_scaled.safetensors`（15641.6MB，diffusion_models/）。注意：盘上另有 Kijai 版 `Wan2_1-I2V-14B-480p_fp8_e4m3fn_scaled_KJ.safetensors`（15872.3MB）**不是**批次实测用的那个，不要混 |
| 2 | LoraLoaderModelOnly | `lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors`（703.8MB），strength=1.0 |
| 3 | CLIPLoader | `umt5_xxl_fp8_e4m3fn_scaled.safetensors`（6423.9MB），type=wan |
| 4 | CLIPTextEncode | `{{PROMPT}}` |
| 5 | ConditioningZeroOut | 负向清零 |
| 6 | VAELoader | `Wan2_1_VAE_bf16.safetensors`（242.0MB） |
| 7 | ModelPatchLoader | `wan2.1_infiniteTalk_single_fp16.safetensors`（4887.8MB，model_patches/） |
| 8 | AudioEncoderLoader | `wav2vec2-chinese-base_fp16.safetensors`（181.3MB，audio_encoders/） |
| 9 | LoadAudio | `{{AUDIO}}` |
| 10 | AudioEncoderEncode | |
| 11 | LoadImage | `{{FIRST_FRAME}}` |
| 12 | KSamplerSelect | euler |
| 100 | WanInfiniteTalkToVideo | mode=single_speaker，832×480，length=`{{FRAMES}}`，motion_frame_count=9，audio_scale=1.0 |
| 101 | CFGGuider | cfg=1.0 |
| 102 | BasicScheduler | normal，steps=6，denoise=1.0 |
| 103 | RandomNoise | noise_seed=`{{SEED}}` |
| 104 | SamplerCustomAdvanced | |
| 105 | VAEDecode | |
| 900 | CreateVideo | fps=25.0（写死，美图实测 25），audio=驱动音频 |
| 901 | SaveVideo | prefix=`video/shortdrama-infinitetalk`（调度器可改写） |

全部节点为 ComfyUI 0.50.0 核心原生（8189 以 --disable-all-custom-nodes 启动仍可跑，实证）。

## 占位符
- 已供给：`{{FIRST_FRAME}}`、`{{AUDIO}}`。
- **需协调者补供给**：`{{PROMPT}}`（对白镜提示词，必需）、`{{SEED}}`、`{{WIDTH}}`/`{{HEIGHT}}`（实测写死 832×480，可由调度器固定填 832/480）、`{{FRAMES}}`（单段 ≤81 且末段 4n+1；长镜由调度器按上节规则展开多段，不能只填总帧数）。

## 已实测 / 未验证
- 已实测：832×480、25fps、steps=6、单段 81 帧与多段链式（至 17 镜整批）、480p 约 27 分钟/10 秒镜（站立记录）、音频驱动整头整身。
- 未验证：非 832×480、双人模式（mode 只有 single_speaker 实测，模板.json UI 版含双人节点但未跑）、audio_scale≠1.0。
- 模型来源（dl_infinitetalk.py / dl_ms.py 实录）：主模型 ModelScope `Comfy-Org/Wan_2.1_ComfyUI_repackaged` 的 `split_files/diffusion_models/wan2.1_i2v_480p_14B_fp8_scaled.safetensors`；model_patch / VAE / wav2vec2 / lightx2v LoRA 来自 hf-mirror Kijai 仓库（WanVideo_comfy、wav2vec2_safetensors）；umt5 来自 hf-mirror `Comfy-Org/Wan_2.1_ComfyUI_repackaged`。
