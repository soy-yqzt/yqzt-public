"""AI 接入配置：数据库持久化 + 管理后台热更新。

优先级：数据库中的管理后台配置 > .env 环境变量。
保存后直接修改 config 模块属性，无需重启服务。
"""
from __future__ import annotations

import time
from typing import Any

from openai import AsyncOpenAI

from . import config
from .db import db, now_iso

_SETTING_PREFIX = "ai."
_FIELDS = ("mode", "provider_name", "base_url", "model", "api_key", "timeout", "max_events")
_VALID_MODES = {"rule", "api", "trae_agent"}

# 在首次加载时记录 .env 默认值，之后数据库配置覆盖它。
_ENV_DEFAULTS = {
    "mode": config.AI_MODE,
    "provider_name": config.AI_PROVIDER_NAME,
    "base_url": config.AI_BASE_URL,
    "model": config.AI_MODEL,
    "api_key": config.AI_API_KEY,
    "timeout": str(config.AI_TIMEOUT),
    "max_events": str(config.AI_MAX_EVENTS),
}


def _stored() -> dict[str, str]:
    with db() as conn:
        rows = conn.execute(
            "SELECT key, value FROM app_settings WHERE key LIKE ?", (_SETTING_PREFIX + "%",)
        ).fetchall()
    return {row["key"][len(_SETTING_PREFIX):]: row["value"] for row in rows}


def _merged() -> dict[str, str]:
    merged = dict(_ENV_DEFAULTS)
    merged.update({k: v for k, v in _stored().items() if k in merged})
    return merged


def _mask(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 4:
        return "*" * len(key)
    return "****" + key[-4:]


def apply() -> None:
    """把当前生效配置写入 config 模块，供 ai/services 实时读取。"""
    data = _merged()
    mode = (data.get("mode") or "").strip().lower()
    if mode not in _VALID_MODES:
        mode = "rule"
    config.AI_MODE = mode
    config.AI_PROVIDER_NAME = (data.get("provider_name") or "").strip() or "OpenAI-compatible"
    config.AI_BASE_URL = (
        (data.get("base_url") or "").strip().rstrip("/") or "https://api.openai.com/v1"
    )
    config.AI_MODEL = (data.get("model") or "").strip() or "gpt-4o-mini"
    config.AI_API_KEY = (data.get("api_key") or "").strip()
    try:
        config.AI_TIMEOUT = max(5.0, min(180.0, float(data.get("timeout") or 45)))
    except ValueError:
        config.AI_TIMEOUT = 45.0
    try:
        config.AI_MAX_EVENTS = max(1, min(24, int(data.get("max_events") or 24)))
    except ValueError:
        config.AI_MAX_EVENTS = 24
    config.AI_ENABLED = mode in {"api", "trae_agent"}


def public_settings() -> dict[str, Any]:
    data = _merged()
    mode = (data.get("mode") or "rule").strip().lower()
    if mode not in _VALID_MODES:
        mode = "rule"
    key = (data.get("api_key") or "").strip()
    return {
        "mode": mode,
        "provider_name": data.get("provider_name") or "",
        "base_url": data.get("base_url") or "",
        "model": data.get("model") or "",
        "timeout": float(data.get("timeout") or 45),
        "max_events": int(data.get("max_events") or 24),
        "has_api_key": bool(key),
        "api_key_masked": _mask(key),
        "enabled": mode in {"api", "trae_agent"},
        "source": "database" if _stored() else "env",
    }


def save_settings(payload: dict[str, Any]) -> dict[str, Any]:
    mode = str(payload.get("mode") or "").strip().lower()
    if mode not in _VALID_MODES:
        raise ValueError("AI 模式仅支持 rule / api / trae_agent")

    merged = _merged()
    provider_name = str(payload.get("provider_name") or "").strip()
    base_url = str(payload.get("base_url") or "").strip().rstrip("/")
    model = str(payload.get("model") or "").strip()
    timeout = payload.get("timeout")
    max_events = payload.get("max_events")

    if mode == "api":
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("API 直连模式需要填写有效的 Base URL")
        if not model:
            raise ValueError("API 直连模式需要填写模型名称")

    if payload.get("clear_api_key"):
        api_key = ""
    elif str(payload.get("api_key") or "").strip():
        api_key = str(payload["api_key"]).strip()
    else:
        stored = _stored()
        api_key = stored["api_key"] if "api_key" in stored else merged.get("api_key", "")

    if mode == "api" and not api_key:
        raise ValueError("API 直连模式需要填写 API Key")

    updates = {
        "mode": mode,
        "provider_name": provider_name or merged.get("provider_name", ""),
        "base_url": base_url or merged.get("base_url", ""),
        "model": model or merged.get("model", ""),
        "api_key": api_key,
        "timeout": str(max(5.0, min(180.0, float(timeout if timeout is not None else merged.get("timeout", 45))))),
        "max_events": str(max(1, min(24, int(max_events if max_events is not None else merged.get("max_events", 24))))),
    }
    with db() as conn:
        for key, value in updates.items():
            conn.execute(
                """INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (_SETTING_PREFIX + key, value, now_iso()),
            )
    apply()
    return public_settings()


async def test_connection(
    *,
    base_url: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    """用当前或表单中的参数发起一次最小聊天请求，验证连通性。"""
    data = _merged()
    target_url = (base_url or data.get("base_url") or "").strip().rstrip("/")
    target_model = (model or data.get("model") or "").strip()
    target_key = (api_key or data.get("api_key") or "").strip()
    if not target_key:
        return {"ok": False, "error": "未配置 API Key"}
    if not target_url.startswith(("http://", "https://")):
        return {"ok": False, "error": "Base URL 无效"}
    if not target_model:
        return {"ok": False, "error": "未填写模型名称"}

    timeout = float(max(5.0, min(60.0, config.AI_TIMEOUT)))
    started = time.monotonic()
    client = AsyncOpenAI(
        api_key=target_key,
        base_url=target_url,
        timeout=timeout,
        max_retries=0,
    )
    try:
        response = await client.chat.completions.create(
            model=target_model,
            messages=[{"role": "user", "content": "只回复 OK"}],
            temperature=0,
            max_tokens=8,
        )
        reply = (response.choices[0].message.content or "").strip()[:80]
        return {
            "ok": True,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "model": target_model,
            "base_url": target_url,
            "reply": reply,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "model": target_model,
            "base_url": target_url,
            "error": f"{type(exc).__name__}: {exc}",
        }
