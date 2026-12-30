"""ComfyUI HTTP 客户端（美图 InfiniteTalk 同协议、不同 base_url）。

只用标准库 urllib。端点：/upload/image、/prompt、/history/<id>、/view。
连不上时报清晰错误，提示检查 8188（ComfyUI）/ 8189（美图）服务。
"""
from __future__ import annotations

import copy
import json
import mimetypes
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

_PLACEHOLDER = re.compile(r"\{\{([A-Z_]+)\}\}")


class ComfyError(RuntimeError):
    pass


def fill_workflow(template, values: dict):
    """占位符替换：纯占位符字符串 "{{SEED}}" 按 values 目标类型原样替换
    （int/float/bool 不转字符串）；嵌在长字符串里则做文本替换。
    未提供的占位符保持原样（由调用方/服务端报错暴露，不静默吞）。
    """
    if isinstance(template, dict):
        return {k: fill_workflow(v, values) for k, v in template.items()}
    if isinstance(template, list):
        return [fill_workflow(v, values) for v in template]
    if isinstance(template, str):
        m = _PLACEHOLDER.fullmatch(template.strip())
        if m and m.group(1) in values:
            return copy.deepcopy(values[m.group(1)])
        def _sub(mm: re.Match) -> str:
            return str(values[mm.group(1)]) if mm.group(1) in values else mm.group(0)
        return _PLACEHOLDER.sub(_sub, template)
    return template


class ComfyClient:
    def __init__(self, base_url: str, *, label: str = "ComfyUI",
                 http_timeout: float = 60):
        self.base_url = str(base_url).rstrip("/")
        self.label = label
        self.http_timeout = http_timeout

    # ---------- 内部 ----------
    def _conn_hint(self) -> str:
        port = urllib.parse.urlparse(self.base_url).port
        svc = {8188: "ComfyUI（8188）", 8189: "美图 InfiniteTalk（8189）"}.get(
            port, f"{self.label}（{self.base_url}）")
        return (f"连不上 {svc}：{self.base_url}。请检查台式机上该服务是否已启动、"
                f"端口是否正确、SSH/Tailscale 隧道是否通。")

    def _request(self, method: str, path: str, *, data: bytes | None = None,
                 headers: dict | None = None) -> bytes:
        # ComfyUI 在本机/局域网：绕过环境代理直连；路径做百分号编码防中文文件名
        safe_path = urllib.parse.quote(path, safe="/?=&%")
        req = urllib.request.Request(self.base_url + safe_path, data=data,
                                     method=method, headers=headers or {})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=self.http_timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:500]
            raise ComfyError(
                f"{self.label} {method} {path} 返回 HTTP {exc.code}：{body}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise ComfyError(f"{self._conn_hint()}（原始错误：{exc}）") from exc

    def _json(self, method: str, path: str, payload: dict | None = None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        raw = self._request(method, path, data=data, headers=headers)
        try:
            return json.loads(raw.decode("utf-8-sig")) if raw else {}
        except json.JSONDecodeError as exc:
            raise ComfyError(f"{self.label} {path} 返回非 JSON：{raw[:200]!r}") from exc

    # ---------- 上传 ----------
    def _upload(self, file_path: str | Path, subfolder: str = "") -> str:
        """multipart 上传到 /upload/image（图片与音频同走此端点），返回服务端文件名。"""
        path = Path(file_path)
        if not path.is_file():
            raise ComfyError(f"待上传文件不存在：{path}")
        boundary = "----pipeline" + uuid.uuid4().hex
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        chunks = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; "
            f"filename=\"{path.name}\"\r\nContent-Type: {mime}\r\n\r\n".encode(),
            path.read_bytes(),
            f"\r\n--{boundary}\r\nContent-Disposition: form-data; "
            f"name=\"overwrite\"\r\n\r\ntrue\r\n".encode(),
        ]
        if subfolder:
            chunks.append(
                f"--{boundary}\r\nContent-Disposition: form-data; "
                f"name=\"subfolder\"\r\n\r\n{subfolder}\r\n".encode())
        chunks.append(f"--{boundary}--\r\n".encode())
        raw = self._request(
            "POST", "/upload/image", data=b"".join(chunks),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            info = json.loads(raw.decode("utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise ComfyError(f"{self.label} 上传返回非 JSON：{raw[:200]!r}") from exc
        name = info.get("name") or path.name
        sub = info.get("subfolder") or subfolder
        return f"{sub}/{name}" if sub else name

    def upload_image(self, file_path: str | Path) -> str:
        return self._upload(file_path)

    def upload_audio(self, file_path: str | Path) -> str:
        return self._upload(file_path)

    # ---------- 提交 / 等待 / 下载 ----------
    def submit(self, workflow: dict, client_id: str | None = None) -> str:
        payload = {"prompt": workflow, "client_id": client_id or uuid.uuid4().hex}
        resp = self._json("POST", "/prompt", payload)
        if resp.get("node_errors"):
            raise ComfyError(f"{self.label} 工作流节点校验失败："
                             f"{json.dumps(resp['node_errors'], ensure_ascii=False)[:800]}")
        prompt_id = resp.get("prompt_id")
        if not prompt_id:
            raise ComfyError(f"{self.label} /prompt 未返回 prompt_id：{resp}")
        return str(prompt_id)

    def wait_done(self, prompt_id: str, timeout_sec: float = 1800,
                  poll_sec: float = 3, *, _sleep=time.sleep) -> dict:
        """轮询 /history/<id>，完成返回该条 history；执行报错/超时抛 ComfyError。"""
        waited = 0.0
        while True:
            hist = self._json("GET", f"/history/{urllib.parse.quote(prompt_id)}")
            entry = hist.get(prompt_id) if isinstance(hist, dict) else None
            if entry:
                status = entry.get("status") or {}
                if status.get("status_str") == "error" or status.get("completed") is False \
                        and status.get("messages"):
                    msgs = json.dumps(status.get("messages"), ensure_ascii=False)[:800]
                    # completed=False 且已有 messages 可能是执行中；只认明确 error
                    if status.get("status_str") == "error":
                        raise ComfyError(f"{self.label} 任务 {prompt_id} 执行失败：{msgs}")
                if status.get("completed") or entry.get("outputs"):
                    return entry
            if waited >= timeout_sec:
                raise ComfyError(
                    f"{self.label} 任务 {prompt_id} 等待超时（{timeout_sec:.0f}s），"
                    f"可稍后到 {self.base_url} 查看队列")
            _sleep(poll_sec)
            waited += poll_sec

    def download_outputs(self, history_entry: dict, dest_dir: str | Path,
                         prefix: str = "") -> list[Path]:
        """按 history.outputs 里的 images/gifs/videos 逐个 /view 下载。"""
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        outputs = (history_entry or {}).get("outputs") or {}
        for node_out in outputs.values():
            if not isinstance(node_out, dict):
                continue
            for kind in ("images", "gifs", "videos"):
                for item in node_out.get(kind) or []:
                    if not isinstance(item, dict) or not item.get("filename"):
                        continue
                    if item.get("type") == "temp":
                        continue
                    qs = urllib.parse.urlencode({
                        "filename": item["filename"],
                        "subfolder": item.get("subfolder", ""),
                        "type": item.get("type", "output"),
                    })
                    raw = self._request("GET", f"/view?{qs}")
                    name = Path(item["filename"]).name
                    if prefix:
                        name = prefix + Path(name).suffix
                    target = dest / name
                    if target in saved:  # 同节点多产物防覆盖
                        target = dest / f"{target.stem}_{len(saved)}{target.suffix}"
                    target.write_bytes(raw)
                    saved.append(target)
        if not saved:
            raise ComfyError(f"{self.label} 任务完成但 history 里没有可下载产物"
                             f"（outputs={json.dumps(outputs)[:300]}）")
        return saved

    def free_memory(self) -> None:
        """卸载模型释放显存（8188/8189两实例串行切换，12GB装不下同时驻留）。
        尽力而为：失败不抛错。注意：不要对正在跑别人任务的实例调用。"""
        try:
            self._json("POST", "/free",
                       {"unload_models": True, "free_memory": True})
        except Exception:
            pass

    def run_workflow(self, workflow: dict, dest_dir: str | Path, prefix: str = "",
                     timeout_sec: float = 1800, poll_sec: float = 3) -> list[Path]:
        prompt_id = self.submit(workflow)
        entry = self.wait_done(prompt_id, timeout_sec, poll_sec)
        return self.download_outputs(entry, dest_dir, prefix=prefix)
