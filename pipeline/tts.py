"""自动配音：分镜台词 → 逐镜音频（assets/<镜号>_audio.wav）。

三种来源（config.json 的 tts 一段，网页界面「配音设置」里可改）：
- provider="doubao"（默认）：豆包语音（火山引擎），填 appid + access_token。
  没填凭证时自动回退 Edge TTS，不耽误生成。
- provider="edge"：微软 Edge TTS，免费、无需 Key、需联网。
  需 pip 包 edge-tts（install.bat 会装）。中文音色如 zh-CN-XiaoxiaoNeural。
- provider="openai"：OpenAI 兼容的 /audio/speech 接口，自备 Key。
  适用于 OpenAI、硅基流动（CosyVoice2）等兼容服务，填 base_url/model/voice。

角色音色：characters[].voice 填音色 ID 就用它；留空则按角色顺序
从内置音色池自动分配，不同角色不同声音。voice 填 .wav 路径视为
参考音色说明（克隆类服务用），自动配音时忽略、走音色池。

已有 assets/<镜号>_audio.wav|mp3 时永不覆盖——用户自供音频优先。
tts.auto=false 时不自动合成，缺音频按旧行为报错。
"""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

EDGE_VOICES = [
    "zh-CN-XiaoxiaoNeural",   # 女声 温暖
    "zh-CN-YunxiNeural",      # 男声 年轻
    "zh-CN-XiaoyiNeural",     # 女声 活泼
    "zh-CN-YunjianNeural",    # 男声 沉稳
    "zh-CN-YunyangNeural",    # 男声 播音
    "zh-CN-XiaobeiNeural",    # 女声 辽宁口音
]
OPENAI_VOICES = ["alloy", "echo", "fable", "onyx", "nova", "shimmer"]
# 豆包语音大模型音色（voice_type）；控制台「音色详情」可查更多
DOUBAO_VOICES = [
    "zh_female_cancan_mars_bigtts",        # 灿灿 女声
    "zh_male_wennuanahu_moon_bigtts",      # 温暖阿虎 男声
    "zh_female_shuangkuaisisi_moon_bigtts",  # 爽快思思 女声
    "zh_male_yangguangqingnian_moon_bigtts",  # 阳光青年 男声
    "zh_female_wanqudashu_moon_bigtts",    # 湾区大叔
    "zh_male_M392_conversation_wvae_bigtts",  # 对话男声
]
DOUBAO_URL = "https://openspeech.bytedance.com/api/v1/tts"


class TTSError(RuntimeError):
    pass


def tts_config(config: dict) -> dict:
    cfg = dict(config.get("tts") or {})
    cfg.setdefault("provider", "doubao")
    cfg.setdefault("appid", "")
    cfg.setdefault("access_token", "")
    cfg.setdefault("cluster", "volcano_tts")
    cfg.setdefault("auto", True)
    cfg.setdefault("api_key", "")
    cfg.setdefault("base_url", "https://api.openai.com/v1")
    cfg.setdefault("model", "tts-1")
    cfg.setdefault("voice", "")
    cfg.setdefault("rate", "+0%")
    return cfg


def voice_for(data: dict, shot: dict, config: dict) -> str:
    """按说话角色选音色：角色 voice 是音色 ID 就用它，否则音色池轮分配。"""
    cfg = tts_config(config)
    pool = {"edge": EDGE_VOICES, "doubao": DOUBAO_VOICES}.get(
        cfg["provider"], OPENAI_VOICES)
    speaker = str(shot.get("speaker") or "").strip()
    chars = data.get("characters") or []
    for i, ch in enumerate(chars):
        if isinstance(ch, dict) and str(ch.get("name") or "").strip() == speaker:
            v = str(ch.get("voice") or "").strip()
            if v and not v.lower().endswith((".wav", ".mp3")):
                return v
            return pool[i % len(pool)]
    return cfg["voice"] or pool[0]


def _synth_edge(text: str, voice: str, rate: str, out_mp3: Path) -> None:
    try:
        import asyncio

        import edge_tts
    except ImportError as exc:
        raise TTSError(
            "自动配音需要 edge-tts 包：pip install edge-tts"
            "（或在 config.json 把 tts.provider 改成 openai 并填 Key）") from exc

    async def _run() -> None:
        comm = edge_tts.Communicate(text, voice, rate=rate)
        await comm.save(str(out_mp3))

    try:
        asyncio.run(_run())
    except Exception as exc:  # 网络/服务异常统一转成可读错误
        raise TTSError(f"Edge TTS 合成失败（需联网）：{exc}") from exc


def _synth_openai(text: str, voice: str, cfg: dict, out_mp3: Path) -> None:
    if not cfg["api_key"]:
        raise TTSError("tts.provider=openai 需要在 config.json 填 tts.api_key")
    url = cfg["base_url"].rstrip("/") + "/audio/speech"
    body = json.dumps({
        "model": cfg["model"], "input": text, "voice": voice,
        "response_format": "mp3",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {cfg['api_key']}",
    })
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            out_mp3.write_bytes(resp.read())
    except (urllib.error.URLError, OSError) as exc:
        raise TTSError(f"TTS API 调用失败（{url}）：{exc}") from exc


def _synth_doubao(text: str, voice: str, cfg: dict, out_mp3: Path) -> None:
    """豆包语音（火山引擎）HTTP 非流式接口，返回 base64 音频。"""
    import base64
    import uuid
    if not cfg["appid"] or not cfg["access_token"]:
        raise TTSError("豆包配音需要 appid 和 access_token："
                       "在网页「配音设置」里填（火山引擎控制台→语音技术→"
                       "语音合成→服务接口认证信息）")
    body = json.dumps({
        "app": {"appid": cfg["appid"], "token": cfg["access_token"],
                "cluster": cfg["cluster"] or "volcano_tts"},
        "user": {"uid": "reelforge"},
        "audio": {"voice_type": voice, "encoding": "mp3",
                  "speed_ratio": 1.0, "rate": 24000},
        "request": {"reqid": uuid.uuid4().hex, "text": text,
                    "operation": "query"},
    }).encode("utf-8")
    req = urllib.request.Request(DOUBAO_URL, data=body, headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer;{cfg['access_token']}",
    })
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise TTSError(f"豆包配音 API 调用失败：{exc}") from exc
    if data.get("code") != 3000 or not data.get("data"):
        raise TTSError(f"豆包配音失败（code={data.get('code')}）："
                       f"{data.get('message') or '无音频返回'}")
    out_mp3.write_bytes(base64.b64decode(data["data"]))


def synthesize(text: str, voice: str, config: dict, out_mp3: Path) -> Path:
    cfg = tts_config(config)
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    if cfg["provider"] == "openai":
        _synth_openai(text, voice, cfg, out_mp3)
    elif cfg["provider"] == "doubao":
        if cfg["appid"] and cfg["access_token"]:
            _synth_doubao(text, voice, cfg, out_mp3)
        else:
            print("[tts] 豆包凭证未填，回退 Edge TTS 免费配音"
                  "（网页「配音设置」填 appid/token 后自动用豆包）")
            idx = DOUBAO_VOICES.index(voice) if voice in DOUBAO_VOICES else 0
            _synth_edge(text, EDGE_VOICES[idx % len(EDGE_VOICES)],
                        cfg["rate"], out_mp3)
    else:
        _synth_edge(text, voice, cfg["rate"], out_mp3)
    if not out_mp3.is_file() or out_mp3.stat().st_size == 0:
        raise TTSError(f"TTS 合成结果为空：{out_mp3}")
    return out_mp3


def _to_wav(config: dict, mp3: Path) -> Path:
    """mp3 转 16k 单声道 wav（美图驱动更稳）；ffmpeg 不可用时保留 mp3。"""
    wav = mp3.with_suffix(".wav")
    ffmpeg = str(config.get("ffmpeg") or "ffmpeg")
    try:
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", str(mp3),
             "-ac", "1", "-ar", "16000", str(wav)],
            check=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return mp3
    if wav.is_file() and wav.stat().st_size > 0:
        mp3.unlink(missing_ok=True)
        return wav
    return mp3


def ensure_shot_audio(pdir: Path, data: dict, shot: dict,
                      config: dict) -> Path:
    """返回该镜音频路径：已有自供音频优先，缺了且允许时自动配音。"""
    sid = str(shot["id"])
    for ext in (".wav", ".mp3"):
        p = pdir / "assets" / f"{sid}_audio{ext}"
        if p.is_file():
            return p
    dialogue = str(shot.get("dialogue") or "").strip()
    cfg = tts_config(config)
    if not dialogue:
        raise TTSError(f"{sid} 是对白镜但台词为空，无法自动配音；"
                       f"请补台词或把音频放到 assets/{sid}_audio.wav")
    if not cfg["auto"]:
        raise TTSError(f"{sid} 缺音频 assets/{sid}_audio.wav，"
                       f"且 tts.auto=false 不自动配音")
    voice = voice_for(data, shot, config)
    print(f"[tts] {sid} 自动配音（{cfg['provider']} / {voice}）：{dialogue[:30]}")
    mp3 = synthesize(dialogue, voice, config,
                     pdir / "assets" / f"{sid}_audio.mp3")
    return _to_wav(config, mp3)
