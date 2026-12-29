"""V3.0 定级规则引擎（纯函数）。

设计约束：
- 不查数据库、不调用 AI、结果确定可复现；
- 红/橙必须有可核实依据，否则 evalStatus=pending_review；
- tainted（劣迹）独立判定，不由 level 推导；
- AI 只能提供事实候选与分数建议，最终等级由本引擎计算。
"""
from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from typing import Any

from .config import LEVEL_LABELS
from .textutil import detect_risk_signals

RULE_VERSION = "3.4.0"

# 高风险标记（劣迹）触发条件，可由后台「规则修订」页逐项开关。
TAINTED_RULES = {
    "domesticCriminalJudgment": True,
    "domesticAdministrativePenalty": True,
    "officialMediaBoycottRemoval": True,
    "aiCandidateWithBasis": True,
}

# 合作风险“一票否决”类别：已定案即判红，不再按普通 A 级降为橙。
VETO_SIGNALS = {
    "tax_confirmed": "R2",
    "prostitution_confirmed": "R2",
    "political_confirmed": "R3",
}

THRESHOLDS = {"red": 70, "orange": 42, "yellow": 20}
LEVEL_ORDER = ["blue", "yellow", "orange", "red"]

A_RANGES = {
    "A0": (36, 40, "政治/民族感情/歧视实锤"),
    "A0p": (15, 22, "涉政治争议待观察"),
    "A1": (22, 30, "刑事指控未决/境外指控"),
    "A2": (20, 30, "行政或地区司法处罚"),
    "A3": (15, 25, "道德失范"),
    "A4": (8, 18, "职业/学术/商业违规"),
    "A5": (5, 14, "言论失当/价值观偏差"),
    "A6": (0, 5, "一般争议"),
    "A7": (0, 0, "已证伪的不实指控"),
}
B_RANGES = {
    "B0": (30, 30, "官方定性+全网封杀+作品下架"),
    "B1": (15, 26, "官媒/主管部门/协会点名"),
    "B2": (15, 30, "司法判决（境内高/境外地区低）"),
    "B3": (10, 15, "平台处置/行业抵制"),
    "B4": (5, 12, "品牌解约/节目除名/换角"),
    "B5": (0, 5, "仅舆论批评"),
    "B6": (-10, 0, "澄清/胜诉/撤销/撤回"),
}
C_RANGES = {
    "C1": (15, 20, "央媒/官媒点名"),
    "C2": (10, 15, "全网热搜/多平台霸榜"),
    "C3": (4, 10, "垂类媒体/KOL集中"),
    "C4": (0, 4, "小范围讨论"),
}
D_RANGES = {
    "self": (0, 0),
    "cleared": (-10, -10),
    "involved": (-8, -8),
    "apologized": (-5, -5),
    "overseas": (-5, -5),
    "platformFault": (-5, -5),
}

BASE_SCORE = {
    "A0": 38, "A0p": 18, "A1": 26, "A2": 25, "A3": 20, "A4": 13,
    "A5": 9, "A6": 2, "A7": 0,
    "B0": 30, "B1": 20, "B2": 27, "B3": 12, "B4": 8, "B5": 2, "B6": -5,
    "C1": 17, "C2": 12, "C3": 7, "C4": 2,
}

RED_FLAGS = {
    "R1": "境内司法判决有罪",
    "R2": "境内税务/公安/文旅等行政处罚",
    "R3": "政治立场实锤+平台下架",
    "R4": "本人发布/转发辱华或种族歧视内容+官媒点名",
    "R5": "官媒集中点名+行业全面抵制+平台下架",
    "R6": "纪检监察等官方通报严重违纪违法",
}

FLOORS = {
    "nationalHeat": 20,
    "seriousAllegation": 42,
    "officialAcademic": 42,
    "unclarifiedRumor": 20,
    "officialAction": 42,
}

RED_BASIS_TYPES = {"judgment", "penalty", "official_statement", "central_media", "industry_action"}
ORANGE_BASIS_TYPES = RED_BASIS_TYPES | {"platform_action", "brand_action"}
HARD_EVIDENCE_TYPES = {"court_win", "official_clear", "penalty_revoked", "allegation_withdrawn"}

DECAY_MONTHS = {"A5": 6, "A6": 6, "A2": 12, "A3": 12, "A0": None, "A1": None}

RECOVERY = {"observationDays": 30, "rollbackDays": 90, "rollbackPenalty": 5}


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def level_index(level: str | None) -> int:
    try:
        return LEVEL_ORDER.index(level or "blue")
    except ValueError:
        return 0


def level_from_score(score: int) -> str:
    if score >= THRESHOLDS["red"]:
        return "red"
    if score >= THRESHOLDS["orange"]:
        return "orange"
    if score >= THRESHOLDS["yellow"]:
        return "yellow"
    return "blue"


def level_two_below(level: str) -> str:
    return LEVEL_ORDER[max(0, level_index(level) - 2)]


def level_one_below(level: str) -> str:
    return LEVEL_ORDER[max(0, level_index(level) - 1)]


def higher_risk(a: str, b: str) -> str:
    return a if level_index(a) >= level_index(b) else b


def lower_risk(a: str, b: str) -> str:
    return a if level_index(a) <= level_index(b) else b


def _add_months(d: date, months: int) -> date:
    total = d.month - 1 + months
    year = d.year + total // 12
    month = total % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _parse_date(value: Any) -> date | None:
    if not value:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    text = str(value)[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _normalize_code(code: str) -> str:
    code = (code or "").strip()
    if code in {"A0'", "A0’", "A0P", "A0p"}:
        return "A0p"
    return code


def _normalize_basis(items: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if not isinstance(items, list):
        return result
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("desc") or "").strip()
        if not title:
            continue
        result.append({
            "id": str(item.get("id") or "").strip(),
            "type": str(item.get("type") or "media").strip(),
            "title": title[:300],
            "source": str(item.get("source") or "").strip()[:200],
            "url": str(item.get("url") or "").strip(),
            "date": str(item.get("date") or item.get("published_at") or "")[:10],
            "verified": bool(item.get("verified", False)),
        })
    return result


def has_valid_basis(basis: list[dict[str, Any]], level: str) -> bool:
    if not basis:
        return False
    allowed = RED_BASIS_TYPES if level == "red" else ORANGE_BASIS_TYPES
    for item in basis:
        if item.get("type") in allowed and (item.get("url") or item.get("source")):
            return True
    return False


def _fact_list(items: Any, ranges: dict[str, tuple[int, int, str]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if not isinstance(items, list):
        return result
    for item in items:
        if not isinstance(item, dict):
            continue
        code = _normalize_code(str(item.get("code") or ""))
        if code not in ranges:
            continue
        low, high, label = ranges[code]
        raw_score = item.get("score", BASE_SCORE.get(code, low))
        try:
            score = int(round(float(raw_score)))
        except (TypeError, ValueError):
            score = int(BASE_SCORE.get(code, low))
        score = int(clamp(score, low, high))
        result.append({
            "code": code,
            "desc": str(item.get("desc") or label)[:200],
            "score": score,
            "evidence_ids": [str(x) for x in (item.get("evidence_ids") or [])],
            "confidence": float(item.get("confidence") or 0),
            "source": item.get("source") or "ai",
        })
    return result


def _normalize_facts(facts: dict[str, Any] | None) -> dict[str, Any]:
    facts = facts or {}
    flags = facts.get("flags") if isinstance(facts.get("flags"), dict) else {}
    return {
        "A": _fact_list(facts.get("A"), A_RANGES),
        "B": _fact_list(facts.get("B"), B_RANGES),
        "C": _fact_list(facts.get("C"), C_RANGES),
        "D": _fact_list(facts.get("D"), {k: (v[0], v[1], k) for k, v in D_RANGES.items()}),
        "modifiers": _fact_list(
            facts.get("modifiers"),
            {"repeat": (0, 10, "累犯"), "overturn": (0, 10, "澄清被推翻")},
        ),
        "red_flags": [
            {
                "code": str(x.get("code") or "").upper(),
                "reason": str(x.get("reason") or ""),
                "evidence_ids": [str(y) for y in (x.get("evidence_ids") or [])],
                "confidence": float(x.get("confidence") or 0),
            }
            for x in (facts.get("red_flags") or facts.get("red_flag_candidates") or [])
            if isinstance(x, dict) and str(x.get("code") or "").upper() in RED_FLAGS
        ],
        "level_basis": _normalize_basis(facts.get("level_basis") or facts.get("levelBasis")),
        "cleared_basis": _normalize_basis(facts.get("cleared_basis") or facts.get("clearedBasis")),
        "cleared": bool(facts.get("cleared") or facts.get("cleared_candidate")),
        "tainted_candidate": bool(facts.get("tainted_candidate") or facts.get("tainted_candidate") is True),
        "tainted_basis_ids": [str(x) for x in (facts.get("tainted_basis_ids") or [])],
        "flags": {
            "hasDomesticCriminalJudgment": bool(flags.get("hasDomesticCriminalJudgment")),
            "hasDomesticAdministrativePenalty": bool(flags.get("hasDomesticAdministrativePenalty")),
            "hasOfficialMediaNaming": bool(flags.get("hasOfficialMediaNaming")),
            "hasIndustryBoycott": bool(flags.get("hasIndustryBoycott")),
            "hasWorksRemoved": bool(flags.get("hasWorksRemoved")),
            "nationalHeat": bool(flags.get("nationalHeat")),
            "seriousAllegation": bool(flags.get("seriousAllegation")),
            "officialAcademic": bool(flags.get("officialAcademic")),
            "unclarifiedRumor": bool(flags.get("unclarifiedRumor")),
            "officialAction": bool(flags.get("officialAction")),
            "hasPoliticalSensitivity": bool(flags.get("hasPoliticalSensitivity")),
        },
        "risk_signals": facts.get("risk_signals") if isinstance(facts.get("risk_signals"), dict) else {},
        "evidence_at": facts.get("evidence_at") or facts.get("evidenceAt"),
        "market_scope": facts.get("market_scope"),
        "subject_role": str(facts.get("subject_role") or facts.get("subjectRole") or "unknown").strip().lower(),
        "subject_note": str(facts.get("subject_note") or facts.get("subjectNote") or "")[:300],
    }


def _latest_evidence_date(facts: dict[str, Any]) -> str | None:
    candidates: list[date] = []
    for item in facts["level_basis"] + facts["cleared_basis"]:
        d = _parse_date(item.get("date"))
        if d and d <= date.today():
            candidates.append(d)
    if candidates:
        return max(candidates).isoformat()
    d = _parse_date(facts.get("evidence_at"))
    return d.isoformat() if d else None


def _main_a_code(facts: dict[str, Any]) -> str | None:
    if not facts["A"]:
        return None
    return max(facts["A"], key=lambda x: x["score"])["code"]


def _has_negative_facts(
    facts: dict[str, Any], red_flags: list[dict[str, Any]] | None = None
) -> bool:
    """是否至少存在一条负面事实。

    澄清/已证伪类（A7、B6）不计为负面；保底分与政策层只对负面事件生效。
    """
    if any(item["code"] != "A7" for item in facts["A"]):
        return True
    if any(item["code"] != "B6" for item in facts["B"]):
        return True
    return bool(red_flags if red_flags is not None else facts["red_flags"])


def _raw_scores(facts: dict[str, Any]) -> dict[str, int]:
    a_score = max([x["score"] for x in facts["A"]], default=0)
    b_score = int(clamp(sum(x["score"] for x in facts["B"]), -10, 30))
    c_score = max([x["score"] for x in facts["C"]], default=0)
    d_score = int(clamp(sum(x["score"] for x in facts["D"]), -10, 10))
    modifier = sum(x["score"] for x in facts["modifiers"])
    return {
        "A": a_score,
        "B": b_score,
        "C": c_score,
        "D": d_score,
        "modifier": modifier,
        "rawTotal": int(round(a_score + b_score + c_score + d_score + modifier)),
    }


def _recovery_eligible_at(facts: dict[str, Any]) -> str | None:
    if facts["cleared"] or not facts["A"]:
        return None
    main = _main_a_code(facts)
    months = DECAY_MONTHS.get(main or "")
    if not months:
        return None
    base = _parse_date(_latest_evidence_date(facts))
    if not base:
        return None
    return _add_months(base, months).isoformat()


def judge_tainted(entity: dict[str, Any] | None, facts: dict[str, Any]) -> bool:
    entity = entity or {}
    if facts["cleared"]:
        return False
    # 关联人员/原告/第三方的处罚不属于实体本人的劣迹。
    if facts.get("subject_role") in {"related", "third_party", "plaintiff", "victim"}:
        return False
    flags = facts["flags"]
    if TAINTED_RULES.get("domesticCriminalJudgment", True) and flags["hasDomesticCriminalJudgment"]:
        return True
    if TAINTED_RULES.get("domesticAdministrativePenalty", True) and flags["hasDomesticAdministrativePenalty"]:
        return True
    if (
        TAINTED_RULES.get("officialMediaBoycottRemoval", True)
        and flags["hasOfficialMediaNaming"]
        and flags["hasIndustryBoycott"]
        and flags["hasWorksRemoved"]
    ):
        return True
    # AI 明确给出劣迹候选时，必须绑定依据，且不得仅因红色推导。
    if (
        TAINTED_RULES.get("aiCandidateWithBasis", True)
        and facts["tainted_candidate"]
        and facts["tainted_basis_ids"]
    ):
        return True
    return False


def _tainted_basis(facts: dict[str, Any], tainted: bool) -> str | None:
    if not tainted:
        return None
    ids = set(facts["tainted_basis_ids"])
    titles = [b["title"] for b in facts["level_basis"] if not ids or b.get("id") in ids]
    if titles:
        return "；".join(titles[:3])[:500]
    return facts["level_basis"][0]["title"][:500] if facts["level_basis"] else "依据依据字段见事件"


def _floor_score(facts: dict[str, Any]) -> tuple[int, list[str]]:
    flags = facts["flags"]
    floors: list[str] = []
    score = 0
    if flags["nationalHeat"]:
        floors.append("nationalHeat")
        score = max(score, FLOORS["nationalHeat"])
    if flags["seriousAllegation"]:
        floors.append("seriousAllegation")
        score = max(score, FLOORS["seriousAllegation"])
    if flags["officialAcademic"]:
        floors.append("officialAcademic")
        score = max(score, FLOORS["officialAcademic"])
    if flags["unclarifiedRumor"]:
        floors.append("unclarifiedRumor")
        score = max(score, FLOORS["unclarifiedRumor"])
    if flags["officialAction"]:
        floors.append("officialAction")
        score = max(score, FLOORS["officialAction"])
    return score, floors


def floor_level_of(facts: dict[str, Any]) -> str:
    score, _ = _floor_score(_normalize_facts(facts))
    return level_from_score(score)


def _valid_red_flags(facts: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for item in facts["red_flags"]:
        # 红线候选必须能指向具体文档；是否具备“有效依据类型”决定
        # 直接生效还是转人工复核（pending_review），而不是直接丢弃。
        if item.get("evidence_ids"):
            result.append(item)
    return result


def _fact_risk_signals(facts: dict[str, Any]) -> dict[str, bool]:
    # 关联人员/原告/第三方的负面事实不能反过来触发实体本人的风险信号。
    if facts.get("subject_role") in {"related", "third_party", "plaintiff", "victim"}:
        return {"cleared": bool(facts.get("cleared"))}
    signals = dict(facts.get("risk_signals") or {})
    if facts.get("cleared"):
        signals["cleared"] = True
    if any(bool(v) for v in signals.values()):
        return signals
    text = " ".join(
        str(item.get("title") or "") + " " + str(item.get("snippet") or "")
        for item in (facts.get("level_basis") or [])
    )
    extra = " ".join(
        str(x.get("desc") or "")
        for key in ("A", "B", "C")
        for x in (facts.get(key) or [])
    )
    extra += " " + " ".join(str(x.get("reason") or "") for x in (facts.get("red_flags") or []))
    if not (text + extra).strip():
        return signals
    merged = detect_risk_signals(text + " " + extra)
    # “确认类”信号必须由可核实的证据标题/摘要支撑，不能由我们自己的
    # 事实分类描述（如“行政处罚/追缴”）反向坐实。
    evidence_only = detect_risk_signals(text) if text.strip() else {}
    for key in (
        "drug_confirmed", "corruption_confirmed", "sexual_conviction",
        "serious_economic_conviction", "severe_violence_conviction",
        "tax_confirmed", "prostitution_confirmed", "political_confirmed",
        "discipline_inspection", "administrative_penalty",
    ):
        merged[key] = bool(evidence_only.get(key))
    return merged


def _cooperation_level(
    signals: dict[str, bool], *, veto: bool = True, overseas_tax: bool = False
) -> str | None:
    """按名人合作风险核查表口径，将已定案风险映射为红/橙/黄/蓝。

    veto=False 时仅校验核查表基础映射；默认开启嫖娼/税务/政治价值观一票否决。
    overseas_tax=True 表示税务违规发生在境外，不计入一票否决。
    """
    confirmed = (
        signals.get("drug_confirmed")
        or signals.get("corruption_confirmed")
        or signals.get("sexual_conviction")
        or signals.get("serious_economic_conviction")
        or signals.get("severe_violence_conviction")
    )
    if signals.get("conviction_overturned"):
        return "blue"
    if confirmed:
        return "red"
    if signals.get("cleared") and not signals.get("conviction"):
        return "blue"
    if signals.get("drug_denied") and not signals.get("drug_confirmed"):
        return "blue"
    if signals.get("drug_pending"):
        return "yellow"
    # 一票否决：嫖娼、税务、政治/价值观（含辱华）类已定案即判红。
    # 境外税务违规只按普通风险计入橙色，不触发一票否决。
    veto_hit = any(
        signals.get(key)
        for key in VETO_SIGNALS
        if not (key == "tax_confirmed" and overseas_tax)
    )
    if veto and veto_hit:
        return "red"
    if (
        signals.get("drug")
        or signals.get("corruption")
        or signals.get("sexual")
        or signals.get("severe_violence")
        or signals.get("tax")
        or signals.get("prostitution")
        or signals.get("dui")
        or signals.get("academic")
        or signals.get("exam")
        or signals.get("political")
        or signals.get("business")
        or signals.get("sports")
        or signals.get("professional")
        or signals.get("minor_crime")
        or signals.get("moral")
    ):
        return "orange"
    if signals.get("dishonesty_serious"):
        return "orange"
    if signals.get("dishonesty"):
        return "yellow"
    return None


_OVERSEAS_TAX_MARKERS = (
    "境外", "海外", "西班牙", "巴塞罗那", "美国", "英国", "法国", "德国",
    "意大利", "加拿大", "澳大利亚", "日本", "韩国", "新加坡", "马来西亚",
    "当地法院", "当地税务", "外国", "跨国",
)
_DOMESTIC_TAX_MARKERS = (
    "国家税务总局", "税务局", "稽查局", "中国税务", "央视新闻", "新华社",
    "人民日报", "北京市", "上海市", "天津市", "重庆市", "浙江省", "江苏省",
    "广东省", "山东省", "河南省", "湖北省", "湖南省", "四川省", "福建省",
)


def _is_overseas_tax(entity: dict[str, Any] | None, facts: dict[str, Any]) -> bool:
    """判断税务违规是否发生在境外（境外税务不适用一票否决）。"""
    if str((entity or {}).get("market_scope") or "") == "overseas_only":
        return True
    parts: list[str] = []
    for basis in facts.get("level_basis") or []:
        if isinstance(basis, dict):
            parts.append(str(basis.get("title") or ""))
            parts.append(str(basis.get("summary") or ""))
    for code in ("A", "B", "C"):
        for item in facts.get(code) or []:
            if isinstance(item, dict):
                parts.append(str(item.get("desc") or ""))
    text = " ".join(parts)
    if not any(word in text for word in ("税务", "偷税", "逃税", "涉税")):
        return False
    if any(word in text for word in _DOMESTIC_TAX_MARKERS):
        return False
    return any(word in text for word in _OVERSEAS_TAX_MARKERS)


def _signal_red_flag(
    signals: dict[str, bool], *, overseas_tax: bool = False
) -> str | None:
    """按“已核实信号”选择红标类型，严格区分纪律审查与行政处罚。"""
    if signals.get("discipline_inspection") or signals.get("corruption_confirmed"):
        return "R6"
    if signals.get("political_confirmed"):
        return "R3"
    if signals.get("tax_confirmed") and not overseas_tax:
        return "R2"
    if signals.get("prostitution_confirmed"):
        return "R2"
    if signals.get("administrative_penalty") and not overseas_tax:
        return "R2"
    if (
        signals.get("drug_confirmed")
        or signals.get("sexual_conviction")
        or signals.get("serious_economic_conviction")
        or signals.get("severe_violence_conviction")
        or signals.get("conviction")
    ):
        return "R1"
    return None


def _refine_red_flags(
    flags: list[dict[str, Any]],
    signals: dict[str, bool],
    facts: dict[str, Any],
) -> list[dict[str, Any]]:
    """校正 AI / 规则给出的红标：无纪检监察证据时 R6 降为行政处罚 R2。"""
    discipline = bool(signals.get("discipline_inspection"))
    administrative = bool(signals.get("administrative_penalty"))
    confirmed = any(
        signals.get(key)
        for key in (
            "drug_confirmed", "sexual_conviction", "serious_economic_conviction",
            "severe_violence_conviction", "tax_confirmed", "prostitution_confirmed",
        )
    )
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in flags:
        code = str(item.get("code") or "").upper()
        reason = str(item.get("reason") or "")
        if code == "R6" and not discipline:
            if administrative or "行政处罚" in reason or "罚款" in reason or "追缴" in reason:
                code, reason = "R2", "境内行政处罚"
            else:
                continue
        if code == "R1" and not signals.get("conviction"):
            # 民事赔偿、侵权、合同/经济纠纷不是刑事定罪，不能保留 R1。
            if administrative or any(word in reason for word in ("罚款", "追缴", "行政处罚", "赔偿", "侵权")):
                code, reason = "R2" if administrative else ""
            else:
                code = ""
        if code == "R1" and administrative and not confirmed and not signals.get("conviction"):
            code, reason = "R2", "境内行政处罚"
        if not code:
            continue
        if code in seen:
            continue
        seen.add(code)
        result.append({**item, "code": code, "reason": reason})
    return result


def _policy_result(
    level: str,
    facts: dict[str, Any],
    signals: dict[str, bool],
    origin: str,
    *,
    overseas_tax: bool = False,
) -> dict[str, Any]:
    score = {"red": 100, "orange": THRESHOLDS["orange"], "yellow": THRESHOLDS["yellow"], "blue": 0}[level]
    raw = _raw_scores(facts)
    policy_signals = sorted(k for k, v in signals.items() if v)
    basis_ok = True
    if level in {"red", "orange"}:
        basis_ok = has_valid_basis(facts["level_basis"], level)
    red_flag = None
    if level == "red":
        red_flag = _signal_red_flag(signals, overseas_tax=overseas_tax) or "R1"
    elif level == "orange":
        # 橙色事件若确有行政处罚证据，展示 R2，避免与“严重违纪违法”混淆。
        red_flag = _signal_red_flag(signals, overseas_tax=overseas_tax)
        if red_flag not in {"R2", "R3"}:
            red_flag = None
    tainted_basis = None
    if level == "red" and facts["level_basis"]:
        first = facts["level_basis"][0]
        tainted_basis = f"{first.get('source') or ''} {first.get('title') or ''}".strip()
    matched = [f"POLICY_{origin}"]
    matched += [x["code"] for x in facts["A"] + facts["B"] + facts["C"]]
    return {
        "level": level,
        "levelScore": score,
        "redFlag": red_flag,
        "tainted": level == "red",
        "taintedBasis": tainted_basis,
        "cleared": level == "blue" and bool(signals.get("cleared") or facts["cleared"]),
        "evalStatus": "effective" if basis_ok else "pending_review",
        "evidenceAt": _latest_evidence_date(facts),
        "recoveryEligibleAt": _recovery_eligible_at(facts) if level != "red" else None,
        "scoreBreakdown": {
            "A": facts["A"], "B": facts["B"], "C": facts["C"], "D": facts["D"],
            "modifiers": facts["modifiers"],
            "floors": [f"policy:{origin}"] if level != "blue" else [],
            "rawTotal": raw["rawTotal"], "finalScore": score,
            "subScores": {key: raw[key] for key in ("A", "B", "C", "D", "modifier")},
            "policySignals": policy_signals,
            "policyOrigin": origin,
        },
        "matchedRules": matched,
        "levelBasis": facts["level_basis"],
        "clearedBasis": facts["cleared_basis"],
        "ruleVersion": RULE_VERSION,
    }


def evaluate_level(
    entity: dict[str, Any] | None,
    facts: dict[str, Any] | None,
    *,
    veto: bool = True,
) -> dict[str, Any]:
    """核心定级入口。entity: {name, market_scope, ...}; facts: 见 PRD 附录 B。"""
    entity = entity or {}
    facts = _normalize_facts(facts)

    # 0. 澄清必须是硬证据，否则不生效
    if facts["cleared"]:
        valid_clear = any(b.get("type") in HARD_EVIDENCE_TYPES for b in facts["cleared_basis"])
        if not valid_clear:
            facts["cleared"] = False

    # 0.1 主体归属守卫：关联人员/第三方/原告/被侵权方的处罚或判决，
    # 不得作为实体本人的违法事实与红线；关联人员仅保留传播热度作为连带影响。
    role = facts.get("subject_role") or "unknown"
    if role in {"related", "third_party", "plaintiff", "victim"}:
        facts["A"] = []
        facts["B"] = []
        facts["red_flags"] = []
        facts["tainted_candidate"] = False
        facts["tainted_basis_ids"] = []
        for flag in (
            "hasDomesticCriminalJudgment", "hasDomesticAdministrativePenalty",
            "officialAction", "seriousAllegation", "unclarifiedRumor",
            "officialAcademic", "hasOfficialMediaNaming", "hasIndustryBoycott",
            "hasWorksRemoved",
        ):
            facts["flags"][flag] = False
        if role != "related":
            facts["C"] = []
            facts["flags"]["nationalHeat"] = False
        if not any(item.get("code") == "involved" for item in facts["D"]):
            facts["D"].append({
                "code": "involved",
                "desc": "关联人员/第三方舆情连带影响" if role == "related" else "非实体本人负面",
                "score": -8,
                "evidence_ids": [],
                "confidence": 0.6,
                "source": "guard",
            })

    basis_red = has_valid_basis(facts["level_basis"], "red")
    signals = _fact_risk_signals(facts)
    overseas_tax = _is_overseas_tax(entity, facts)
    raw_red_flags = _valid_red_flags(facts)
    raw_red_flags = _refine_red_flags(raw_red_flags, signals, facts)
    # 核查表口径下，只有重大刑事/职务犯罪直接定红；
    # 行政处罚、税务、政治争议、行业抵制等归入橙色，由就业策略层降级。
    red_flags = [x for x in raw_red_flags if x["code"] in {"R1", "R6"}]
    # 已推翻定罪、或仅有澄清且无定罪的，不得沿用历史红标。
    if signals.get("conviction_overturned") or (
        signals.get("cleared") and not signals.get("conviction")
    ):
        red_flags = []
    # 没有任何负面事实时，不得由传播热度/文本信号/保底分推出负面等级。
    has_negative = _has_negative_facts(facts, raw_red_flags)
    # 已命中 R1/R6 的事实不允许被策略层降为橙（如涉性犯罪但标题未含定罪词）。
    policy_level = _cooperation_level(
        signals, veto=veto, overseas_tax=overseas_tax
    ) if not red_flags and has_negative else None
    if policy_level:
        return _policy_result(
            policy_level, facts, signals, "COOPERATION_TABLE",
            overseas_tax=overseas_tax,
        )
    if raw_red_flags and not red_flags and has_negative:
        return _policy_result(
            "orange", facts, signals, "ADMIN_OR_POLITICAL",
            overseas_tax=overseas_tax,
        )
    if not has_negative:
        return {
            "level": "blue",
            "levelScore": 0,
            "redFlag": None,
            "tainted": False,
            "taintedBasis": None,
            "cleared": facts["cleared"],
            "evalStatus": "effective",
            "evidenceAt": _latest_evidence_date(facts),
            "recoveryEligibleAt": None,
            "scoreBreakdown": {
                "A": facts["A"], "B": facts["B"], "C": facts["C"], "D": facts["D"],
                "modifiers": facts["modifiers"], "floors": [],
                "rawTotal": 0, "finalScore": 0,
                "subScores": {"A": 0, "B": 0, "C": 0, "D": 0, "modifier": 0},
                "noNegativeFacts": True,
            },
            "matchedRules": [x["code"] for x in facts["A"] + facts["B"] + facts["C"]],
            "levelBasis": facts["level_basis"],
            "clearedBasis": facts["cleared_basis"],
            "ruleVersion": RULE_VERSION,
        }
    tainted = judge_tainted(entity, facts)
    tainted_basis = _tainted_basis(facts, tainted)
    evidence_at = _latest_evidence_date(facts)

    # 1. 一票定红
    if red_flags:
        flag = red_flags[0]["code"]
        return {
            "level": "red",
            "levelScore": 100,
            "redFlag": flag,
            "tainted": tainted,
            "taintedBasis": tainted_basis,
            "cleared": facts["cleared"],
            "evalStatus": "effective" if basis_red else "pending_review",
            "evidenceAt": evidence_at,
            "recoveryEligibleAt": None,
            "scoreBreakdown": {
                "redFlag": flag,
                "A": facts["A"], "B": facts["B"], "C": facts["C"], "D": facts["D"],
                "modifiers": facts["modifiers"], "floors": [],
                "rawTotal": None, "finalScore": 100,
            },
            "matchedRules": [x["code"] for x in red_flags],
            "levelBasis": facts["level_basis"],
            "clearedBasis": facts["cleared_basis"],
            "ruleVersion": RULE_VERSION,
        }

    # 2. 四维评分
    scores = _raw_scores(facts)
    raw_total = scores["rawTotal"]

    # 已证伪/已澄清的事件不再适用保底分：保底代表“未澄清风险”，
    # 硬证据澄清后应允许回落到黄/蓝。
    if facts["cleared"]:
        floor_score, floor_codes = 0, []
    else:
        floor_score, floor_codes = _floor_score(facts)
    final_score = int(clamp(max(raw_total, floor_score), 0, 100))
    level = level_from_score(final_score)

    # 3. 依据守卫
    basis_ok = True
    if level in {"red", "orange"}:
        basis_ok = has_valid_basis(facts["level_basis"], level)
    eval_status = "effective" if basis_ok else "pending_review"

    return {
        "level": level,
        "levelScore": final_score,
        "redFlag": None,
        "tainted": tainted,
        "taintedBasis": tainted_basis,
        "cleared": facts["cleared"],
        "evalStatus": eval_status,
        "evidenceAt": evidence_at,
        "recoveryEligibleAt": _recovery_eligible_at(facts),
        "scoreBreakdown": {
            "A": facts["A"],
            "B": facts["B"],
            "C": facts["C"],
            "D": facts["D"],
            "modifiers": facts["modifiers"],
            "floors": floor_codes,
            "rawTotal": raw_total,
            "finalScore": final_score,
            "subScores": {key: scores[key] for key in ("A", "B", "C", "D", "modifier")},
        },
        "matchedRules": [x["code"] for x in facts["A"] + facts["B"] + facts["C"]],
        "levelBasis": facts["level_basis"],
        "clearedBasis": facts["cleared_basis"],
        "ruleVersion": RULE_VERSION,
    }


def invalidate_negative_facts(facts: dict[str, Any], cleared_basis_ids: list[str]) -> dict[str, Any]:
    """硬证据成立时，作废被澄清依据所支撑的负面事实。"""
    ids = set(str(x) for x in cleared_basis_ids)
    result = dict(facts)
    for key in ("A", "B", "C", "D", "modifiers"):
        items = []
        for item in facts.get(key) or []:
            evidence = set(str(x) for x in (item.get("evidence_ids") or []))
            if ids and evidence & ids:
                continue
            items.append(item)
        result[key] = items
    result["cleared"] = True
    result["red_flags"] = []
    return result


def apply_hard_evidence_downgrade(
    current_level: str,
    entity: dict[str, Any] | None,
    facts: dict[str, Any] | None,
    *,
    double_reviewed: bool = False,
) -> dict[str, Any]:
    """硬证据降级：重算 → 降 2 档 → 保底 → 不反向升级 → 红色双人复核。"""
    facts = _normalize_facts(facts)
    cleared_ids = [
        str(x.get("id"))
        for x in facts["cleared_basis"]
        if x.get("id") and x.get("type") in HARD_EVIDENCE_TYPES
    ]
    effective_facts = invalidate_negative_facts(facts, cleared_ids)
    effective_facts["cleared_basis"] = facts["cleared_basis"]

    recomputed = evaluate_level(entity, effective_facts)
    target = higher_risk(recomputed["level"], level_two_below(current_level))
    target = higher_risk(target, floor_level_of(effective_facts))
    target = lower_risk(current_level, target)  # 硬证据不能反向升级

    if current_level == "red" and not double_reviewed:
        return {
            "level": "red",
            "evalStatus": "pending_review",
            "cleared": True,
            "tainted": False,
            "target": target,
            "reason": "RED_DOWNGRADE_NEEDS_REVIEW",
            "recomputed": recomputed,
        }

    return {
        "level": target,
        "evalStatus": "effective",
        "cleared": True,
        "tainted": False,
        "target": target,
        "reason": "HARD_EVIDENCE_DOWNGRADE",
        "recomputed": recomputed,
    }


def apply_decay(event: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    """时效衰减。只返回建议，由服务层写日志并执行。"""
    today = today or date.today()
    level = event.get("level") or "blue"
    if level == "red":
        return {"eligible": False, "action": "none", "reason": "红色仅硬证据可降"}
    decay_type = event.get("decay_type")
    months = DECAY_MONTHS.get(decay_type or "")
    if not months:
        return {"eligible": False, "action": "none", "reason": "该类型不衰减"}
    eligible_at = _parse_date(event.get("recovery_eligible_at"))
    if not eligible_at or today < eligible_at:
        return {"eligible": False, "action": "none", "reason": "未到可评估日期"}
    if event.get("observation_until") and today.isoformat() < event["observation_until"]:
        return {"eligible": False, "action": "none", "reason": "观察期内"}
    if decay_type in {"A5", "A6"}:
        return {
            "eligible": True,
            "action": "auto_downgrade",
            "target": level_one_below(level),
            "reason": "A5/A6 六个月时效衰减",
        }
    return {"eligible": True, "action": "manual_review", "reason": "A2/A3 十二个月需人工评估"}


def aggregate_entity(
    events: list[dict[str, Any]],
    platform_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """实体级聚合：取最高风险事件；依据取并集；任一劣迹即劣迹。"""
    active = [e for e in events if (e.get("eval_status") or "effective") != "archived"]
    if not active:
        result = {
            "level": "blue", "levelScore": 0, "redFlag": None, "tainted": False,
            "taintedBasis": None, "cleared": False, "evalStatus": "effective",
            "evidenceAt": None, "recoveryEligibleAt": None, "levelBasis": [],
            "matchedRules": [], "ruleVersion": RULE_VERSION,
        }
        return _apply_platform_rules(result, active, platform_rows)

    top = max(active, key=lambda e: (level_index(e.get("level")), e.get("level_score") or 0))
    top_level = top.get("level") or "blue"
    deciding = [e for e in active if e.get("level") == top_level]

    basis: list[dict[str, Any]] = []
    seen: set[str] = set()
    for event in deciding:
        for item in event.get("level_basis") or []:
            key = (item.get("url") or "") + "|" + (item.get("title") or "")
            if key not in seen:
                seen.add(key)
                basis.append(item)

    tainted_events = [e for e in active if e.get("tainted")]
    cleared = all(
        e.get("cleared") for e in active
        if e.get("level") in {"red", "orange", "yellow"}
    ) and top_level in {"blue", "yellow"}
    pending = any(
        e.get("eval_status") == "pending_review" for e in deciding
    )
    evidence_dates = [e.get("evidence_at") for e in active if e.get("evidence_at")]
    recovery_dates = [
        e.get("recovery_eligible_at") for e in active
        if e.get("recovery_eligible_at") and e.get("level") == top_level
    ]
    red_flag = top.get("red_flag")
    cross_flag = _cross_event_red_flag(active)
    top_score = top.get("level_score") if top.get("level_score") is not None else 0
    if cross_flag and level_index(top_level) < level_index("orange"):
        top_level = "orange"
        top_score = max(int(top_score or 0), THRESHOLDS["orange"])
    result = {
        "level": top_level,
        "levelScore": top_score,
        "redFlag": red_flag,
        "tainted": bool(tainted_events),
        "taintedBasis": (
            tainted_events[0].get("tainted_basis") if tainted_events
            else None
        ),
        "cleared": bool(cleared),
        "evalStatus": "pending_review" if pending else "effective",
        "evidenceAt": max(evidence_dates) if evidence_dates else None,
        "recoveryEligibleAt": (min(recovery_dates) if recovery_dates and top_level != "red" else None),
        "levelBasis": basis,
        "matchedRules": top.get("matched_rules") or [],
        "ruleVersion": RULE_VERSION,
    }
    return _apply_platform_rules(result, active, platform_rows)


PLATFORM_KEYS = ("cctv", "bilibili", "iqiyi", "mgtv", "tencent", "youku")
PLATFORM_PRESENT = {"VERIFIED_AVAILABLE", "RELATED_ONLY"}


def _cross_event_red_flag(active: list[dict[str, Any]]) -> dict[str, Any] | None:
    """跨事件组合红标：政治争议与作品下架等证据可能分散在不同事件中。"""
    flags = [
        (e.get("facts") or {}).get("flags") or {}
        for e in active
        if (e.get("level") or "blue") != "blue"
    ]
    political = any(f.get("hasPoliticalSensitivity") for f in flags)
    works_removed = any(f.get("hasWorksRemoved") for f in flags)
    boycott = any(f.get("hasIndustryBoycott") for f in flags)
    official = any(f.get("hasOfficialMediaNaming") for f in flags)
    if political and works_removed:
        return {"code": "R3", "reason": "政治立场实锤+平台下架"}
    if official and boycott and works_removed:
        return {"code": "R5", "reason": "官媒点名+行业抵制+平台下架"}
    return None


def _platform_rules(
    result: dict[str, Any],
    active: list[dict[str, Any]],
    platform_rows: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """根据各平台在线情况调整实体等级。

    - 央视网完全无结果，但 B 站/长视频平台仍有较高相关量：视为异常“平台隐身”，
      至少橙色，用于捕捉影响力与官方平台露出严重不匹配的情况。
    - 旧闻且各平台检索正常、无红标/劣迹：最高只到黄色，避免旧事长期顶格。
    """
    if not platform_rows:
        return result
    rows = {row.get("platform"): row for row in platform_rows if row.get("platform")}
    cctv_status = (rows.get("cctv") or {}).get("status") or "UNVERIFIED"
    bili = rows.get("bilibili") or {}
    bili_matched = int(bili.get("matched_count") or 0)
    other_strong = any(
        (rows.get(key) or {}).get("status") != "VERIFIED_NONE"
        and int((rows.get(key) or {}).get("matched_count") or 0) >= 10
        for key in ("iqiyi", "mgtv", "tencent")
    )
    cctv_anomaly = (
        cctv_status == "VERIFIED_NONE"
        and bili.get("status") == "VERIFIED_AVAILABLE"
        and bili_matched >= 20
        and other_strong
    )
    if cctv_anomaly and level_index(result.get("level")) < level_index("orange"):
        result.update({
            "level": "orange",
            "levelScore": max(int(result.get("levelScore") or 0), THRESHOLDS["orange"]),
            "platformAdjustment": "cctv_anomaly",
        })

    if (
        result.get("level") != "orange"
        or result.get("redFlag")
        or result.get("tainted")
        or not active
    ):
        return result
    if cctv_status not in PLATFORM_PRESENT:
        return result
    present = sum(
        1 for key in PLATFORM_KEYS
        if (rows.get(key) or {}).get("status") in PLATFORM_PRESENT
    )
    if present < 4:
        return result
    top = max(active, key=lambda e: (level_index(e.get("level")), e.get("level_score") or 0))
    facts = top.get("facts") or {}
    flags = facts.get("flags") or {}
    if flags.get("officialAcademic") or flags.get("hasDomesticCriminalJudgment") or flags.get("hasDomesticAdministrativePenalty"):
        return result
    a_items = facts.get("A") or []
    main_a = max(a_items, key=lambda item: item.get("score") or 0, default={})
    if main_a.get("code") not in {"A1", "A3", "A5", "A6"}:
        return result
    event_date = _parse_date(top.get("occurred_at") or top.get("evidence_at"))
    if not event_date or (date.today() - event_date).days < 730:
        return result
    result.update({
        "level": "yellow",
        "levelScore": min(int(result.get("levelScore") or 0), THRESHOLDS["orange"] - 1),
        "platformAdjustment": "old_news_platform_normal",
    })
    return result


def _apply_platform_rules(
    result: dict[str, Any],
    active: list[dict[str, Any]],
    platform_rows: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    return _platform_rules(result, active, platform_rows)


def rules_config() -> dict[str, Any]:
    return {
        "version": RULE_VERSION,
        "thresholds": THRESHOLDS,
        "levels": [
            {"code": "red", "label": LEVEL_LABELS["red"], "range": "70-100"},
            {"code": "orange", "label": LEVEL_LABELS["orange"], "range": "42-69"},
            {"code": "yellow", "label": LEVEL_LABELS["yellow"], "range": "20-41"},
            {"code": "blue", "label": LEVEL_LABELS["blue"], "range": "0-19"},
        ],
        "redFlags": RED_FLAGS,
        "dimensions": {"A": A_RANGES, "B": B_RANGES, "C": C_RANGES, "D": D_RANGES},
        "modifiers": {"repeat": 10, "overturn": 10},
        "floors": FLOORS,
        "decay": DECAY_MONTHS,
        "recovery": RECOVERY,
        "cooperationPolicy": {
            "source": "名人合作风险核查表（110 条已定案样本）",
            "principle": "只采信已定案、可溯源的官方结论；指控与认定分离。",
            "veto": {
                "categories": ["嫖娼", "税务违规", "政治与价值观", "辱华/种族歧视"],
                "effect": "已定案即判红并计入劣迹，不因属 A 类而降为橙",
                "ruleCodes": VETO_SIGNALS,
            },
            "S": {"level": "red", "scope": "涉毒、性犯罪、职务犯罪、重大经济犯罪、严重暴力"},
            "A": {"level": "orange", "scope": "酒驾、学术/考试违规、商业合规、体育禁赛、失信未履行（嫖娼/税务/政治价值观除外，适用一票否决）"},
            "B": {"level": "yellow", "scope": "已和解/已履行的执行与债务纠纷"},
            "N": {"level": "blue", "scope": "无罪、不起诉、撤诉、定罪被推翻、认定不知情未处罚"},
        },
        "basis": {
            "redRequired": sorted(RED_BASIS_TYPES),
            "orangeRequired": sorted(ORANGE_BASIS_TYPES),
            "reviewSlaDays": 7,
        },
    }
