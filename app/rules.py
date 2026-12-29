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

# 高风险标记（劣迹）触发条件：后台可逐项开启 / 关闭。
DEFAULT_TAINTED = {
    "domesticCriminalJudgment": True,
    "domesticAdministrativePenalty": True,
    "officialMediaBoycottRemoval": True,
    "aiCandidateWithBasis": True,
}
TAINTED_LABELS = {
    "domesticCriminalJudgment": "境内司法判决有罪",
    "domesticAdministrativePenalty": "境内行政处罚（税务 / 公安 / 文旅等）",
    "officialMediaBoycottRemoval": "官媒点名 + 行业抵制 + 作品下架",
    "aiCandidateWithBasis": "AI 劣迹候选 + 可核实依据",
}

# 实体档案可呈现的标签：标签名、命中关键词、是否启用均可在后台调整。
_TAG_KEYS = {
    "税务": "tax",
    "司法": "justice",
    "私德": "moral",
    "政治敏感": "political",
    "封禁下架": "banned",
    "品牌解约": "brand",
    "学术不端": "academic",
    "不当言论": "speech",
    "澄清反证": "cleared",
    "体育": "sports",
    "节目/IP": "ip",
    "官方通报": "official",
}
_DEFAULT_TAG_RULES: list[dict[str, Any]] = [
    {
        "key": _TAG_KEYS.get(_label, _label),
        "label": _label,
        "keywords": list(_words),
        "enabled": True,
    }
    for _label, _words in config.TAG_KEYWORDS.items()
]
_DEFAULT_TAG_RULES.append({
    "key": "danmei",
    "label": "耽美",
    "keywords": ["耽美", "耽改", "BL剧", "腐剧", "原耽", "耽美剧", "男男CP"],
    "enabled": True,
})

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
    "tainted": dict(DEFAULT_TAINTED),
    "tagRules": copy.deepcopy(_DEFAULT_TAG_RULES),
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
    raw_tainted = raw.get("tainted") if isinstance(raw.get("tainted"), dict) else {}
    for key in data["tainted"]:
        if key in raw_tainted:
            data["tainted"][key] = bool(raw_tainted[key])
    raw_tags = raw.get("tagRules")
    if isinstance(raw_tags, list):
        data["tagRules"] = _merge_tag_rules(data["tagRules"], raw_tags)
    return data


def _merge_tag_rules(
    defaults_rules: list[dict[str, Any]], incoming_rules: list[Any]
) -> list[dict[str, Any]]:
    patches: dict[str, dict[str, Any]] = {}
    for item in incoming_rules:
        if isinstance(item, dict) and str(item.get("key") or "").strip():
            patches[str(item["key"]).strip()[:30]] = item
    merged: list[dict[str, Any]] = []
    for item in defaults_rules:
        current = copy.deepcopy(item)
        patch = patches.pop(current["key"], None)
        if isinstance(patch, dict):
            label = str(patch.get("label") or "").strip()
            if label:
                current["label"] = label[:20]
            if "keywords" in patch:
                current["keywords"] = _normalize_list(patch.get("keywords"))
            current["enabled"] = bool(patch.get("enabled", current["enabled"]))
        merged.append(current)
    # 允许后台新增自定义标签
    for key, patch in patches.items():
        label = str(patch.get("label") or "").strip()[:20]
        keywords = _normalize_list(patch.get("keywords"))
        if not label or not keywords:
            continue
        merged.append({
            "key": key,
            "label": label,
            "keywords": keywords,
            "enabled": bool(patch.get("enabled", True)),
        })
    return merged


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
    seen_labels: set[str] = set()
    for item in data["tagRules"]:
        label = item.get("label") or ""
        if not label:
            raise ValueError("实体档案标签名称不能为空")
        if label in seen_labels:
            raise ValueError(f"实体档案标签「{label}」重复")
        seen_labels.add(label)
        if any(len(term) > 30 for term in item.get("keywords") or []):
            raise ValueError(f"标签「{label}」存在过长关键词（单个不超过 30 字）")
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
    """把数据库中的规则写入运行时（阈值 / 保底分 / 判断词库 / 劣迹与标签规则）。"""
    global _ACTIVE
    data = _validate(load())
    grading.THRESHOLDS.update(data["thresholds"])
    grading.FLOORS.update(data["floors"])
    grading.TAINTED_RULES.update(data["tainted"])
    _apply_terms(data["terms"])
    config.TAG_KEYWORDS = {
        item["label"]: list(item["keywords"])
        for item in data["tagRules"]
        if item.get("enabled") and item.get("keywords")
    }
    _ACTIVE = data
    return data


def tag_rules() -> list[dict[str, Any]]:
    """当前生效的实体档案标签规则。"""
    return copy.deepcopy(_ACTIVE.get("tagRules") or _DEFAULTS["tagRules"])


def public_config() -> dict[str, Any]:
    data = copy.deepcopy(_ACTIVE)
    data["defaults"] = defaults()
    data["termDefaults"] = copy.deepcopy(_DEFAULT_TERM_RULES)
    data["taintedLabels"] = dict(TAINTED_LABELS)
    data["tagDefaults"] = copy.deepcopy(_DEFAULT_TAG_RULES)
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
