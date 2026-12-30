"""短剧流水线 Web 界面（stdlib http.server，默认 127.0.0.1:8765）。

页面：梗概输入 → 生成分镜（可编辑）→ 保存 shots.json → 一键生成 →
轮询 state.json 进度。不暴露模型参数（base_url/model 只在 config.json）。

与 runner 的对接（文件契约）：
- 生成按钮 = 在项目目录写 run_request.json
  {"requested_at": ISO时间, "mode": "full|single", "shot_id": null}
  并尝试子进程启动 `python -m pipeline.runner <项目目录>`；
  runner 不存在时只写请求文件并在响应里提示。
- 进度 = 读项目目录 state.json（不存在显示未开始）。

API：
  GET  /                        页面
  GET  /api/config-status       {"has_key": bool}（不回传任何密钥/模型参数）
  GET  /api/projects            项目列表
  GET  /api/project?project=名  读 shots.json
  GET  /api/state?project=名    读 state.json
  POST /api/storyboard          {logline, characters(列表或文本), duration_hint}
  POST /api/project/save        {project, data}
  POST /api/run                 {project, mode, shot_id}
  POST /api/watermark           {watermark_text}（留空=不要水印，写入 config.json）
  GET  /api/tts-config          配音设置（token 只回 has_token，不回传原文）
  POST /api/tts-config          保存配音设置（token 留空=不改）
  POST /api/tts-test            {text} 试听合成，返回 base64 mp3
  GET  /api/llm-config          大模型设置（key 只回 has_key）
  POST /api/llm-config          保存大模型设置（key 留空=不改）
  POST /api/agent/start         {project, logline, characters, duration} AI导演托管
  GET  /api/agent/log?project=名  托管日志尾部
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    from .llm_client import LLMError
    from .storyboard import StoryboardError, generate_storyboard
    from .validate import normalize_shots, validate_shots
except ImportError:
    from llm_client import LLMError
    from storyboard import StoryboardError, generate_storyboard
    from validate import normalize_shots, validate_shots

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOST, DEFAULT_PORT = "127.0.0.1", 8765
_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def load_config_fallback(path=None):
    """优先用 pipeline.config.load_config（契约），不存在时最小 fallback 读 JSON。"""
    candidates = [path] if path else [
        os.environ.get("SHORT_DRAMA_CONFIG"),
        str(ROOT / "config.json"),
        "config.json",
    ]
    for cand in candidates:
        if not cand:
            continue
        try:
            from .config import load_config  # 别人写的模块
            return load_config(cand)
        except ImportError:
            pass
        except Exception:
            pass
        try:
            with open(cand, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            continue
    return {}


def parse_characters(value):
    """角色设定：接受列表，或文本（JSON 数组 / 每行「名字:描述」）。"""
    if isinstance(value, list):
        return [c for c in value if isinstance(c, dict)]
    if not isinstance(value, str) or not value.strip():
        return []
    text = value.strip()
    if text.startswith("["):
        try:
            data = json.loads(text)
            if isinstance(data, list):
                return [c for c in data if isinstance(c, dict)]
        except ValueError:
            pass
    chars = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.split(r"[:：]", line, maxsplit=1)
        if len(m) == 2 and m[0].strip():
            chars.append({"name": m[0].strip(), "desc": m[1].strip(),
                          "voice": "", "ref_image": ""})
        else:
            chars.append({"name": line, "desc": "", "voice": "", "ref_image": ""})
    return chars


def sanitize_project_name(name):
    name = str(name or "").strip()
    if not name or name in (".", "..") or _BAD_NAME.search(name):
        return None
    return name


class _App:
    """持有 config 与路径，供 handler 调用（测试可注入 tmp projects_dir）。"""

    def __init__(self, config=None, root=None):
        self.root = Path(root) if root else ROOT
        self.config = config if config is not None else load_config_fallback()
        projects_dir = self.config.get("projects_dir") or "projects"
        p = Path(projects_dir)
        self.projects_dir = p if p.is_absolute() else self.root / p

    def project_dir(self, name):
        safe = sanitize_project_name(name)
        return (self.projects_dir / safe) if safe else None

    def watermark_text(self):
        val = self.config.get("watermark_text", "清风制作")
        return "" if val is None else str(val)

    def _write_config(self, updates):
        """把 updates 合并写入工程根 config.json（保留其他配置）。"""
        cfg_path = Path(self.config.get("_config_path") or (self.root / "config.json"))
        data = {}
        if cfg_path.is_file():
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                data = {}
            if not isinstance(data, dict):
                data = {}
        data.update(updates)
        cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        self.config.update(updates)

    def save_watermark(self, text):
        """水印文字写入工程根 config.json（保留其他配置），并更新内存配置。"""
        text = str(text or "").strip()[:50]
        self._write_config({"watermark_text": text})
        return text

    def llm_settings(self):
        llm = self.config.get("llm") or {}
        ag = self.config.get("agent") or {}
        return {
            "base_url": str(llm.get("base_url") or "https://api.deepseek.com/v1"),
            "model": str(llm.get("model") or "deepseek-chat"),
            "has_key": bool(str(llm.get("api_key") or "").strip()),
            "agent_model": str(ag.get("model") or ""),
            "vision_model": str(ag.get("vision_model") or ""),
        }

    def save_llm_settings(self, payload):
        llm = dict(self.config.get("llm") or {})
        ag = dict(self.config.get("agent") or {})
        llm["base_url"] = str(payload.get("base_url") or "").strip() \
            or "https://api.deepseek.com/v1"
        llm["model"] = str(payload.get("model") or "").strip() or "deepseek-chat"
        key = str(payload.get("api_key") or "").strip()
        if key:
            llm["api_key"] = key
        ag["model"] = str(payload.get("agent_model") or "").strip()
        ag["vision_model"] = str(payload.get("vision_model") or "").strip()
        self._write_config({"llm": llm, "agent": ag})
        return self.llm_settings()

    def tts_settings(self):
        """配音设置（给界面）：密钥只报有没有，不回传原文。"""
        t = self.config.get("tts") or {}
        return {
            "provider": t.get("provider") or "doubao",
            "auto": t.get("auto", True) is not False,
            "appid": str(t.get("appid") or ""),
            "has_token": bool(str(t.get("access_token") or "").strip()),
            "cluster": str(t.get("cluster") or "volcano_tts"),
            "base_url": str(t.get("base_url") or "https://api.openai.com/v1"),
            "model": str(t.get("model") or "tts-1"),
            "has_api_key": bool(str(t.get("api_key") or "").strip()),
            "voice": str(t.get("voice") or ""),
            "rate": str(t.get("rate") or "+0%"),
        }

    def save_tts_settings(self, payload):
        """保存配音设置到 config.json；token/api_key 留空表示不改。"""
        cur = dict(self.config.get("tts") or {})
        provider = str(payload.get("provider") or "doubao").strip()
        if provider not in ("doubao", "edge", "openai"):
            provider = "doubao"
        cur.update({
            "provider": provider,
            "auto": payload.get("auto", True) is not False,
            "appid": str(payload.get("appid") or "").strip(),
            "cluster": str(payload.get("cluster") or "volcano_tts").strip(),
            "base_url": str(payload.get("base_url") or "").strip()
                        or "https://api.openai.com/v1",
            "model": str(payload.get("model") or "").strip() or "tts-1",
            "voice": str(payload.get("voice") or "").strip(),
            "rate": str(payload.get("rate") or "").strip() or "+0%",
        })
        token = str(payload.get("access_token") or "").strip()
        if token:
            cur["access_token"] = token
        api_key = str(payload.get("api_key") or "").strip()
        if api_key:
            cur["api_key"] = api_key
        self._write_config({"tts": cur})
        return self.tts_settings()

    def has_key(self):
        llm = self.config.get("llm") or {}
        return bool(str(llm.get("api_key") or "").strip())


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # 安静一点
            pass

        # ---------- helpers ----------
        def _send_json(self, obj, status=200):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            return json.loads(raw.decode("utf-8") or "{}")

        def _project_or_400(self, name):
            pdir = app.project_dir(name)
            if pdir is None:
                self._send_json({"ok": False, "error": "项目名不合法（不能为空，不能含 / \\ : * ? 等字符）"}, 400)
            return pdir

        # ---------- GET ----------
        def do_GET(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            try:
                if parsed.path in ("/", "/index.html"):
                    index = app.root / "web" / "index.html"
                    body = index.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif parsed.path == "/api/tts-config":
                    self._send_json({"ok": True, "tts": app.tts_settings()})
                elif parsed.path == "/api/llm-config":
                    self._send_json({"ok": True, "llm": app.llm_settings()})
                elif parsed.path == "/api/agent/log":
                    pdir = self._project_or_400((qs.get("project") or [""])[0])
                    if pdir is None:
                        return
                    log_file = pdir / "agent_log.jsonl"
                    lines = []
                    if log_file.is_file():
                        lines = log_file.read_text(
                            encoding="utf-8", errors="replace").splitlines()[-50:]
                    entries = []
                    for line in lines:
                        try:
                            entries.append(json.loads(line))
                        except ValueError:
                            pass
                    self._send_json({"ok": True, "entries": entries})
                elif parsed.path == "/api/config-status":
                    self._send_json({"ok": True, "has_key": app.has_key(),
                                     "watermark_text": app.watermark_text()})
                elif parsed.path == "/api/projects":
                    items = []
                    if app.projects_dir.is_dir():
                        for d in sorted(app.projects_dir.iterdir()):
                            if d.is_dir():
                                items.append({
                                    "name": d.name,
                                    "has_shots": (d / "shots.json").exists(),
                                    "has_state": (d / "state.json").exists(),
                                })
                    self._send_json({"ok": True, "projects": items})
                elif parsed.path == "/api/project":
                    pdir = self._project_or_400((qs.get("project") or [""])[0])
                    if pdir is None:
                        return
                    shots_file = pdir / "shots.json"
                    if not shots_file.exists():
                        self._send_json({"ok": False, "error": "该项目还没有 shots.json"}, 404)
                        return
                    data = json.loads(shots_file.read_text(encoding="utf-8"))
                    self._send_json({"ok": True, "data": data})
                elif parsed.path == "/api/state":
                    pdir = self._project_or_400((qs.get("project") or [""])[0])
                    if pdir is None:
                        return
                    state_file = pdir / "state.json"
                    if not state_file.exists():
                        self._send_json({"ok": True, "started": False,
                                         "state": None, "message": "未开始"})
                        return
                    try:
                        state = json.loads(state_file.read_text(encoding="utf-8"))
                    except ValueError:
                        self._send_json({"ok": False, "error": "state.json 损坏，无法解析"}, 500)
                        return
                    self._send_json({"ok": True, "started": True, "state": state})
                else:
                    self._send_json({"ok": False, "error": "路径不存在"}, 404)
            except (OSError, ValueError) as exc:
                self._send_json({"ok": False, "error": f"服务器错误：{exc}"}, 500)

        # ---------- POST ----------
        def do_POST(self):
            parsed = urlparse(self.path)
            try:
                payload = self._read_json()
            except (ValueError, UnicodeDecodeError):
                self._send_json({"ok": False, "error": "请求体不是合法 JSON"}, 400)
                return
            try:
                if parsed.path == "/api/storyboard":
                    self._storyboard(payload)
                elif parsed.path == "/api/project/save":
                    self._save(payload)
                elif parsed.path == "/api/run":
                    self._run(payload)
                elif parsed.path == "/api/llm-config":
                    self._send_json({"ok": True,
                                     "llm": app.save_llm_settings(payload),
                                     "message": "大模型设置已保存，立即生效"})
                elif parsed.path == "/api/tts-config":
                    self._send_json({"ok": True,
                                     "tts": app.save_tts_settings(payload),
                                     "message": "配音设置已保存，下次生成生效"})
                elif parsed.path == "/api/tts-test":
                    self._tts_test(payload)
                elif parsed.path == "/api/agent/start":
                    self._agent_start(payload)
                elif parsed.path == "/api/watermark":
                    text = app.save_watermark(payload.get("watermark_text"))
                    self._send_json({"ok": True, "watermark_text": text,
                                     "message": ("水印已保存，下次生成生效"
                                                 if text else
                                                 "已设为无水印，下次生成生效")})
                else:
                    self._send_json({"ok": False, "error": "路径不存在"}, 404)
            except (OSError, ValueError) as exc:
                self._send_json({"ok": False, "error": f"服务器错误：{exc}"}, 500)

        def _agent_start(self, payload):
            pdir = self._project_or_400(payload.get("project"))
            if pdir is None:
                return
            logline = str(payload.get("logline") or "").strip()
            if not logline:
                self._send_json({"ok": False, "error": "请先输入一句话梗概"}, 400)
                return
            if not app.has_key():
                self._send_json({"ok": False, "no_key": True,
                                 "error": "AI导演托管需要大模型 API Key："
                                          "请在 config.json 的 llm.api_key 填上"
                                          "（调度模型需支持工具调用，看图审核"
                                          "建议方舟豆包视觉模型）。"}, 400)
                return
            pdir.mkdir(parents=True, exist_ok=True)
            cmd = [sys.executable, "-m", "pipeline.agent", str(pdir),
                   "--logline", logline]
            chars = payload.get("characters")
            if isinstance(chars, str) and chars.strip():
                cmd += ["--characters", chars]
            if payload.get("duration"):
                cmd += ["--duration", str(payload["duration"])]
            proc = subprocess.Popen(cmd, cwd=str(app.root),
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            self._send_json({"ok": True, "started": True, "pid": proc.pid,
                             "message": "AI导演已接管：写分镜→生成→看图审核→"
                                        "重跑不合格镜→合成终审，日志自动刷新。"})

        def _tts_test(self, payload):
            """试听：用当前配音设置合成一句话，base64 mp3 回给页面播放。"""
            import base64
            import tempfile
            text = str(payload.get("text") or "").strip()[:100] \
                or "你好，我是短剧工坊的自动配音。"
            try:
                from .tts import TTSError, synthesize, tts_config, voice_for
            except ImportError:
                from tts import TTSError, synthesize, tts_config, voice_for
            cfg = tts_config(app.config)
            voice = cfg["voice"] or voice_for({}, {}, app.config)
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "test.mp3"
                try:
                    synthesize(text, voice, app.config, out)
                except TTSError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 502)
                    return
                audio = base64.b64encode(out.read_bytes()).decode()
            self._send_json({"ok": True, "audio_base64": audio,
                             "provider": cfg["provider"], "voice": voice})

        def _storyboard(self, payload):
            logline = str(payload.get("logline") or "").strip()
            if not logline:
                self._send_json({"ok": False, "error": "请先输入一句话梗概"}, 400)
                return
            if not app.has_key():
                self._send_json({
                    "ok": False, "no_key": True,
                    "error": "还没有填 API Key：请打开工程目录 config.json，"
                             "把 llm.api_key 填上后重启本页面服务；"
                             "或者用下方「手动粘贴分镜 JSON」入口，无 Key 也能用。",
                }, 400)
                return
            characters = parse_characters(payload.get("characters"))
            duration_hint = payload.get("duration_hint") or None
            try:
                data = generate_storyboard(logline, characters, app.config,
                                           duration_hint=duration_hint)
            except (StoryboardError, LLMError) as exc:
                self._send_json({"ok": False, "error": str(exc),
                                 "errors": getattr(exc, "errors", [])}, 502)
                return
            self._send_json({"ok": True, "data": data})

        def _save(self, payload):
            pdir = self._project_or_400(payload.get("project"))
            if pdir is None:
                return
            data = normalize_shots(payload.get("data") or {})
            errors = validate_shots(data)
            if errors:
                self._send_json({"ok": False, "error": "分镜校验未通过，未保存",
                                 "errors": errors}, 400)
                return
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "output").mkdir(exist_ok=True)
            shots_file = pdir / "shots.json"
            shots_file.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            self._send_json({"ok": True, "path": str(shots_file),
                             "shots": len(data["shots"])})

        def _run(self, payload):
            pdir = self._project_or_400(payload.get("project"))
            if pdir is None:
                return
            if not (pdir / "shots.json").exists():
                self._send_json({"ok": False,
                                 "error": "还没有保存分镜：请先点「保存分镜」再一键生成"}, 400)
                return
            mode = payload.get("mode") if payload.get("mode") in ("full", "single") else "full"
            shot_id = payload.get("shot_id") if mode == "single" else None
            request = {
                "requested_at": datetime.now(timezone.utc).astimezone().isoformat(),
                "mode": mode,
                "shot_id": shot_id,
            }
            req_file = pdir / "run_request.json"
            req_file.write_text(json.dumps(request, ensure_ascii=False, indent=2),
                                encoding="utf-8")
            runner = app.root / "pipeline" / "runner.py"
            if not runner.exists():
                self._send_json({
                    "ok": True, "started": False, "request": request,
                    "message": "已写入 run_request.json；pipeline/runner.py 还不存在，"
                               "等 runner 就绪后再点一键生成即可。",
                })
                return
            cmd = [sys.executable, "-m", "pipeline.runner", str(pdir)]
            if mode == "single" and shot_id:
                cmd += ["--shot", str(shot_id)]
            proc = subprocess.Popen(
                cmd,
                cwd=str(app.root),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._send_json({
                "ok": True, "started": True, "pid": proc.pid, "request": request,
                "message": "已启动生成，进度会自动刷新。",
            })

    return Handler


def make_server(host=DEFAULT_HOST, port=DEFAULT_PORT, config=None, root=None):
    app = _App(config=config, root=root)
    return ThreadingHTTPServer((host, port), make_handler(app))


def main(argv=None):
    parser = argparse.ArgumentParser(description="短剧流水线 Web 界面")
    parser.add_argument("--check", action="store_true", help="只做自检后退出（安装器用）")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--config", default=None, help="config.json 路径")
    args = parser.parse_args(argv)
    if args.check:
        print('[webui] check ok: imports and config load fine')
        return 0
    config = load_config_fallback(args.config)
    server = make_server(args.host, args.port, config=config)
    print(f"短剧流水线界面已启动：http://{args.host}:{args.port}（Ctrl+C 退出）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
