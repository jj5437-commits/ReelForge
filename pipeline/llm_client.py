"""OpenAI 兼容 /chat/completions 客户端（urllib，零依赖）。

适配 DeepSeek、火山方舟豆包等 OpenAI 兼容接口：改 config.json 里
llm.base_url / llm.model 即可。API Key 只进请求头，绝不打印、不进
异常信息。
"""

import json
import time
import urllib.error
import urllib.request

MAX_ATTEMPTS = 3          # 网络错误/429/5xx 最多尝试次数（含首次）
_BACKOFF_BASE = 1.0       # 指数退避基数（秒）：1, 2, 4...


class LLMError(Exception):
    """大模型调用失败。message 面向用户，可直接展示。"""


def _llm_cfg(config):
    """接受完整 config 或 llm 子 dict，统一返回 llm 子 dict。"""
    if not isinstance(config, dict):
        return {}
    inner = config.get("llm")
    return inner if isinstance(inner, dict) else config


class LLMClient:
    def __init__(self, config):
        cfg = _llm_cfg(config)
        self.base_url = str(cfg.get("base_url") or "https://api.deepseek.com/v1").rstrip("/")
        self.api_key = str(cfg.get("api_key") or "")
        self.model = str(cfg.get("model") or "deepseek-chat")
        self.temperature = cfg.get("temperature", 0.7)
        self.timeout = cfg.get("timeout", 120)
        # response_format json_object 开关；个别兼容接口不支持时在 config 关掉
        self.json_mode = cfg.get("json_mode", True) is not False

    def chat(self, messages, json_mode=None):
        """发一轮对话，返回助手回复文本。失败抛 LLMError。"""
        if not self.api_key:
            raise LLMError(
                "还没有填 API Key：请打开 config.json，把 llm.api_key 填上"
                "（DeepSeek/火山方舟控制台申请），或改用界面里的"
                "「手动粘贴分镜 JSON」入口。")
        use_json = self.json_mode if json_mode is None else bool(json_mode)
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if use_json:
            payload["response_format"] = {"type": "json_object"}
        try:
            return self._post_with_retry(payload)
        except LLMError as exc:
            # 个别兼容接口不认 response_format（400）：去掉后重试一次
            if use_json and getattr(exc, "status", None) == 400:
                payload.pop("response_format", None)
                return self._post_with_retry(payload)
            raise

    def chat_raw(self, messages, tools=None, model=None):
        """带工具调用/多模态内容的对话，返回完整 assistant message dict。

        agent 调度（pipeline.agent）用：messages 可含 image_url 内容块，
        tools 为 OpenAI 风格函数定义列表。失败抛 LLMError。
        """
        if not self.api_key:
            raise LLMError(
                "还没有填 API Key：请打开 config.json，把 llm.api_key 填上"
                "（DeepSeek/火山方舟控制台申请）。")
        payload = {
            "model": model or self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        raw = self._post_with_retry(payload, raw=True)
        try:
            message = json.loads(raw)["choices"][0]["message"]
        except Exception:
            raise LLMError(
                f"大模型返回格式无法解析（不是标准 chat/completions 响应）："
                f"{raw[:200]}") from None
        if not isinstance(message, dict):
            raise LLMError("大模型返回格式无法解析（message 不是对象）。")
        return message

    # ------------------------------------------------------------------
    def _post_with_retry(self, payload, raw=False):
        url = self.base_url + "/chat/completions"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_err = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            req = urllib.request.Request(
                url, data=body, method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + self.api_key,
                })
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    text = resp.read().decode("utf-8", errors="replace")
                return text if raw else self._extract_content(text)
            except urllib.error.HTTPError as exc:
                detail = self._http_detail(exc)
                if exc.code == 401:
                    raise LLMError(
                        "API Key 无效或未授权（401）：请检查 config.json 里 "
                        "llm.api_key 是否填对、账户是否有余额。" + detail) from None
                if exc.code == 403:
                    raise LLMError(
                        "接口拒绝访问（403）：可能是 Key 权限不足或模型未开通，"
                        "请检查 config.json 的 llm.model 与账户权限。" + detail) from None
                if exc.code == 404:
                    raise LLMError(
                        "接口地址或模型不存在（404）：请检查 config.json 的 "
                        "llm.base_url 与 llm.model。" + detail) from None
                err = LLMError(f"大模型接口返回 HTTP {exc.code}。{detail}")
                err.status = exc.code
                if exc.code not in (408, 429) and exc.code < 500:
                    raise err from None
                last_err = err  # 408/429/5xx 可重试
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                last_err = LLMError(
                    f"连不上大模型接口（{self.base_url}）：{reason}。"
                    "请检查网络，或 config.json 里 llm.base_url 是否正确。")
            if attempt < MAX_ATTEMPTS:
                time.sleep(_BACKOFF_BASE * (2 ** (attempt - 1)))
        raise LLMError(
            f"大模型调用失败，已重试 {MAX_ATTEMPTS} 次。最后错误：{last_err}")

    @staticmethod
    def _http_detail(exc):
        try:
            text = exc.read().decode("utf-8", errors="replace").strip()
        except Exception:
            return ""
        if not text:
            return ""
        # 尝试取 OpenAI 风格 error.message，取不到就截断原文
        try:
            msg = json.loads(text).get("error", {}).get("message", "")
            if msg:
                return f" 接口提示：{msg}"
        except Exception:
            pass
        return f" 接口返回：{text[:200]}"

    @staticmethod
    def _extract_content(raw):
        try:
            data = json.loads(raw)
            content = data["choices"][0]["message"]["content"]
        except Exception:
            raise LLMError(
                f"大模型返回格式无法解析（不是标准 chat/completions 响应）："
                f"{raw[:200]}") from None
        if not isinstance(content, str) or not content.strip():
            raise LLMError("大模型返回了空内容，请重试。")
        return content
