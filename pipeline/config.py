"""配置加载：config.json 深度合并默认值。

查找顺序：显式 path > 当前目录 config.json > 工程根（pipeline 包的上级）config.json。
找不到时用默认值并打印提示，不报错。
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

DEFAULTS: dict = {
    "llm": {},
    # 自动配音：doubao=豆包语音(默认,填appid/token,没填回退edge)；
    # edge=微软Edge TTS免费无Key；openai=OpenAI兼容/audio/speech自备Key
    "tts": {"provider": "doubao", "auto": True, "appid": "",
            "access_token": "", "cluster": "volcano_tts", "api_key": "",
            "base_url": "https://api.openai.com/v1", "model": "tts-1",
            "voice": "", "rate": "+0%"},
    # AI导演托管：model需支持工具调用，vision_model需多模态(看图审核)
    "agent": {"model": "", "vision_model": "", "max_steps": 40,
              "max_fix_rounds": 2},
    "comfy_url": "http://127.0.0.1:8188",
    "meitu_url": "http://127.0.0.1:8189",
    "projects_dir": "projects",
    "ffmpeg": "ffmpeg",
    "ffprobe": "ffprobe",
    "gpu_temp_limit_c": 85,
    "watermark_text": "清风制作",
    "output_width": 1280,
    "gen_width": 832,
    "gen_height": 480,
    "upscale_width": 1248,
    "upscale_height": 720,
    "output_height": 720,
    "fps": 25,
    "workflows_dir": "workflows",
    "font_file": "",
    # 可选扩展项（契约外，缺省即可）
    "font_name": "",            # ASS 字幕字体族名；空则按 font_file/系统探测
    "comfy_timeout_sec": 1800,  # 单镜 ComfyUI 等待超时
    "comfy_poll_sec": 3,
    "gpu_poll_sec": 15,
}


def project_root() -> Path:
    """工程根 = pipeline 包所在目录的上一级。"""
    return Path(__file__).resolve().parent.parent


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


def find_config(path: str | os.PathLike | None = None) -> Path | None:
    if path:
        p = Path(path)
        return p if p.is_file() else None
    for cand in (Path.cwd() / "config.json", project_root() / "config.json"):
        if cand.is_file():
            return cand
    return None


def load_config(path: str | os.PathLike | None = None, *, quiet: bool = False) -> dict:
    """返回合并后的配置 dict，并附带 _config_path / _root 两个内部字段。"""
    found = find_config(path)
    user: dict = {}
    if found is None:
        if not quiet:
            print("[config] 未找到 config.json，使用内置默认值"
                  "（可把 config.json 放到工程根或当前目录）")
    else:
        try:
            user = json.loads(found.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"config.json 读取/解析失败：{found}（{exc}）") from exc
        if not isinstance(user, dict):
            raise ValueError(f"config.json 顶层必须是对象：{found}")
    cfg = _deep_merge(DEFAULTS, user)
    cfg["_config_path"] = str(found) if found else ""
    cfg["_root"] = str(project_root())
    return cfg


def resolve_workflows_dir(config: dict) -> Path:
    """workflows_dir 相对路径依次按 当前目录 / 工程根 解析。"""
    raw = Path(str(config.get("workflows_dir") or "workflows"))
    if raw.is_absolute():
        return raw
    for base in (Path.cwd(), project_root()):
        if (base / raw).is_dir():
            return base / raw
    return project_root() / raw
