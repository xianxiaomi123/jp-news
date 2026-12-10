"""处理层的模型调用：OpenAI / DeepSeek / Anthropic，只用标准库。

为什么不用官方 SDK：这个脚本每天跑一次，装依赖反而增加坏掉的机会；
三种协议都只是 HTTPS + JSON，urllib 足够。
"""

from __future__ import annotations

import json
import os
import socket
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent

PROVIDERS = {
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "env": "OPENAI_API_KEY",
    },
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "env": "DEEPSEEK_API_KEY",
    },
    "anthropic": {
        "base_url": "https://api.anthropic.com",
        "model": "claude-sonnet-4-5",
        "env": "ANTHROPIC_API_KEY",
    },
}
# 任何 OpenAI 兼容网关（Moonshot、通义、本地 vLLM…）都可以走 openai 协议
ALIASES = {"openai-compatible": "openai", "custom": "openai", "moonshot": "openai", "qwen": "openai"}


class LLMError(RuntimeError):
    pass


class LLMConfig:
    def __init__(
        self,
        provider: str = "deepseek",
        model: str | None = None,
        api_key: str = "",
        base_url: str | None = None,
        temperature: float = 0.3,
        max_tokens: int = 4000,
        timeout: int = 180,
    ) -> None:
        self.provider = ALIASES.get(provider, provider)
        if self.provider not in PROVIDERS:
            raise LLMError(f"未知的 provider：{provider}（可选：{', '.join(PROVIDERS)}）")
        preset = PROVIDERS[self.provider]
        self.model = model or preset["model"]
        self.api_key = api_key
        self.base_url = (base_url or preset["base_url"]).rstrip("/")
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout

    def __repr__(self) -> str:
        return f"<LLMConfig {self.provider}/{self.model}>"


def clean_key(key: str | None) -> str:
    """挡掉明显不是 key 的值（比如被误填成文件名的「.webapp-settings.json」）。"""
    value = (key or "").strip()
    if not value:
        return ""
    if len(value) < 16 or len(value) > 300:
        return ""
    if any(ch.isspace() for ch in value) or value.endswith((".json", ".toml", ".txt")):
        return ""
    if value.startswith("."):
        return ""
    return value


def _web_settings() -> dict:
    """网页版「设置」里保存的值。命令行也用它当兜底，省得两边重复配一遍。"""
    try:
        data = json.loads((HERE / ".webapp-settings.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def load_config(path: str = "config.toml") -> LLMConfig:
    """优先级：环境变量 > config.toml > 网页版设置（.webapp-settings.json）> 内置默认值。"""
    file_cfg: dict = {}
    try:
        with open(path, "rb") as fh:
            file_cfg = tomllib.load(fh).get("llm", {}) or {}
    except FileNotFoundError:
        pass
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise LLMError(f"读取 {path} 失败：{exc}") from exc

    web = _web_settings()
    provider = os.getenv("JNEWS_PROVIDER") or file_cfg.get("provider") or web.get("provider") or "deepseek"
    provider = ALIASES.get(provider, provider)
    preset = PROVIDERS.get(provider, PROVIDERS["deepseek"])

    api_key = clean_key(
        os.getenv("JNEWS_API_KEY")
        or file_cfg.get("api_key")
        or os.getenv(preset["env"], "")
        or web.get("api_key", "")
    )
    return LLMConfig(
        provider=provider,
        model=os.getenv("JNEWS_MODEL") or file_cfg.get("model") or web.get("model") or None,
        api_key=api_key,
        base_url=os.getenv("JNEWS_BASE_URL") or file_cfg.get("base_url"),
        temperature=float(os.getenv("JNEWS_TEMPERATURE", file_cfg.get("temperature", 0.3))),
        max_tokens=int(os.getenv("JNEWS_MAX_TOKENS", file_cfg.get("max_tokens", 4000))),
        timeout=int(os.getenv("JNEWS_TIMEOUT", file_cfg.get("timeout", 180))),
    )


def _post(url: str, payload: dict, headers: dict, timeout: int, retries: int = 3) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        for k, v in headers.items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
            if exc.code in (408, 409, 429, 500, 502, 503, 504) and attempt < retries - 1:
                last = exc
                time.sleep(2 * (attempt + 1))
                continue
            raise LLMError(f"API 返回 HTTP {exc.code}：{detail}") from exc
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            last = exc
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
                continue
            raise LLMError(f"网络错误：{type(exc).__name__}: {exc}") from exc
    raise LLMError(f"重试后仍失败：{last}")


def complete(cfg: LLMConfig, system: str, user: str) -> str:
    if not cfg.api_key:
        raise LLMError(
            "没有找到 API key。请设置环境变量 "
            f"{PROVIDERS[cfg.provider]['env']}（或 JNEWS_API_KEY），或在 config.toml 里填写。"
        )
    if cfg.provider == "anthropic":
        data = _post(
            f"{cfg.base_url}/v1/messages",
            {
                "model": cfg.model,
                "max_tokens": cfg.max_tokens,
                "temperature": cfg.temperature,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            },
            {"x-api-key": cfg.api_key, "anthropic-version": "2023-06-01"},
            cfg.timeout,
        )
        parts = data.get("content") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        if not text.strip():
            raise LLMError(f"Anthropic 返回内容为空：{json.dumps(data, ensure_ascii=False)[:300]}")
        return text

    data = _post(
        f"{cfg.base_url}/chat/completions",
        {
            "model": cfg.model,
            "temperature": cfg.temperature,
            "max_tokens": cfg.max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        },
        {"Authorization": f"Bearer {cfg.api_key}"},
        cfg.timeout,
    )
    try:
        text = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"响应结构异常：{json.dumps(data, ensure_ascii=False)[:300]}") from exc
    if not text.strip():
        raise LLMError("模型返回内容为空")
    return text
