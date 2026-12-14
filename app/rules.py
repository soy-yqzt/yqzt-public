"""收录与判定规则：数据库持久化 + 管理后台热更新。

- 收录规则：命中屏蔽来源（来源 / 链接 / 标题）或屏蔽关键词的检索结果不会建档；
- 判定规则：红 / 橙 / 黄阈值与保底分，保存后直接写入 grading 模块，无需重启服务。
"""
from __future__ import annotations

import copy
import re
from typing import Any

from . import config, grading
from .db import db, j, now_iso, pj

_SETTING_KEY = "rules.config"

_TERM_GROUP_ATTR = {
    "A": ("NEGATIVE_TERMS", "A_RANGES"),
    "B": ("ACTION_TERMS", "B_RANGES"),
    "C": ("SPREAD_TERMS", "C_RANGES"),
}
_DEFAULT_RANGES = {
    "A": copy.deepcopy(grading.A_RANGES),
    "B": copy.deepcopy(grading.B_RANGES),
    "C": copy.deepcopy(grading.C_RANGES),
}
_DEFAULT_BASE_SCORE = dict(grading.BASE_SCORE)
_DEFAULT_TERM_RULES: dict[str, dict[str, Any]] = {}
for _group, (_terms_attr, _ranges_attr) in _TERM_GROUP_ATTR.items():
    for _code, _terms in getattr(config, _terms_attr).items():
        _low, _high, _label = getattr(grading, _ranges_attr).get(_code, (0, 0, _code))
        _DEFAULT_TERM_RULES[_code] = {
            "group": _group,
            "label": _label,
            "terms": list(_terms),
            "score": int(_DEFAULT_BASE_SCORE.get(_code, _low)),
        }

_DEFAULT_BLOCKED_SOURCES = [
    "image.so.com",
    "_360图片",
    "360图片",
    "百度图片",
    "短视频大全",
    "高清在线观看",
    "视频大全",
    "图片大全",
    "so.com/link",
    "sogou.com/link",
    "baidu.com/link",
]

_DEFAULTS: dict[str, Any] = {
    "thresholds": {"red": 70, "orange": 42, "yellow": 20},
    "floors": {
        "nationalHeat": 20,
        "seriousAllegation": 42,
        "officialAcademic": 42,
        "unclarifiedRumor": 20,
        "officialAction": 42,
    },
    "blockedSources": list(_DEFAULT_BLOCKED_SOURCES),
    "blockedKeywords": [],
    "terms": copy.deepcopy(_DEFAULT_TERM_RULES),
}

_ACTIVE: dict[str, Any] = copy.deepcopy(_DEFAULTS)


def defaults() -> dict[str, Any]:
    return copy.deepcopy(_DEFAULTS)


def _normalize_list(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = re.split(r"[\r\n,，;；]+", value)
    elif isinstance(value, list):
        raw = value
    else:
        raw = []
    result: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text[:100])
    return result


def _merge(raw: Any) -> dict[str, Any]:
    data = copy.deepcopy(_DEFAULTS)
    if not isinstance(raw, dict):
        return data
    thresholds = raw.get("thresholds") if isinstance(raw.get("thresholds"), dict) else {}
    for key in ("red", "orange", "yellow"):
        try:
            value = int(thresholds.get(key, data["thresholds"][key]))
        except (TypeError, ValueError):
            continue
        data["thresholds"][key] = value
    floors = raw.get("floors") if isinstance(raw.get("floors"), dict) else {}
    for key in data["floors"]:
        try:
            value = int(floors.get(key, data["floors"][key]))
        except (TypeError, ValueError):
            continue
        data["floors"][key] = value
    if "blockedSources" in raw:
        data["blockedSources"] = _normalize_list(raw.get("blockedSources"))
    if "blockedKeywords" in raw:
        data["blockedKeywords"] = _normalize_list(raw.get("blockedKeywords"))
    raw_terms = raw.get("terms") if isinstance(raw.get("terms"), dict) else {}
    for code, item in data["terms"].items():
        incoming = raw_terms.get(code)
        if not isinstance(incoming, dict):
            continue
        if "terms" in incoming:
            item["terms"] = _normalize_list(incoming.get("terms"))
        try:
            item["score"] = int(incoming.get("score", item["score"]))
        except (TypeError, ValueError):
            pass
    return data


def _validate(data: dict[str, Any]) -> dict[str, Any]:
    thresholds = data["thresholds"]
    yellow, orange, red = thresholds["yellow"], thresholds["orange"], thresholds["red"]
    if not (0 < yellow < orange < red <= 100):
        raise ValueError("判定阈值需满足 0 < 黄色 < 橙色 < 红色 ≤ 100")
    for key, value in data["floors"].items():
        if not (0 <= value <= 100):
            raise ValueError(f"保底分 {key} 需在 0-100 之间")
    for code, item in data["terms"].items():
        if not (-20 <= item["score"] <= 100):
            raise ValueError(f"判断词 {code} 的分值需在 -20-100 之间")
        if any(len(term) > 30 for term in item["terms"]):
            raise ValueError(f"判断词 {code} 存在过长关键词（单个不超过 30 字）")
    return data


def _stored_row() -> Any:
    with db() as conn:
        return conn.execute(
            "SELECT value, updated_at FROM app_settings WHERE key=?", (_SETTING_KEY,)
        ).fetchone()


def load() -> dict[str, Any]:
    try:
        row = _stored_row()
    except Exception:  # noqa: BLE001 - 数据库尚未就绪时回退默认规则
        return defaults()
    if not row:
        return defaults()
    return _merge(pj(row["value"], {}))


def _apply_terms(terms: dict[str, dict[str, Any]]) -> None:
    for code, item in terms.items():
        group = item.get("group")
        if group not in _TERM_GROUP_ATTR:
            continue
        terms_attr, ranges_attr = _TERM_GROUP_ATTR[group]
        getattr(config, terms_attr)[code] = list(item.get("terms") or [])
        score = int(item.get("score") or 0)
        grading.BASE_SCORE[code] = score
        default_low, default_high, label = _DEFAULT_RANGES[group].get(
            code, (0, 0, item.get("label") or code)
        )
        getattr(grading, ranges_attr)[code] = (
            min(default_low, score), max(default_high, score), label
        )


def apply() -> dict[str, Any]:
    """把数据库中的规则写入运行时（阈值 / 保底分 / 判断词库）。"""
    global _ACTIVE
    data = _validate(load())
    grading.THRESHOLDS.update(data["thresholds"])
    grading.FLOORS.update(data["floors"])
    _apply_terms(data["terms"])
    _ACTIVE = data
    return data


def public_config() -> dict[str, Any]:
    data = copy.deepcopy(_ACTIVE)
    data["defaults"] = defaults()
    data["termDefaults"] = copy.deepcopy(_DEFAULT_TERM_RULES)
    data["ruleVersion"] = grading.RULE_VERSION
    data["source"] = "default"
    data["updatedAt"] = None
    try:
        row = _stored_row()
    except Exception:  # noqa: BLE001
        row = None
    if row:
        data["source"] = "database"
        data["updatedAt"] = row["updated_at"]
    return data


def save_config(payload: dict[str, Any]) -> dict[str, Any]:
    data = _validate(_merge(payload))
    with db() as conn:
        conn.execute(
            """INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,?)
            ON CONFLICT(key) DO UPDATE SET
                value=excluded.value, updated_at=excluded.updated_at""",
            (_SETTING_KEY, j(data), now_iso()),
        )
    apply()
    return public_config()


def blocks(*texts: Any) -> bool:
    """命中任一屏蔽来源 / 关键词即返回 True。"""
    content = " ".join(str(text or "") for text in texts).lower()
    if not content.strip():
        return False
    tokens = list(_ACTIVE.get("blockedSources") or []) + list(_ACTIVE.get("blockedKeywords") or [])
    return any(token.lower() in content for token in tokens if token)


def is_blocked_doc(doc: dict[str, Any]) -> bool:
    return blocks(doc.get("source"), doc.get("url"), doc.get("title"))


def is_blocked_title(title: str, *extra: Any) -> bool:
    return blocks(title, *extra)
