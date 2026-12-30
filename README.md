# ReelForge · 短剧工坊

一套在自己电脑上跑的 AI 短剧生成程序：输入一句话梗概，大模型扩写成结构化分镜表，你审改确认后，程序逐镜生成画面、加字幕水印、合成成片。画面生成全部在本地显卡上跑，不花云端生成额度；只有剧本扩写需要云端大模型 API（DeepSeek / 火山方舟豆包等 OpenAI 兼容接口，用你自己的 Key）。

## 全流程截图

**① 输入一句话梗概**：填项目名、梗概、角色形象锁定词，点「生成分镜」，大模型扩写成结构化分镜表。

![输入梗概](screenshots/01-home.png)

**② 审改分镜表**：逐镜可改画面描述、台词、字幕、首尾帧；模型按镜头类型自动分配（对白镜走 InfiniteTalk，空镜/远景走 H3），也能手动改。审好点「一键生成」。

![分镜审改](screenshots/02-storyboard.png)

**③ 生成进度**：逐镜生成、超分、合成，进度实时显示；逐镜写盘，关机重跑断点续跑。

![生成进度](screenshots/03-progress.png)

**④ 成片画面**：真机小样《橘座的早晨》成片抽帧——对白镜口型同步、字幕避人、右上角水印。

![成片画面](screenshots/04-output.jpg)

**⑤ 大模型设置**：写分镜和 AI 导演托管共用，网页里填 Key 保存即生效；看图审核模型填多模态模型。

![大模型设置](screenshots/05-llm-settings.png)

**⑥ 配音设置**：默认豆包语音，填 AppID/Token 保存，有试听；没填自动回退免费 Edge TTS。

![配音设置](screenshots/06-tts-settings.png)

## 它怎么分工

程序按镜头类型自动分配本地模型，不用逐镜手动选：

| 模型 | 干什么 |
|---|---|
| FLUX 3 Image Klein（GGUF Q6_K） | 拿角色定妆照当参考图锁脸出关键帧，换场景换服装脸不变 |
| MiniMax H3 triprism | 空镜、背影、远景、舞蹈走秀、转场等不开口的镜头（首尾帧生成） |
| InfiniteTalk（美图，底座 Wan2.1 I2V 480p） | 人物演唱/对白近景，音频驱动整头整身，台词一字不差 |
| SeedVR2 3B | 超分修复：480p 镜头放大到 720p、糊脸修复 |

合成环节用 ffmpeg：字幕自动避开人物、水印文字可自设（留空则无水印）、黑帧/静音/扭曲自动质检。逐镜写盘、断点续跑，中途关机重跑会接着上次的进度。GPU 串行调度并带温度门，生成时自动盯显卡温度。

## 硬件要求

- Windows 10/11（64 位）
- NVIDIA 显卡，**显存 ≥ 12GB**（如 RTX 3060 12GB；安装器会用 nvidia-smi 检查，不足直接退出）
- 磁盘预留 **≥ 120GB**：首次自动下载 16 个模型约 88GB，加上 Python/PyTorch 环境约 8–12GB。默认装到 `E:\ShortDramaAI`（可改，尽量别装 C 盘）
- 内存建议 ≥ 32GB
- Python 3.10+ 和 Git：没有的话安装器尝试用 winget 自动装

生成速度参考（RTX 3060 12GB 实测）：H3 一镜 832×480 约 100 秒（端到端约 4 分半）；InfiniteTalk 对白镜最慢，约 27 分钟/10 秒镜，开口镜别贪多。

## 一键安装

1. 下载本仓库（Code → Download ZIP，或 Release 里的安装包 zip），解压到任意目录（路径尽量纯英文，如 `D:\ShortDrama`）。
2. 双击 `install.bat`。它依次做：查显卡/磁盘/Python/Git → 装 ffmpeg（缺了自动下）→ 克隆 ComfyUI 建 venv 装 PyTorch → 装自定义节点 → 按 `models.json` 逐个下载 16 个模型（断点续传，中途关窗口没关系，重新双击接着下）→ 生成 `config.json` → 自检。
   - 改安装盘：`install.bat -InstallDir D:\ShortDramaAI`
   - 只看计划不下载：`install.bat -DryRun`
   - 只装程序不下模型：`install.bat -SkipModels`
   - 电脑上已有 ComfyUI 和模型：`install.bat -UseExisting E:\ComfyUI`，已有的模型按字节数精确识别、直接跳过，只补缺的。
3. 看到 `Install OK` 后，打开 `config.json` 在 `llm` 一段填你的 API Key（DeepSeek 默认；火山方舟把 `base_url`/`model` 换成方舟的接入点，详见 [说明.md](说明.md)）。
4. 双击 `start.bat`，浏览器自动打开 `http://127.0.0.1:8765`。

### 国内网络下载源

首次安装默认走国内可达的源，不需要代理：模型权重走 hf-mirror.com，PyTorch/PyPI 走阿里云镜像，ComfyUI 与插件 GitHub 直连失败自动切 gh-proxy 代理。任一下载中断，重跑 `install.bat` 会断点续传、已下好的自动跳过。

## 使用流程

1. **输入梗概**：网页里写一句话梗概（也可以按 `templates/project/` 模板自己写分镜表）。
2. **审分镜**：逐镜看台词、哪镜开口哪镜空镜、字幕别压人脸。分镜 JSON 不合格时程序会自动让大模型重写（次数可在 config 里设）。审好再生成——对白镜一镜约 27 分钟，审错了重跑很贵。
3. **生成**：逐镜生成、超分、字幕水印、合成成片，质检不过会报出来。成片逐镜抽查动作与台词对位、没说话的嘴是否闭合、人脸是否糊。

走路镜头有专门的防扭曲规则：分镜规范要求走路镜侧面平行移动、首尾帧同景别，H3 提示词锁身体比例，质检环节加扭曲检查。

## 目录结构

```
install.bat / install.ps1   安装器
start.bat                   启动器（ComfyUI 8188 / InfiniteTalk 8189 / 网页界面 8765）
models.json                 模型与节点清单（下载地址、大小、校验字节数）
config.example.json         配置模板（安装后生成 config.json，含你的 API Key，别外发）
pipeline/                   程序本体（分镜生成、调度、合成、质检、网页界面）
workflows/                  ComfyUI 工作流模板（每个附 .notes.md 说明）
templates/project/          新项目模板
projects/                   你的每一集短剧放这里
tests/                      自动化测试：python -m unittest discover -s tests
说明.md                     详细使用说明与常见问题
```

## 已知限制

- 全新电脑首次安装要下约 88GB 模型，网速决定耗时；已有 ComfyUI 环境可用 `-UseExisting` 跳过大部分下载。
- InfiniteTalk 只装单人版 patch；双人同镜对白需 multi 版，未纳入默认下载。
- 8188 与 8189 两个 ComfyUI 实例不能同时吃满显存，调度器串行跑、切换时自动卸载上一个的模型。
- 剧本扩写质量取决于所选 API 模型；分镜审改这一步不能省。

## 许可

本仓库代码以 [MIT](LICENSE) 许可发布。模型权重不在仓库内、安装时从各自来源下载，许可归各自权利方：FLUX Klein 为 FLUX Kommunity License（非商业；年收入 500 万美元以下合格用户可商用输出，有过滤要求），MiniMax H3 为其 Community License，InfiniteTalk / Wan2.1 / SeedVR2 / Qwen3-VL 为 Apache-2.0，ComfyUI 与各自定义节点为各自的开源许可。商用（卖片、接单）前请逐个核对模型许可，详见 [说明.md](说明.md) 的「模型许可提醒」。

## 配音

不用自己录。对白镜缺音频时程序自动配音，台词逐镜合成、按角色自动分配不同音色，合成的音频直接驱动口型。网页界面有「配音设置」卡片，填好保存即可，还有试听按钮：

- **豆包语音（默认）**：火山引擎语音合成，填 AppID + Access Token（控制台 → 语音技术 → 语音合成 → 服务接口认证信息），音色如灿灿、温暖阿虎、爽快思思按角色轮换，角色表 `voice` 填 voice_type 可指定。
- **Edge TTS**：微软免费配音，无需凭证；豆包凭证没填时也自动回退它，不耽误生成。
- **OpenAI 兼容 API**：填 Base URL + Key + 模型，接 OpenAI、硅基流动 CosyVoice2 等。

自己录的音频放 `assets/<镜号>_audio.wav` 永远优先，程序不会覆盖；配音设置里可关自动配音。

## AI 导演托管（全程自动）

网页上点「🤖 AI 导演托管」，大模型 API 像真人导演一样全程调度：写分镜 → 自审分镜 → 逐阶段生成 → 看抽帧审核（多模态模型看图：脸清不清晰、身体扭没扭、嘴乱没乱动、字幕挡没挡人）→ 不合格的镜写修改要求重跑（单镜最多 2 轮）→ 合成 → 机器质检 → 成片终审 → 汇报。日志在界面实时滚动，也写在项目 `agent_log.jsonl`。

配置在 `config.json` 的 `agent` 一段（缺省复用 `llm` 的 Key/地址）：`model` 调度模型需支持工具调用（豆包/DeepSeek 均可）；`vision_model` 看图审核需多模态模型（如方舟 `doubao-seed-1.6-vision`），纯文本模型看不了图。`max_steps` 防死循环（默认 40）。命令行：`python -m pipeline.agent 项目目录 --logline "梗概"`。

## 更新记录

- **v1.7**（2026-12-30）：AI 导演托管——大模型 API 全程调度制作含审核（写分镜/自审/生成/看图审核/重跑不合格镜/合成终审），网页一键托管+日志。含 v1.6：配音设置图形界面、默认豆包语音（没填凭证回退免费 Edge TTS）。
- **v1.5**（2026-12-30）：自动配音——对白镜缺音频时逐镜 TTS 合成（默认 Edge TTS 免费无 Key，可切 OpenAI 兼容 API），按角色分音色，自供音频优先不覆盖。界面标题改 ReelForge · 短剧工坊，README 配全流程截图。
- **v1.4**（2026-12-30）：走路镜头防扭曲三处修复——H3 提示词锁身体比例同景别、分镜规范走路镜侧面平行移动首尾同景别、质检加扭曲检查。
- **v1.3**：台式机真机全链验证通过（FLUX 锁脸 / InfiniteTalk 对白 / H3 / SeedVR2 超分 / 合成字幕水印 / 质检），修复真机抓出的 8 个问题。
- **v1.2**：下载源国内优先，失败自动切换。
- **v1.1**：水印内容可自设（界面可改可保存，留空无水印）。
- **v1.0**：首版，一句话梗概→分镜→一键生成，一键安装包。
