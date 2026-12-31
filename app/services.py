"""业务服务层：收录、聚合、定级、标签、平台状态、校正。"""
from __future__ import annotations

import asyncio
import hashlib
import re
import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any

import sqlite3

from . import ai, config, grading, rules, scrapers
from .db import db, decode_json_fields, j, log_ai_task, log_change, now_iso, pj, today_iso
from .textutil import (
    BROAD_ANCHORS,
    authority_of,
    build_heuristic_facts,
    clean_text,
    entity_subject_role,
    event_anchors,
    extract_tags,
    fingerprint,
    normalize_title,
    parse_date,
    similarity,
    source_from_url,
    topic_signature,
)

EVENT_JSON_FIELDS = {
    "level_basis", "cleared_basis", "score_breakdown", "matched_rules", "facts",
}
ENTITY_JSON_FIELDS = {"aliases"}


def _quote(value: str) -> str:
    from urllib.parse import quote
    return quote(value or "")


def _entity_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    entity = decode_json_fields(dict(row), ENTITY_JSON_FIELDS)
    if isinstance(entity.get("aliases"), str):
        entity["aliases"] = pj(entity["aliases"], [])
    return entity


def _event_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    event = decode_json_fields(dict(row), EVENT_JSON_FIELDS)
    for key in ("tainted", "cleared"):
        event[key] = bool(event.get(key))
    return event


def get_entity(entity_id: int) -> dict[str, Any] | None:
    with db() as conn:
        return _entity_dict(conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone())


def _aliases_of(row: Any) -> list[str]:
    return [clean_text(alias) for alias in pj(row["aliases"], []) if clean_text(alias)]


def get_entity_by_name(name: str) -> dict[str, Any] | None:
    with db() as conn:
        return _entity_dict(conn.execute("SELECT * FROM entities WHERE name=?", (name.strip(),)).fetchone())


def get_entity_by_name_or_alias(name: str) -> dict[str, Any] | None:
    """按实体名或已配置别名查找，避免别名被重复建档。"""
    text = clean_text(name)
    if not text:
        return None
    with db() as conn:
        row = conn.execute("SELECT * FROM entities WHERE name=?", (text,)).fetchone()
        if row:
            return _entity_dict(row)
        for candidate in conn.execute("SELECT * FROM entities ORDER BY id").fetchall():
            if text in _aliases_of(candidate):
                return _entity_dict(candidate)
    return None


def alias_name_map() -> dict[str, str]:
    """别名 -> 主实体名映射（用于热搜候选合并）。"""
    with db() as conn:
        rows = conn.execute("SELECT name, aliases FROM entities ORDER BY id").fetchall()
    mapping: dict[str, str] = {}
    for row in rows:
        name = clean_text(row["name"])
        for alias in _aliases_of(row):
            if alias and alias != name:
                mapping.setdefault(alias, name)
    return mapping


def _canonicalize_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    mapping = alias_name_map()
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for candidate in candidates:
        canonical = mapping.get(clean_text(candidate.get("entity_name")), candidate.get("entity_name"))
        item = candidate if canonical == candidate.get("entity_name") else {**candidate, "entity_name": canonical}
        key = (canonical, item.get("title") or "")
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def list_entities(limit: int = 100) -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM entities ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [decode_json_fields(dict(r), ENTITY_JSON_FIELDS) for r in rows]


def create_or_get_entity(
    name: str,
    *,
    category: str = "celebrity",
    aliases: list[str] | None = None,
    market_scope: str = "domestic",
) -> dict[str, Any]:
    name = clean_text(name)
    if not name:
        raise ValueError("实体名称不能为空")
    aliases = [clean_text(x) for x in (aliases or []) if clean_text(x)]
    market_scope = (market_scope or config.DEFAULT_MARKET_SCOPE).strip()
    if market_scope == "overseas_only":
        market_scope = "global"
    if market_scope not in config.MARKET_SCOPES:
        market_scope = config.DEFAULT_MARKET_SCOPE
    with db() as conn:
        row = conn.execute("SELECT * FROM entities WHERE name=?", (name,)).fetchone()
        if not row:
            for candidate in conn.execute("SELECT * FROM entities ORDER BY id").fetchall():
                if name in _aliases_of(candidate):
                    row = candidate
                    break
        if row:
            if name != row["name"] and name not in _aliases_of(row):
                aliases = [name, *aliases]
            if category and category != row["category"]:
                conn.execute("UPDATE entities SET category=? WHERE id=?", (category, row["id"]))
            if market_scope and market_scope != row["market_scope"]:
                conn.execute("UPDATE entities SET market_scope=? WHERE id=?", (market_scope, row["id"]))
            if aliases:
                merged = sorted(set(pj(row["aliases"], []) + aliases))
                conn.execute("UPDATE entities SET aliases=? WHERE id=?", (j(merged), row["id"]))
            return _entity_dict(conn.execute("SELECT * FROM entities WHERE id=?", (row["id"],)).fetchone())
        now = now_iso()
        cur = conn.execute(
            """INSERT INTO entities
            (name, category, aliases, market_scope, status, overall_level, eval_status,
             created_at, updated_at)
            VALUES (?,?,?,?, 'active', 'blue', 'effective', ?, ?)""",
            (name, category or "celebrity", j(aliases), market_scope or "domestic", now, now),
        )
        entity_id = int(cur.lastrowid)
        _ensure_platform_rows(conn, entity_id, name)
        return _entity_dict(conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone())


def _ensure_platform_rows(conn: sqlite3.Connection, entity_id: int, name: str) -> None:
    for platform in config.PLATFORMS:
        url = platform["url"].format(kw=_quote(name))
        if platform["key"] == "bilibili":
            conn.execute(
                """INSERT OR IGNORE INTO platform_status
                (entity_id, platform, status, method, url, note, verified_at)
                VALUES (?,?, 'UNVERIFIED', 'server_search', ?, '待服务端检索', ?)""",
                (entity_id, platform["key"], url, now_iso()),
            )
        else:
            conn.execute(
                """INSERT OR IGNORE INTO platform_status
                (entity_id, platform, status, method, url, note, verified_at)
                VALUES (?,?, 'UNVERIFIED', 'link_only', ?, '仅提供平台站内搜索入口，未做在架核验', ?)""",
                (entity_id, platform["key"], url, now_iso()),
            )


def refresh_platform_links(entity_id: int, name: str) -> list[dict[str, Any]]:
    with db() as conn:
        _ensure_platform_rows(conn, entity_id, name)
        rows = conn.execute(
            "SELECT * FROM platform_status WHERE entity_id=? ORDER BY id", (entity_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def _save_platform_probe(conn: sqlite3.Connection, entity_id: int, probe: dict[str, Any]) -> None:
    status = probe.get("status") or ("UNVERIFIED" if not probe.get("ok") else "VERIFIED_NONE")
    conn.execute(
        """UPDATE platform_status
        SET status=?, method='server_search', note=?, result_count=?, matched_count=?,
            samples=?, verified_at=?, evidence_url=?
        WHERE entity_id=? AND platform=?""",
        (
            status,
            (probe.get("note") or "")[:500],
            int(probe.get("total") or 0),
            int(probe.get("matched") or 0),
            j(probe.get("samples") or []),
            now_iso(),
            probe.get("url") or "",
            entity_id,
            probe.get("platform") or "",
        ),
    )


async def probe_platform_status(
    entity_id: int,
    name: str,
    platform_key: str,
    aliases: list[str] | None = None,
) -> dict[str, Any]:
    probe = await scrapers.platform_probe(name, platform_key, aliases)
    with db() as conn:
        _save_platform_probe(conn, entity_id, probe)
    return probe


async def probe_all_platform_status(
    entity_id: int,
    name: str,
    aliases: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    results = await scrapers.platform_probe_all(name, aliases)
    with db() as conn:
        for probe in results.values():
            _save_platform_probe(conn, entity_id, probe)
        recalc_entity(conn, entity_id)
    return results


# ---------------------------------------------------------------------------
# 事件聚合
# ---------------------------------------------------------------------------
_COLLECT_EXTRA_TERMS = (
    # 耽美 / 耽改题材本身即可作为收录理由：主演耽美剧或剧集本身的争议需要留档。
    "耽美", "耽改", "BL剧", "腐剧", "原耽", "耽美剧", "男男CP",
)


def _negative_relevance(text: str) -> bool:
    text = text or ""
    patterns = []
    for words in config.NEGATIVE_TERMS.values():
        patterns.extend(words)
    patterns.extend(_COLLECT_EXTRA_TERMS)
    patterns.extend(["胜诉", "澄清", "辟谣", "不予立案", "处罚", "判决", "封禁", "下架", "解约", "道歉", "塌房", "翻车", "通报"])
    return any(word in text for word in patterns)


# ---------------------------------------------------------------------------
# 热搜负面舆情识别
# ---------------------------------------------------------------------------
_HOT_ALERT_TERMS = tuple(sorted({
    term
    for words in config.NEGATIVE_TERMS.values()
    for term in words
} | {
    "塌房", "翻车", "爆雷", "被曝", "曝光", "黑料", "爆料", "劣迹", "失德",
    "违法", "犯罪", "被捕", "被指", "被禁", "封杀", "封禁", "下架", "除名",
    "换角", "解约", "抵制", "立案", "处罚", "罚款", "通报", "警方", "判决",
    "起诉", "获刑", "逮捕", "拘留", "偷税", "漏税", "逃税", "吸毒", "嫖娼",
    "出轨", "家暴", "代孕", "弃养", "学术不端", "学历造假", "辱华", "台独",
    "港独", "靖国神社", "性侵", "猥亵", "诈骗", "赌博", "酒驾", "霸凌",
    "耍大牌", "不当言论", "道歉", "争议",
}, key=len, reverse=True))

_HOT_ALERT_STOP_NAMES = {
    "官方", "警方", "法院", "媒体", "网友", "网络", "平台", "品牌", "公司",
    "工作室", "节目", "综艺", "剧集", "电影", "明星", "艺人", "歌手", "演员",
    "热搜", "热榜", "头条", "百度", "微博", "知乎", "抖音", "小红书", "央视",
    "人民日报", "新华社", "官媒", "工作室回应", "官方回应", "警方通报",
    "同事", "同学", "朋友", "男子", "女子", "老人", "外婆", "外公", "母亲",
    "父亲", "儿子", "女儿", "独生女", "独生子", "患者", "家属", "业主",
    "司机", "学生", "教师", "老师", "医生", "护士", "员工", "老板", "租客",
    "房东", "孩子", "儿童", "婴儿", "孕妇", "妻子", "丈夫", "前妻", "前夫",
    "男友", "女友", "情侣", "夫妻", "家人", "亲属", "邻居", "路人", "博主",
    "网红", "主播", "记者", "律师", "警察", "民警", "消防", "保安", "快递员",
    "外卖员", "保洁", "保姆", "大爷", "大妈", "小伙", "姑娘", "少年", "少女",
    "男童", "女童", "幼童", "老人家属", "当事女子", "当事男子",
}

# 泛化身份词：新闻当事人、职业、亲属等，不可能是名人/IP 名称。
# 用子串匹配，防止“女童住院”“患者家属”等组合词绕过长度限制被误收录。
# 常见中文姓氏与音译用字，用于“以此收录”时的高精度人名校验。
_HOT_SURNAMES = set(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
    "谢邹喻柏窦章云苏潘葛范彭郎鲁韦昌马苗凤花方俞任袁柳鲍史唐费廉岑薛"
    "雷贺倪汤滕殷罗毕郝邬安常乐于傅皮卞齐康伍余元顾孟平黄和穆萧尹姚邵"
    "汪祁毛狄米贝明臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁杜阮蓝闵席季麻强"
    "贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌霍虞万支柯管卢莫房"
    "裘解应宗丁宣邓郁单杭洪包诸左石崔吉龚程邢裴陆荣翁荀羊惠甄曲封芮靳"
    "松井段富巫乌焦巴弓牧隗山谷车侯全班仰秋仲伊宫宁仇栾甘厉戎祖武符刘"
    "景詹束龙叶幸司韶黎薄印宿白怀蒲邰鄂索咸赖卓蔺屠蒙池乔阴胥能苍双闻"
    "党翟谭贡劳姬申扶堵冉宰郦雍桑桂濮牛寿通边扈燕冀浦尚农温别庄晏柴瞿"
    "阎充慕连茹习宦艾鱼容向古易慎戈廖庾终暨居衡步都耿满弘匡国文寇广禄"
    "阙东欧沃利蔚越隆师巩聂晁勾敖融冷辛简饶空曾沙养鞠须丰巢关蒯相查后"
    "荆红游竺权盖益桓公"
)
_HOT_COMPOUND_SURNAMES = {
    "欧阳", "司马", "上官", "诸葛", "东方", "皇甫", "尉迟", "公孙", "慕容",
    "司徒", "令狐", "夏侯", "长孙", "宇文", "轩辕", "端木", "独孤", "南宫",
}
_HOT_FOREIGN_ENDINGS = set(
    "尔斯特姆森尼卡罗克迪蒂韦德拉基恩娜娃逊顿根坦勒兰奇西隆托普布什茨堡涅洛夫"
    "巴扎娅衣哈提妮雅萨丽热"
)

_HOT_ALERT_GENERIC_TOKENS = {
    "官方", "警方", "法院", "媒体", "网友", "网络", "工作室",
    "男子", "女子", "老人", "外婆", "外公", "母亲", "父亲", "儿子", "女儿",
    "独生女", "独生子", "患者", "家属", "业主", "司机", "学生", "教师", "老师",
    "医生", "护士", "员工", "老板", "租客", "房东", "孩子", "儿童", "婴儿",
    "孕妇", "妻子", "丈夫", "前妻", "前夫", "男友", "女友", "情侣", "夫妻",
    "家人", "亲属", "邻居", "路人", "博主", "网红", "主播", "记者", "律师",
    "警察", "民警", "消防", "保安", "快递员", "外卖员", "保洁", "保姆",
    "大爷", "大妈", "小伙", "姑娘", "少年", "少女", "男童", "女童", "幼童",
    "当事女子", "当事男子", "同事", "同学", "朋友",
}

_HOT_EVENT_SUFFIXES = (
    "事件", "恋情", "风波", "争议", "塌房", "翻车", "爆料", "黑料", "回应",
    "道歉", "官宣", "发文", "被捕", "被查", "被曝", "后续", "始末", "细节", "真相",
)

_HOT_ROLE_PREFIXES = (
    "短剧", "电视剧", "电影", "综艺", "脱口秀", "相声", "音乐剧", "选秀",
)
_HOT_STAR_PREFIXES = ("顶流", "当红", "知名", "实力派", "一线", "新晋", "草根", "网红")
_HOT_ROLE_WORDS = (
    "演员", "歌手", "网红", "主播", "运动员", "球员", "冠军", "导演", "主持人",
    "男星", "女星", "明星", "爱豆", "偶像", "小生", "花旦", "艺人",
    "相声演员", "喜剧演员", "脱口秀演员",
)


_HOT_ALERT_RED_TERMS = {
    "判决", "获刑", "逮捕", "拘留", "吸毒", "贩毒", "性侵", "强奸", "猥亵",
    "偷税", "漏税", "逃税", "辱华", "台独", "港独", "靖国神社", "封杀",
    "下架", "嫖娼", "行政处罚",
}
_HOT_ALERT_ORANGE_TERMS = {
    "立案", "调查", "处罚", "罚款", "起诉", "被捕", "被禁", "封禁", "解约",
    "抵制", "出轨", "家暴", "代孕", "弃养", "学术不端", "学历造假", "诈骗",
    "赌博", "酒驾", "霸凌", "不当言论", "劣迹", "失德", "违法", "犯罪",
    "通报", "黑料", "塌房", "翻车", "指控",
}


def _clean_hot_entity_name(raw: str) -> str:
    name = clean_text(raw)
    for suffix in ("工作室", "方面", "公司", "团队"):
        if name.endswith(suffix) and len(name) - len(suffix) >= 2:
            name = name[: -len(suffix)]
    return name.strip("：:，,。.!！?？ “”\"'")


def _hot_entity_candidates(title: str) -> list[tuple[str, str]]:
    """返回 (候选实体名, 来源类型 person/quote/book)。"""
    text = clean_text(title)
    stripped = re.sub(r"^(?:曝|网曝|网传|传|突发|热搜[：:]?)", "", text)
    patterns = [
        r"^([\u4e00-\u9fa5A-Za-z0-9·]{2,12}?)(?:被|遭|涉嫌|疑似|回应|道歉|发文|官宣|起诉|胜诉|澄清|辟谣|承认|否认|怒斥|工作室|方否认|方回应)",
        r"^([\u4e00-\u9fa5A-Za-z0-9·]{2,12}?)(?:塌房|翻车|出轨|家暴|偷税|逃税|吸毒|嫖娼|被捕|被曝|被指|被禁|封杀|解约)",
        r"^([\u4e00-\u9fa5]{2,4})[：:，,\s]",
    ]
    names: list[tuple[str, str]] = []
    for pattern in patterns:
        match = re.match(pattern, stripped) or re.match(pattern, text)
        if not match:
            continue
        name = _clean_hot_entity_name(match.group(1))
        if name and all(name != existing for existing, _ in names):
            names.append((name, "person"))
    for raw in re.findall(r"[“\"]([\u4e00-\u9fa5A-Za-z0-9·]{2,10})[”\"]", text):
        name = _clean_hot_entity_name(raw)
        if name and all(name != existing for existing, _ in names):
            names.append((name, "quote"))
    for raw in re.findall(r"《([^》]{2,20})》", text):
        name = _clean_hot_entity_name(raw)
        if name and all(name != existing for existing, _ in names):
            names.append((name, "book"))
    return names


def _valid_hot_entity_name(
    name: str, kind: str = "person", relaxed: bool = False
) -> bool:
    max_len = {"person": 12, "quote": 10, "book": 20}.get(kind, 12)
    if not (2 <= len(name) <= max_len):
        return False
    if "某" in name or name in _HOT_ALERT_STOP_NAMES:
        return False
    if any(token in name for token in _HOT_ALERT_GENERIC_TOKENS):
        return False
    if name.endswith(("警方", "官方", "法院", "媒体", "网友")):
        return False
    if re.search(r"[\u4e00-\u9fa5]", name) and re.search(r"\d", name):
        return False
    # 长度限制仅作为无 AI 时的保守兜底；relaxed 模式交由 AI 语义校验。
    if (
        kind == "person"
        and not relaxed
        and re.fullmatch(r"[\u4e00-\u9fa5]+", name)
        and len(name) > 4
    ):
        return False
    return bool(re.search(r"[\u4e00-\u9fa5A-Za-z]", name))


def _trusted_hot_entity(name: str, kind: str) -> bool:
    """“以此收录”直达建档时使用的高精度实体校验。

    仅接受：书籍/作品名、带 IP 后缀的引号词、常见中文姓氏人名、常见音译人名。
    避免把“六张网”“多家车企”“外交部”等标题碎片直接建档。
    """
    if kind == "book":
        return True
    if kind == "quote":
        return bool(re.search(
            r"(剧|综艺|节目|电影|歌曲|游戏|小说|动漫|漫画|季|传|记|团|队|秀|奖|赛|之夜|大会|计划|行动|联盟|宇宙)$",
            name,
        ))
    if name[:2] in _HOT_COMPOUND_SURNAMES:
        return True
    if name[:1] in _HOT_SURNAMES:
        return True
    if 3 <= len(name) <= 5 and name[-1:] in _HOT_FOREIGN_ENDINGS:
        return True
    return False


def _looks_like_person_name(name: str) -> bool:
    """判断名称是否具备人名形态（中文姓氏 / 音译名 / 外文缩写）。"""
    name = (name or "").strip()
    if not (2 <= len(name) <= 12):
        return False
    if "·" in name:
        return 3 <= len(name) <= 16
    if re.fullmatch(r"[A-Za-z][\u4e00-\u9fa5]{1,3}", name):
        return True
    if len(name) <= 4 and (
        name[:2] in _HOT_COMPOUND_SURNAMES or name[:1] in _HOT_SURNAMES
    ):
        return True
    if 3 <= len(name) <= 5 and name[-1] in _HOT_FOREIGN_ENDINGS:
        return True
    return False


def _plausible_hot_entity(name: str, kind: str = "person") -> bool:
    """高精度实体判断：只接受人名形态、作品名或带 IP 后缀的引号词。"""
    if kind == "book":
        return True
    if kind == "quote":
        return _trusted_hot_entity(name, kind)
    return _looks_like_person_name(name) or _trusted_hot_entity(name, kind)


def _hot_negative_terms(title: str) -> list[str]:
    text = clean_text(title)
    return [term for term in _HOT_ALERT_TERMS if term in text]


def _hot_alert_level(terms: list[str], title: str = "", entity_name: str = "") -> str:
    # 本人起诉/报案属于维权行为，不构成该实体自身的负面风险。
    if entity_name and title and _entity_initiated_action(title, entity_name):
        terms = [term for term in terms if term != "起诉"]
    if any(term in _HOT_ALERT_RED_TERMS for term in terms):
        return "red"
    if any(term in _HOT_ALERT_ORANGE_TERMS for term in terms):
        return "orange"
    return "yellow"


def _entity_initiated_action(title: str, entity_name: str) -> bool:
    """判断标题是否为“实体本人起诉/报案”等主动维权，而非被追责。"""
    name = re.escape(clean_text(entity_name))
    if not name:
        return False
    text = clean_text(title)
    return bool(re.match(
        rf"^{name}(?:方|工作室|团队|本人|公司)?(?:已|将|正式)?(?:起诉|状告|报案|报警|维权)",
        text,
    ))


def _resolved_hot_alert_level(
    keyword_level: str | None,
    event_level: str | None,
    entity_level: str | None,
    *,
    event_pending: bool = False,
) -> str:
    """已建档提示优先展示实际定级；队列待处理期间保留关键词预判，避免提前消失。"""
    if event_pending:
        # TRAE 队列尚未返回：事件等级只是规则预判，不能据此隐藏仍在榜的提示。
        return keyword_level if keyword_level in config.LEVEL_ORDER else "yellow"
    if event_level in config.LEVEL_ORDER:
        return event_level
    if entity_level in config.LEVEL_ORDER:
        return entity_level
    return keyword_level if keyword_level in config.LEVEL_ORDER else "yellow"


def _infer_hot_category(title: str) -> str:
    if any(word in title for word in (
        "裁员", "财报", "股价", "市值", "营收", "净利润", "董事长", "CEO",
        "公司", "集团", "银行", "基金", "保险", "地产", "IPO", "上市",
    )):
        return "company"
    if any(word in title for word in ("综艺", "节目", "剧集", "电视剧", "电影", "番剧")):
        return "show"
    if "IP" in title or "ip" in title:
        return "ip"
    return "celebrity"


def extract_entity_from_title(title: str) -> dict[str, Any]:
    """从单条热搜标题中提取名人/IP 名称，供“以此收录”直接建档。"""
    text = clean_text(title or "")
    result: dict[str, Any] = {
        "title": text,
        "entity": "",
        "category": _infer_hot_category(text),
        "status": "not_found",
    }
    if not text:
        return result
    stripped = re.sub(r"^(?:曝|网曝|网传|传|突发|热搜[：:]?)", "", text).strip()
    candidates: list[tuple[str, str]] = []
    for name, kind in _hot_entity_candidates(stripped):
        if name and all(name != existing for existing, _ in candidates):
            candidates.append((name, kind))

    # “短剧顶流刘念事件”这类带身份前缀 / 事件后缀的标题。
    role = "|".join(_HOT_ROLE_PREFIXES)
    star = "|".join(_HOT_STAR_PREFIXES)
    words = "|".join(_HOT_ROLE_WORDS)
    event_suffix = "|".join(_HOT_EVENT_SUFFIXES)
    descriptor = rf"(?:(?:{role})?(?:{star})?(?:{words})?)?"
    match = re.match(
        rf"^{descriptor}([\u4e00-\u9fa5]{{2,4}}?)(?:(?:{event_suffix}))*$",
        stripped,
    )
    if match:
        name = _clean_hot_entity_name(match.group(1))
        if name and all(name != existing for existing, _ in candidates):
            candidates.append((name, "person"))

    ip_hint = any(word in text for word in (
        "游戏", "手游", "动漫", "动画", "IP", "ip", "剧集", "综艺", "节目",
        "电影", "小说", "漫画",
    ))
    for name, kind in candidates:
        if not _valid_hot_entity_name(name, kind):
            continue
        if _plausible_hot_entity(name, kind):
            result.update({"entity": name, "status": "ok"})
            return result
        if ip_hint and kind == "person" and 2 <= len(name) <= 10:
            result.update({"entity": name, "category": "ip", "status": "ok"})
            return result
    return result


async def extract_hot_entity(title: str) -> dict[str, Any]:
    """提取并（API 模式下）用 AI 校验候选实体是否确为名人/IP。"""
    result = extract_entity_from_title(title)
    if result.get("entity"):
        canonical = alias_name_map().get(clean_text(result["entity"]))
        if canonical:
            result["entity"] = canonical
    if not result.get("entity") or config.AI_MODE != "api" or not config.AI_ENABLED:
        return result
    verdict = await ai.validate_hot_entities([{
        "entity_name": result["entity"],
        "title": title,
    }])
    if verdict.get("status") == "ok":
        for item in verdict.get("items") or []:
            if item.get("entity") == result["entity"] and not item.get("valid"):
                result.update({
                    "entity": "",
                    "status": "ai_rejected",
                    "reason": item.get("reason") or "",
                })
                break
    return result


def detect_hot_negative_items(
    items: list[dict[str, Any]], *, relaxed: bool = False
) -> list[dict[str, Any]]:
    """从热搜标题中识别人名/IP 与负面词，输出待建档提示。"""
    results: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in items or []:
        title = clean_text(item.get("title") or "")
        if not title:
            continue
        if rules.is_blocked_title(title, item.get("url"), item.get("source")):
            continue
        terms = _hot_negative_terms(title)
        if not terms:
            continue
        category = _infer_hot_category(title)
        if category == "company":
            continue
        for name, kind in _hot_entity_candidates(title):
            if not _valid_hot_entity_name(name, kind, relaxed=relaxed):
                continue
            if not relaxed and not _plausible_hot_entity(name, kind):
                continue
            key = (name, title)
            if key in seen:
                continue
            seen.add(key)
            risk_terms = terms
            if _entity_initiated_action(title, name):
                risk_terms = [term for term in terms if term != "起诉"]
            results.append({
                "entity_name": name,
                "title": title,
                "url": item.get("url") or "",
                "source": item.get("source") or "",
                "source_key": item.get("source_key") or "",
                "hot_score": str(item.get("hot_score") or ""),
                "rank": item.get("rank"),
                "level": _hot_alert_level(risk_terms, title=title, entity_name=name),
                "matched_terms": risk_terms[:8],
                "category": category,
            })
    return results


def recognize_hot_entities(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """为热搜条目识别候选实体，供“以此收录”直接使用；每条热搜最多一个候选。"""
    results: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    mapping = alias_name_map()
    for item in items or []:
        title = clean_text(item.get("title") or "")
        if not title or title in seen_titles:
            continue
        extracted = extract_entity_from_title(title)
        name = extracted.get("entity") or ""
        if not name:
            continue
        name = mapping.get(name, name)
        seen_titles.add(title)
        results.append({
            "title": title,
            "entity": name,
            "category": extracted.get("category") or _infer_hot_category(title),
            "source": item.get("source") or "",
            "url": item.get("url") or "",
        })
    return results


def _doc_priority(doc: dict[str, Any]) -> tuple[int, str]:
    return (int(doc.get("authority") or 40), doc.get("published_at") or "")


# 区分度高的主题：同日事件必须共享这些主题才可合并（例如税务与私德是两件事）。
# 只认标题中的严格主题，避免正文顺带提及（如“某人的阴阳合同”）阻断同日合并。
_STRICT_TOPICS = {"税务", "学术不端", "体育", "政治敏感", "品牌解约"}


def _topic_sets(title_text: str, body_text: str = "") -> set[str]:
    headline = topic_signature(title_text)
    full = topic_signature(f"{title_text} {body_text}")
    return (full - _STRICT_TOPICS) | (headline & _STRICT_TOPICS)


def _date_close(a: str | None, b: str | None, days: int = 400) -> bool:
    da, db_date = parse_date(a), parse_date(b)
    if not da or not db_date:
        return True
    try:
        return abs((date.fromisoformat(da) - date.fromisoformat(db_date)).days) <= days
    except ValueError:
        return True


def _cluster_docs(docs: list[dict[str, Any]], existing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把文档聚合为事件：事件锚点 + 标题相似度 + 同天同主题 + 时间窗口。"""
    from .textutil import BROAD_ANCHORS

    # 这些锚点指向性极强，同一实体在时间窗口内命中即视为同一事件。
    strong_merge = {"税务", "学术不端", "体育", "政治敏感", "品牌解约"}
    # 这些主题区分度高，不能仅凭“同一天”合并（例如税务与私德是两件事）。
    strict_topics = _STRICT_TOPICS

    clusters: list[dict[str, Any]] = []
    for event in existing:
        clusters.append({
            "event_id": event["id"],
            "title": event["title"],
            "titles": [event["title"]],
            "docs": [],
            "existing": True,
            "fingerprint": event["fingerprint"],
            "anchors": event_anchors(event["title"]),
            "topics": _topic_sets(event["title"]),
            "dates": {event.get("occurred_at")} if event.get("occurred_at") else set(),
        })

    for doc in sorted(docs, key=_doc_priority, reverse=True):
        # 标题锚点为主；摘要仅在强指向锚点（税务/学术/体育/政治/解约）上补充，
        # 避免相关推荐文本把无关标题并入同一事件。
        doc_anchors = event_anchors(doc.get("title") or "")
        doc_anchors |= event_anchors(doc.get("snippet") or "") & strong_merge
        doc_topics = _topic_sets(doc.get("title") or "", doc.get("snippet") or "")
        doc_date = doc.get("published_at")
        best = None
        best_score = 0.0
        for cluster in clusters:
            score = max((similarity(doc["title"], title) for title in cluster["titles"]), default=0.0)
            shared = (doc_anchors & cluster["anchors"]) - BROAD_ANCHORS
            shared_topics = doc_topics & cluster["topics"]
            date_ok = not cluster["dates"] or any(_date_close(doc_date, d, 180) for d in cluster["dates"])
            same_day = bool(doc_date) and any(_date_close(doc_date, d, 1) for d in cluster["dates"])
            same_date = bool(doc_date) and any(
                parse_date(doc_date) == parse_date(d) for d in cluster["dates"]
            )
            if shared and date_ok and (shared & strong_merge or score >= 0.10):
                score = max(score, 0.6)
            elif same_day and score >= 0.22:
                score = max(score, 0.6)
            elif same_date and shared_topics:
                # 舆情爆发期：同一天、同一主题的多篇同质报道合并为一个事件；
                # 税务/学术/体育/政治/解约等强区分主题仍要求双方同主题。
                cluster_strict = cluster["topics"] & strict_topics
                doc_strict = doc_topics & strict_topics
                if (cluster_strict or doc_strict) and not (cluster_strict & doc_topics):
                    pass
                else:
                    score = max(score, 0.6)
            if score > best_score:
                best, best_score = cluster, score
        if best is not None and best_score >= 0.56:
            best["docs"].append(doc)
            best["anchors"] |= doc_anchors
            best["topics"] |= doc_topics
            best["titles"].append(doc["title"])
            if doc_date:
                best["dates"].add(doc_date)
        else:
            clusters.append({
                "event_id": None,
                "title": doc["title"],
                "titles": [doc["title"]],
                "docs": [doc],
                "existing": False,
                "fingerprint": fingerprint(doc["title"]),
                "anchors": doc_anchors,
                "topics": doc_topics,
                "dates": {doc_date} if doc_date else set(),
            })
    return [c for c in clusters if c["docs"]]


def _merge_doc_into_event(
    conn: sqlite3.Connection,
    entity_id: int,
    event_id: int,
    doc: dict[str, Any],
) -> None:
    title = clean_text(doc.get("title"))[:300]
    url = doc.get("url") or ""
    if not title:
        return
    source = doc.get("source") or source_from_url(url)
    authority = int(doc.get("authority") or authority_of(source, url))
    existing = conn.execute(
        "SELECT id FROM documents WHERE entity_id=? AND url=? AND title=?",
        (entity_id, url, title),
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE documents SET event_id=?, snippet=COALESCE(NULLIF(?,''), snippet), fetched_at=? WHERE id=?",
            (event_id, clean_text(doc.get("snippet"))[:600], now_iso(), existing["id"]),
        )
        return
    conn.execute(
        """INSERT OR IGNORE INTO documents
        (event_id, entity_id, title, url, source, source_type, authority, published_at,
         fetched_at, snippet, content, is_primary)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,0)""",
        (
            event_id, entity_id, title, url, source, doc.get("source_type") or "web",
            authority, parse_date(doc.get("published_at")), now_iso(),
            clean_text(doc.get("snippet"))[:600], clean_text(doc.get("content"))[:4000],
        ),
    )


def _refresh_event_primary(conn: sqlite3.Connection, event_id: int) -> None:
    """将事件标题/摘要切换到权威度最高的来源，避免低权威转载成为代表。"""
    docs = conn.execute(
        """SELECT id, title, snippet, authority, published_at, is_primary
        FROM documents WHERE event_id=? ORDER BY authority DESC, id ASC""",
        (event_id,),
    ).fetchall()
    if not docs:
        return
    best = docs[0]
    primary = next((doc for doc in docs if doc["is_primary"]), None)
    best_authority = int(best["authority"] or 0)
    if primary and best["id"] != primary["id"]:
        if best_authority <= int(primary["authority"] or 0):
            return
    if primary and best["id"] == primary["id"]:
        return
    conn.execute("UPDATE documents SET is_primary=0 WHERE event_id=?", (event_id,))
    conn.execute("UPDATE documents SET is_primary=1 WHERE id=?", (best["id"],))
    conn.execute(
        """UPDATE events SET title=?, summary=COALESCE(NULLIF(?,''), summary),
        occurred_at=COALESCE(?, occurred_at), updated_at=? WHERE id=?""",
        (
            clean_text(best["title"])[:300],
            clean_text(best["snippet"])[:1000],
            parse_date(best["published_at"]),
            now_iso(),
            event_id,
        ),
    )


def _same_day_topics_compatible(topics_a: set[str], topics_b: set[str]) -> bool:
    shared = topics_a & topics_b
    if not shared:
        return False
    if (topics_a | topics_b) & _STRICT_TOPICS and not (shared & _STRICT_TOPICS):
        return False
    return True


def _events_are_same(
    a: dict[str, Any],
    b: dict[str, Any],
    topics_a: set[str] | None = None,
    topics_b: set[str] | None = None,
) -> bool:
    """判断两条事件是否指向同一件事（保守口径，避免误合并）。"""
    if a.get("fingerprint") and a.get("fingerprint") == b.get("fingerprint"):
        # 同名事件仍要求时间接近，避免把不同年份的同类事件合并。
        return _date_close(a.get("occurred_at"), b.get("occurred_at"), 120)
    date_a, date_b = parse_date(a.get("occurred_at")), parse_date(b.get("occurred_at"))
    same_date = bool(date_a and date_b and date_a == date_b)
    if not _date_close(a.get("occurred_at"), b.get("occurred_at"), 60):
        return False
    if same_date:
        topics_a = topics_a if topics_a is not None else topic_signature(a.get("title") or "")
        topics_b = topics_b if topics_b is not None else topic_signature(b.get("title") or "")
        if _same_day_topics_compatible(topics_a, topics_b):
            return True
    anchors_a = event_anchors(a.get("title") or "")
    anchors_b = event_anchors(b.get("title") or "")
    shared = (anchors_a & anchors_b) - BROAD_ANCHORS
    score = similarity(a.get("title") or "", b.get("title") or "")
    if shared and score >= 0.32:
        return True
    return score >= 0.72


def _merge_event_into(
    conn: sqlite3.Connection,
    entity_id: int,
    target: dict[str, Any],
    source: dict[str, Any],
) -> None:
    keep_id, drop_id = int(target["id"]), int(source["id"])
    if keep_id == drop_id:
        return
    for doc in conn.execute("SELECT * FROM documents WHERE event_id=?", (drop_id,)).fetchall():
        duplicate = conn.execute(
            "SELECT id FROM documents WHERE entity_id=? AND url=? AND title=? AND id<>?",
            (entity_id, doc["url"], doc["title"], doc["id"]),
        ).fetchone()
        if duplicate:
            conn.execute("DELETE FROM documents WHERE id=?", (doc["id"],))
        else:
            conn.execute("UPDATE documents SET event_id=? WHERE id=?", (keep_id, doc["id"]))
    for row in conn.execute("SELECT tag_id FROM event_tags WHERE event_id=?", (drop_id,)).fetchall():
        conn.execute(
            "INSERT OR IGNORE INTO event_tags(event_id, tag_id) VALUES(?,?)",
            (keep_id, row["tag_id"]),
        )
    conn.execute("DELETE FROM event_tags WHERE event_id=?", (drop_id,))
    for table in ("level_basis", "level_change_log", "ai_tasks", "corrections"):
        conn.execute(f"UPDATE {table} SET event_id=? WHERE event_id=?", (keep_id, drop_id))
    conn.execute("DELETE FROM events WHERE id=?", (drop_id,))
    _refresh_event_primary(conn, keep_id)
    count = conn.execute(
        "SELECT COUNT(*) AS c FROM documents WHERE event_id=?", (keep_id,)
    ).fetchone()["c"]
    conn.execute(
        "UPDATE events SET source_count=?, last_seen_at=?, updated_at=? WHERE id=?",
        (count, now_iso(), now_iso(), keep_id),
    )


def _merge_same_events(conn: sqlite3.Connection, entity_id: int) -> int:
    """AI 判定后合并同一实体的同事件，保留等级更高的一条。"""
    rows = conn.execute(
        "SELECT * FROM events WHERE entity_id=? AND COALESCE(archived_at,'')='' ORDER BY id",
        (entity_id,),
    ).fetchall()
    events = [_event_dict(row) for row in rows]
    if len(events) < 2:
        return 0
    events.sort(
        key=lambda e: (
            grading.level_index(e.get("level")),
            int(e.get("level_score") or 0),
            int(e.get("source_count") or 0),
        ),
        reverse=True,
    )
    kept: list[dict[str, Any]] = []
    merged = 0
    for event in events:
        docs = _event_documents(conn, event["id"])
        title_text = " ".join([
            event.get("title") or "",
            *[doc.get("title") or "" for doc in docs],
        ])
        body_text = " ".join([
            event.get("title") or "",
            *[
                f"{doc.get('title') or ''} {doc.get('snippet') or ''}"
                for doc in docs
            ],
        ])
        topics = _topic_sets(title_text, body_text)
        target_item = next(
            (
                item for item in kept
                if _events_are_same(item["event"], event, item["topics"], topics)
            ),
            None,
        )
        if not target_item:
            kept.append({"event": event, "topics": topics})
            continue
        target = target_item["event"]
        _merge_event_into(conn, entity_id, target, event)
        refreshed = _event_dict(
            conn.execute("SELECT * FROM events WHERE id=?", (target["id"],)).fetchone()
        )
        if refreshed:
            target_item["event"] = refreshed
        target_item["topics"] |= topics
        merged += 1
    if merged:
        conn.execute(
            "UPDATE entities SET event_count=(SELECT COUNT(*) FROM events WHERE entity_id=?), updated_at=? WHERE id=?",
            (entity_id, now_iso(), entity_id),
        )
    return merged


def _event_documents(conn: sqlite3.Connection, event_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM documents WHERE event_id=? ORDER BY authority DESC, id ASC", (event_id,)
    ).fetchall()
    return [dict(r) for r in rows]


def _replace_tags(conn: sqlite3.Connection, event_id: int, texts: list[str]) -> list[str]:
    tags = extract_tags(*texts)
    conn.execute("DELETE FROM event_tags WHERE event_id=?", (event_id,))
    for tag in tags:
        conn.execute("INSERT OR IGNORE INTO tags(name, category) VALUES (?, 'topic')", (tag,))
        tag_row = conn.execute("SELECT id FROM tags WHERE name=?", (tag,)).fetchone()
        if tag_row:
            conn.execute(
                "INSERT OR IGNORE INTO event_tags(event_id, tag_id) VALUES (?,?)",
                (event_id, tag_row["id"]),
            )
    return tags


def _save_basis(conn: sqlite3.Connection, entity_id: int, event_id: int, basis: list[dict[str, Any]]) -> None:
    conn.execute("DELETE FROM level_basis WHERE event_id=?", (event_id,))
    for item in basis:
        conn.execute(
            """INSERT INTO level_basis
            (event_id, entity_id, basis_type, title, source, url, published_at, verified,
             retrieved_at, created_by, created_at)
            VALUES (?,?,?,?,?,?,?,?,?, 'ai_or_rule', ?)""",
            (
                event_id, entity_id, item.get("type") or "media", item.get("title") or "",
                item.get("source") or "", item.get("url") or "", item.get("date") or "",
                1 if item.get("verified") else 0, now_iso(), now_iso(),
            ),
        )


async def _analyze_event(
    entity: dict[str, Any],
    event: dict[str, Any],
    docs: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    if config.AI_MODE == "trae_agent":
        return build_heuristic_facts(entity, docs), {
            "status": "pending_agent",
            "provider": config.AI_PROVIDER_NAME or "TRAE Agent",
            "model": config.AI_AGENT_MODEL,
            "error": "已加入 TRAE Agent 待处理队列",
            "fallback": True,
            "task": ai.build_task(entity, event, docs),
        }
    facts, meta = await ai.analyze_event(entity, event, docs)
    if facts is None:
        facts = build_heuristic_facts(entity, docs)
        meta["fallback"] = True
        return facts, meta
    return facts, meta


def _consolidate_agent_tasks(
    conn: sqlite3.Connection,
    entity: dict[str, Any],
) -> bool:
    """把同一实体待处理事件整理为 TRAE Agent 任务。

    规则：
    - 一个任务只包含一个实体，最多 ai.agent_batch_limit() 条事件，
      同时受 AI_AGENT_PROMPT_BUDGET 提示词长度预算约束；
    - 同一实体最多保留一个 pending 任务，避免每次收录都生成大量单事件任务；
    - 任务与当前批次（按事件ID排序的前 N 条）完全一致时不重建，
      避免冲掉用户已复制的提示词；
    - 超出的部分继续保留 pending 状态，当前任务提交后自动生成下一批。

    返回本实体队列是否有变化（重建 / 删除任务），便于统计重排结果。
    """
    if config.AI_MODE != "trae_agent":
        return False
    entity_id = int(entity["id"])
    pending_ids = [
        int(row["id"])
        for row in conn.execute(
            "SELECT id FROM events WHERE entity_id=? AND ai_status='pending_agent' ORDER BY id",
            (entity_id,),
        ).fetchall()
    ]
    if not pending_ids:
        removed = conn.execute(
            """DELETE FROM ai_tasks
            WHERE entity_id=? AND capability='AI-06' AND status='pending_agent'""",
            (entity_id,),
        ).rowcount
        return bool(removed)
    limit = ai.agent_batch_limit()
    batch_ids = pending_ids[:limit]
    placeholders = ",".join("?" for _ in batch_ids)
    events_by_id = {
        int(row["id"]): _event_dict(row)
        for row in conn.execute(
            f"SELECT * FROM events WHERE id IN ({placeholders})", batch_ids
        ).fetchall()
    }
    docs_by_event: dict[int, list[dict[str, Any]]] = {}
    for row in conn.execute(
        f"SELECT * FROM documents WHERE event_id IN ({placeholders}) "
        "ORDER BY authority DESC, id ASC",
        batch_ids,
    ).fetchall():
        docs_by_event.setdefault(int(row["event_id"]), []).append(dict(row))
    items: list[tuple[dict[str, Any], list[dict[str, Any]]]] = [
        (events_by_id[event_id], docs_by_event[event_id])
        for event_id in batch_ids
        if event_id in events_by_id and docs_by_event.get(event_id)
    ]
    if not items:
        return False
    # 事件数 + 提示词字符数双重裁剪，避免整批复制到 TRAE 时输入超限。
    items = ai.fit_batch_items(entity, items, limit=limit)
    chunk = [int(event["id"]) for event, _ in items]
    rows = conn.execute(
        """SELECT id, event_id, request_meta FROM ai_tasks
        WHERE entity_id=? AND capability='AI-06' AND status='pending_agent'
        ORDER BY id""",
        (entity_id,),
    ).fetchall()
    kept = False
    rebuilt = False
    for row in rows:
        meta = pj(row["request_meta"], {})
        ids: list[int] = []
        for value in meta.get("event_ids") or []:
            try:
                ids.append(int(value))
            except (TypeError, ValueError):
                continue
        if not ids and row["event_id"]:
            ids = [int(row["event_id"])]
        # 去重并保持顺序
        ids = list(dict.fromkeys(ids))
        if ids == chunk and not kept:
            kept = True
            continue
        conn.execute("DELETE FROM ai_tasks WHERE id=?", (row["id"],))
        rebuilt = True
    if kept:
        return rebuilt
    if len(items) == 1:
        event, docs = items[0]
        task = ai.build_task(entity, event, docs)
        request_meta = {
            "batch": True,
            "event_ids": [int(event["id"])],
            "event_id": int(event["id"]),
            **task,
        }
        task_event_id = int(event["id"])
    else:
        task = ai.build_batch_task(entity, items)
        request_meta = {"batch": True, "event_ids": task["event_ids"], **task}
        task_event_id = None
    log_ai_task(
        conn,
        entity_id=entity_id,
        event_id=task_event_id,
        capability="AI-06",
        status="pending_agent",
        provider=config.AI_PROVIDER_NAME or "TRAE Agent",
        model=config.AI_AGENT_MODEL,
        request_meta=request_meta,
        response_json=None,
        error="已加入 TRAE Agent 队列，等待客户端处理",
    )
    return True


def consolidate_pending_agent_tasks() -> int:
    """整理队列：补齐漏建的任务，按最新上限/字符预算重排已有任务。"""
    if config.AI_MODE != "trae_agent":
        return 0
    with db() as conn:
        rows = conn.execute(
            """SELECT DISTINCT entity_id FROM events
            WHERE ai_status='pending_agent' AND entity_id IS NOT NULL"""
        ).fetchall()
        task_rows = conn.execute(
            """SELECT DISTINCT entity_id FROM ai_tasks
            WHERE status='pending_agent' AND entity_id IS NOT NULL"""
        ).fetchall()
    entity_ids = sorted({
        int(row["entity_id"]) for row in [*rows, *task_rows] if row["entity_id"]
    })
    changed = 0
    for entity_id in entity_ids:
        with db() as conn:
            entity = _entity_dict(
                conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
            )
            if not entity:
                continue
            if _consolidate_agent_tasks(conn, entity):
                changed += 1
    return changed


def _apply_event_result(
    conn: sqlite3.Connection,
    entity: dict[str, Any],
    event_id: int,
    facts: dict[str, Any],
    meta: dict[str, Any],
) -> dict[str, Any]:
    old = _event_dict(conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone())
    # AI 若把关联人员/原告误判为本人，用文本主体识别做一次确定性校正。
    if str(facts.get("subject_role") or "unknown") in {"unknown", "self", ""}:
        docs_text = [
            f"{doc.get('title') or ''} {doc.get('snippet') or ''} {doc.get('content') or ''}"
            for doc in _event_documents(conn, event_id)
        ]
        text = " ".join([(old or {}).get("title") or "", (old or {}).get("summary") or "", *docs_text])
        role, note = entity_subject_role(text, entity.get("name") or "", entity.get("aliases") or [])
        if role in {"related", "plaintiff", "victim"}:
            facts = {**facts, "subject_role": role, "subject_note": note}
    result = grading.evaluate_level(entity, facts)
    basis = result.get("levelBasis") or []
    main_a = None
    for fact in sorted(facts.get("A") or [], key=lambda x: x.get("score") or 0, reverse=True):
        main_a = fact.get("code")
        break
    ai_status = facts.get("ai_status") or ("ai" if meta.get("status") == "ok" else "rule_fallback")
    if meta.get("status") == "pending_agent":
        ai_status = "pending_agent"
    if meta.get("status") == "rejudge" and old and old.get("ai_status"):
        # 历史重判只更新规则结果，保留原有 AI/规则来源标记。
        ai_status = old["ai_status"]
    now = now_iso()
    conn.execute(
        """UPDATE events SET
        level=?, level_score=?, red_flag=?, level_basis=?, tainted=?, tainted_basis=?,
        cleared=?, cleared_basis=?, eval_status=?, evidence_at=?, recovery_eligible_at=?,
        decay_type=?, rule_version=?, score_breakdown=?, matched_rules=?, facts=?,
        ai_status=?, basis_due_at=?, updated_at=?
        WHERE id=?""",
        (
            result["level"], result["levelScore"], result["redFlag"], j(basis),
            1 if result["tainted"] else 0, result["taintedBasis"],
            1 if result["cleared"] else 0, j(result.get("clearedBasis") or []),
            result["evalStatus"], result["evidenceAt"], result["recoveryEligibleAt"],
            main_a, result["ruleVersion"], j(result["scoreBreakdown"]),
            j(result["matchedRules"]), j(facts),
            ai_status,
            (datetime.now() + timedelta(days=7)).isoformat(timespec="seconds")
            if result["evalStatus"] == "pending_review" else None,
            now, event_id,
        ),
    )
    _save_basis(conn, entity["id"], event_id, basis)
    texts = [old.get("title") if old else ""]
    for doc in _event_documents(conn, event_id):
        texts.extend([doc.get("title") or "", doc.get("snippet") or ""])
    _replace_tags(conn, event_id, texts)

    if old and old.get("level") != result["level"]:
        log_change(
            conn, entity_id=entity["id"], event_id=event_id,
            from_level=old.get("level"), to_level=result["level"],
            from_score=old.get("level_score"), to_score=result["levelScore"],
            action="upgrade" if grading.level_index(result["level"]) > grading.level_index(old.get("level")) else "downgrade",
            red_flag=result["redFlag"], reason="自动重算", rule_version=result["ruleVersion"],
        )
    return result


def recalc_entity(conn: sqlite3.Connection, entity_id: int) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM events WHERE entity_id=?", (entity_id,)).fetchall()
    events = [_event_dict(r) for r in rows]
    platform_rows = [
        dict(r) for r in conn.execute(
            "SELECT platform, status, matched_count FROM platform_status WHERE entity_id=?",
            (entity_id,),
        ).fetchall()
    ]
    aggregated = grading.aggregate_entity(events, platform_rows=platform_rows)
    override = conn.execute(
        "SELECT level FROM entity_level_override WHERE entity_id=?", (entity_id,)
    ).fetchone()
    effective_level = override["level"] if override else aggregated["level"]
    conn.execute(
        """UPDATE entities SET overall_level=?, overall_level_score=?, red_flag=?, tainted=?,
        tainted_basis=?, cleared=?, eval_status=?, evidence_at=?, recovery_eligible_at=?,
        rule_version=?, event_count=?, updated_at=? WHERE id=?""",
        (
            effective_level, aggregated["levelScore"], aggregated["redFlag"],
            1 if aggregated["tainted"] else 0, aggregated["taintedBasis"],
            1 if aggregated["cleared"] else 0, aggregated["evalStatus"],
            aggregated["evidenceAt"], aggregated["recoveryEligibleAt"],
            aggregated["ruleVersion"], len(events), now_iso(), entity_id,
        ),
    )
    return aggregated


# ---------------------------------------------------------------------------
# 收录主流程
# ---------------------------------------------------------------------------
async def collect_entity(
    *,
    name: str,
    category: str = "celebrity",
    aliases: list[str] | None = None,
    market_scope: str = config.DEFAULT_MARKET_SCOPE,
    mode: str = "collect",
    max_events: int | None = None,
    seed_doc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entity = create_or_get_entity(name, category=category, aliases=aliases, market_scope=market_scope)
    entity_id = entity["id"]
    started = now_iso()
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO collection_runs(entity_id, mode, status, started_at) VALUES (?,?, 'running', ?)",
            (entity_id, mode, started),
        )
        run_id = int(cur.lastrowid)

    stats: dict[str, Any] = {"queries": 0, "docs": 0, "events": 0, "new_events": 0, "ai_ok": 0, "ai_pending": 0, "ai_fallback": 0}
    errors: list[dict[str, str]] = []
    try:
        search = await scrapers.search_web(
            name, overseas=entity.get("market_scope") == "global"
        )
        stats["queries"] = len(search.get("items") or [])
        errors.extend(search.get("errors") or [])
        docs = search.get("items") or []
        if seed_doc and seed_doc.get("title"):
            docs.insert(0, dict(seed_doc))

        try:
            async with scrapers._client() as client:
                bili_docs = await scrapers.bilibili_search(client, name, limit=6)
            docs.extend(bili_docs)
        except Exception as exc:  # noqa: BLE001
            errors.append({"engine": "bilibili_search", "error": str(exc)})

        # 百度网页搜索补充：只跑一条泛负面检索式，降低触发安全验证的概率；
        # 结果仍会在下方按实体名与负面相关性过滤。
        if config.BAIDU_SEARCH_ENABLED:
            try:
                async with scrapers._client() as client:
                    baidu_docs = await scrapers.baidu_search(
                        client, f"{name} 塌房 旧闻 黑料", limit=8
                    )
                docs.extend(baidu_docs)
            except Exception as exc:  # noqa: BLE001
                errors.append({"engine": "baidu_search", "error": str(exc)})

        # 过滤：只保留与实体相关且具有负面/澄清价值的材料
        filtered: list[dict[str, Any]] = []
        seen: set[str] = set()
        aliases_clean = [a for a in (aliases or []) if a]
        for doc in docs:
            is_seed = bool(doc.pop("_seed", False))
            # 管理后台配置的来源 / 关键词屏蔽规则（如 360 图片聚合页）。
            if not is_seed and rules.is_blocked_doc(doc):
                continue
            title_text = clean_text(doc.get("title") or "")
            text = clean_text(title_text + " " + (doc.get("snippet") or ""))
            # 标题必须包含实体名/别名，避免“文中顺带提及”造成误收录。
            # 热搜种子文档由用户主动触发收录，不受标题过滤限制。
            if not is_seed and name not in title_text and not any(alias in title_text for alias in aliases_clean):
                continue
            if not is_seed and not _negative_relevance(text):
                continue
            key = normalize_title(doc.get("title") or "")
            if key and key in seen:
                continue
            seen.add(key)
            doc["authority"] = authority_of(doc.get("source") or "", doc.get("url") or "")
            filtered.append(doc)
        stats["docs"] = len(filtered)

        with db() as conn:
            existing_rows = conn.execute(
                "SELECT id, title, fingerprint FROM events WHERE entity_id=?", (entity_id,)
            ).fetchall()
            existing = [dict(r) for r in existing_rows]
        clusters = _cluster_docs(filtered, existing)
        stats["events"] = len(clusters)

        analysis_targets: list[tuple[int, dict[str, Any]]] = []
        with db() as conn:
            for cluster in clusters:
                docs_for_cluster = cluster["docs"]
                event_id = cluster.get("event_id")
                if event_id is None:
                    main_doc = max(docs_for_cluster, key=_doc_priority)
                    now = now_iso()
                    cur = conn.execute(
                        """INSERT INTO events
                        (entity_id, fingerprint, title, summary, occurred_at, first_seen_at,
                         last_seen_at, source_count, rule_version, created_at, updated_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            entity_id, cluster["fingerprint"], clean_text(main_doc["title"])[:300],
                            clean_text(main_doc.get("snippet"))[:1000],
                            parse_date(main_doc.get("published_at")) or today_iso(),
                            now, now, 0, grading.RULE_VERSION, now, now,
                        ),
                    )
                    event_id = int(cur.lastrowid)
                    stats["new_events"] += 1
                for doc in docs_for_cluster:
                    _merge_doc_into_event(conn, entity_id, event_id, doc)
                _refresh_event_primary(conn, event_id)
                count = conn.execute(
                    "SELECT COUNT(*) AS c FROM documents WHERE event_id=?", (event_id,)
                ).fetchone()["c"]
                conn.execute(
                    "UPDATE events SET source_count=?, last_seen_at=?, updated_at=? WHERE id=?",
                    (count, now_iso(), now_iso(), event_id),
                )
                analysis_targets.append((event_id, {"docs": docs_for_cluster}))

        # 所有事件都至少完成规则兜底定级。
        # TRAE 队列模式不做条数截断：全部事件进入待处理，再由任务合并逻辑分批。
        analysis_targets.sort(key=lambda x: len(x[1]["docs"]), reverse=True)
        limit = max_events or config.AI_MAX_EVENTS
        if config.AI_MODE == "trae_agent":
            ai_targets = analysis_targets
        else:
            ai_targets = analysis_targets[:limit] if config.AI_ENABLED else []

        semaphore = asyncio.Semaphore(2)

        async def analyze_target(event_id: int):
            async with semaphore:
                with db() as conn:
                    event = _event_dict(conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone())
                    docs = _event_documents(conn, event_id)
                if not docs:
                    return event_id, None, {"status": "skipped"}
                facts, meta = await _analyze_event(entity, event, docs)
                return event_id, facts, meta

        ai_results = await asyncio.gather(*(analyze_target(eid) for eid, _ in ai_targets))
        ai_map = {event_id: (facts, meta) for event_id, facts, meta in ai_results}

        with db() as conn:
            for event_id, _ in analysis_targets:
                if event_id in ai_map:
                    facts, meta = ai_map[event_id]
                    if not facts:
                        with db() as inner:
                            event = _event_dict(inner.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone())
                            docs = _event_documents(inner, event_id)
                        facts = build_heuristic_facts(entity, docs) if docs else None
                else:
                    event = _event_dict(conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone())
                    docs = _event_documents(conn, event_id)
                    if not docs:
                        continue
                    facts = build_heuristic_facts(entity, docs)
                    if config.AI_MODE == "rule":
                        meta = {
                            "status": "rule",
                            "error": "仅规则引擎模式，按规则兜底",
                            "fallback": True,
                        }
                    else:
                        meta = {
                            "status": "rule_fallback",
                            "error": "超出单次 AI 批量上限，使用规则兜底",
                            "fallback": True,
                        }
                if not facts:
                    continue
                task_id = log_ai_task(
                    conn, entity_id=entity_id, event_id=event_id, capability="AI-06",
                    status=meta.get("status") or "fallback",
                    provider=meta.get("provider") or (config.AI_PROVIDER_NAME if meta.get("status") == "ok" else "rule-engine"),
                    model=meta.get("model") or "rule-fallback",
                    request_meta={"event_id": event_id, **(meta.get("task") or {})},
                    response_json=meta.get("raw") or facts,
                    error=meta.get("error") or "",
                    latency_ms=int(meta.get("latency_ms") or 0),
                )
                _apply_event_result(conn, entity, event_id, facts, meta)
                if meta.get("status") == "pending_agent":
                    stats["ai_pending"] += 1
                elif meta.get("status") == "ok":
                    stats["ai_ok"] += 1
                else:
                    stats["ai_fallback"] += 1

            _merge_same_events(conn, entity_id)
            _consolidate_agent_tasks(conn, entity)
            recalc_entity(conn, entity_id)
            conn.execute(
                "UPDATE entities SET last_collected_at=? WHERE id=?", (now_iso(), entity_id)
            )
            conn.execute(
                "UPDATE collection_runs SET status='completed', stats=?, finished_at=?, error=? WHERE id=?",
                (j(stats), now_iso(), j(errors), run_id),
            )
    except Exception as exc:  # noqa: BLE001
        with db() as conn:
            conn.execute(
                "UPDATE collection_runs SET status='failed', stats=?, error=?, finished_at=? WHERE id=?",
                (j(stats), str(exc), now_iso(), run_id),
            )
        raise

    await probe_all_platform_status(entity_id, name, aliases)
    refresh_platform_links(entity_id, name)
    return get_entity_detail(entity_id)


def _platform_items(entity_id: int, name: str) -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM platform_status WHERE entity_id=? ORDER BY id", (entity_id,)
        ).fetchall()
    by_key = {r["platform"]: dict(r) for r in rows}
    items = []
    for platform in config.PLATFORMS:
        row = by_key.get(platform["key"]) or {}
        status = row.get("status") or "UNVERIFIED"
        items.append({
            "key": platform["key"],
            "name": platform["name"],
            "kind": platform["kind"],
            "status": status,
            "statusLabel": config.PLATFORM_STATUS_LABELS.get(status, status),
            "url": row.get("url") or platform["url"].format(kw=_quote(name)),
            "method": row.get("method") or "link_only",
            "note": row.get("note") or "",
            "verifiedAt": row.get("verified_at"),
            "evidenceUrl": row.get("evidence_url"),
            "resultCount": int(row.get("result_count") or 0),
            "matchedCount": int(row.get("matched_count") or 0),
            "samples": pj(row.get("samples"), []) or [],
        })
    return items


_RISK_CATEGORY_RULES = (
    ("drug", "涉毒"),
    ("sexual", "性犯罪/性骚扰"),
    ("corruption", "职务犯罪"),
    ("serious_economic", "重大经济犯罪"),
    ("severe_violence", "暴力犯罪"),
    ("tax", "税务违规"),
    ("prostitution", "嫖娼"),
    ("political", "政治/价值观"),
    ("dui", "酒驾"),
    ("academic", "学术不端"),
    ("exam", "考试违规"),
    ("business", "商业违规"),
    ("sports", "体育违规"),
    ("professional", "职业素养"),
    ("moral", "道德失范"),
    ("dishonesty", "失信被执行"),
)

_GENERIC_RISK_DESCS = {
    "一般争议", "已证伪的不实指控", "道德失范", "职业素养", "税务违规",
    "嫖娼", "学术不端", "商业违规", "体育违规", "失信被执行", "违法行为",
    "政治/价值观", "涉毒", "性犯罪/性骚扰", "职务犯罪", "重大经济犯罪",
    "暴力犯罪", "酒驾", "考试违规", "仅舆论批评", "行政处罚/追缴",
}
_POINT_TITLE_BLOCKLIST = (
    "直播", "盘点", "如何评价", "捋一捋", "有趣事", "瓜就这么猛", "相声",
    "段子", "笑傻", "差点", "合集", "解说", "名场面", "恋情", "图片",
    "短视频大全", "视频大全", "警方通报",
)
_CONCLUSION_BLOCKLIST = (
    "爆料", "曝光", "被曝", "网传", "疑似", "涉嫌", "质疑", "甩锅", "推责",
    "为什么", "内幕", "揭秘", "盘点", "始末", "真相", "网友", "猜想", "传闻",
)
_STRONG_CASE_MARKERS = (
    "被判", "判处", "判决", "宣判", "定罪", "有期徒刑", "行政拘留",
    "刑事拘留", "追缴", "处罚决定", "行政处罚", "驳回上诉", "维持原判",
)
_GENERIC_HANDLING_MARKERS = (
    "处罚", "罚款", "通报", "查处", "封禁", "解约", "下架", "道歉", "致歉",
    "终止合作",
)
_MEDIA_LABELS = (
    "今日头条", "网易", "腾讯新闻", "腾讯", "新浪", "搜狐", "B站", "哔哩哔哩",
    "抖音", "百度", "知乎", "澎湃", "凤凰", "爱奇艺", "西瓜视频", "搜狗",
)

_BASIS_PRIORITY = {
    "judgment": 0, "penalty": 1, "official_statement": 2, "central_media": 3,
    "industry_action": 4, "court_win": 5, "official_clear": 6,
    "allegation_withdrawn": 7, "penalty_revoked": 8, "media": 9,
}
_OFFICIAL_BASIS_TYPES = {
    "judgment", "penalty", "official_statement", "central_media", "industry_action",
}
_SOURCE_AUTHORITY = (
    "最高人民法院", "中国法院网", "人民法院", "人民检察院", "纪委监委", "公安", "警方",
    "国家税务总局", "税务局", "市场监管", "文化和旅游", "广电", "证监会",
    "新华社", "央视", "中央电视台", "人民日报", "人民网", "中新网", "中国新闻网",
    "澎湃", "财新", "财经", "中国日报",
)
_CONFIRMED_SIGNALS = (
    "drug_confirmed", "corruption_confirmed", "sexual_conviction",
    "serious_economic_conviction", "severe_violence_conviction",
    "tax_confirmed", "prostitution_confirmed", "political_confirmed",
)


def _source_authority(source: Any) -> int:
    text = str(source or "")
    for index, hint in enumerate(_SOURCE_AUTHORITY):
        if hint in text:
            return index
    return 99
_CONCLUSION_HINTS = (
    "判决", "判处", "宣判", "被判", "获刑", "处罚", "罚款", "追缴", "拘留",
    "通报", "认定", "裁定", "有期徒刑", "封禁", "抵制", "解约", "下架",
    "道歉", "致歉", "终止合作",
)
_STRONG_VERDICT_HINTS = (
    "判处", "判决", "裁定", "罚款", "追缴", "行政拘留", "刑事拘留",
    "有期徒刑", "封禁", "抵制", "解约",
)


def _clean_headline(text: Any, limit: int = 90) -> str:
    text = clean_text(str(text or ""))
    for sep in ("|", "•", "_", "——", " - ", " – "):
        if sep in text:
            text = text.split(sep)[0]
    text = text.strip()
    for prefix in ("热点:", "热点：", "热搜:", "热搜："):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text.strip()[:limit]


def _usable_url(url: Any) -> bool:
    value = str(url or "").strip()
    if not value.lower().startswith(("http://", "https://")):
        return False
    if any(token in value for token in (
        "baike.", "zhidao.", "wenda.", "ai.so.com/search",
        "so.com/link", "sogou.com/link", "baidu.com/link",
    )):
        return False
    return True


def _clean_sentence(sentence: str) -> str:
    for sep in ("?", "？"):
        if sep in sentence:
            sentence = sentence.rsplit(sep, 1)[1]
    sentence = sentence.strip(" _-—|:：")
    for label in _MEDIA_LABELS:
        if sentence.startswith(label):
            sentence = sentence[len(label):].strip(" _-—|:：")
            break
    return sentence


def _source_from_url(url: Any) -> str:
    from urllib.parse import urlparse
    try:
        host = urlparse(str(url or "")).hostname or ""
    except Exception:
        return ""
    return host[4:] if host.startswith("www.") else host


_GENERIC_SOURCES = {"so.com", "sogou", "搜狗", "百度", "baike.so.com", "ai.so.com"}
_GENERIC_AUTHORITY_HINTS = {"公安", "警方"}
_UNTRUSTED_BASIS_TOKENS = (
    "image.so.com", "_360图片", "360图片", "短视频大全", "高清在线观看",
    "百度图片", "视频大全", "图片大全", "so.com/link", "sogou.com/link",
    "baidu.com/link",
)
_OFFICIAL_HANDLING_WORDS = (
    "通报", "处罚", "查处", "判决", "判处", "宣判", "追缴", "罚款",
    "封禁", "下架", "解约", "点名", "定性", "拘留",
)
_PENDING_BASIS_WORDS = ("面临", "涉嫌", "或将", "或被", "传闻", "爆料", "网传")


def _is_trustworthy_basis(item: dict[str, Any]) -> bool:
    """过滤图片/视频聚合结果，避免把搜索抓取页当作官方依据。"""
    text = " ".join(
        str(item.get(key) or "") for key in ("source", "title", "url")
    ).lower()
    if any(token.lower() in text for token in _UNTRUSTED_BASIS_TOKENS):
        return False
    return not rules.is_blocked_doc(item)


def _basis_has_official_handling(item: dict[str, Any]) -> bool:
    """官方依据必须体现“已处理”，排除“面临处罚/涉嫌”等未定案标题。"""
    title = _clean_headline(item.get("title"), 120)
    if not title:
        return False
    if any(word in title for word in _PENDING_BASIS_WORDS):
        return False
    return any(word in title for word in _OFFICIAL_HANDLING_WORDS)


def _basis_url_ok(item: dict[str, Any]) -> bool:
    url = str(item.get("url") or "").strip()
    return not url or _usable_url(url)


def _display_source(item: dict[str, Any]) -> str:
    """从来源字段、标题或摘要中还原可读的来源机构。"""
    source = str(item.get("source") or "").strip()
    title = str(item.get("title") or "")
    snippet = str(item.get("snippet") or "") + " " + str(item.get("content") or "")
    if source:
        for hint in _SOURCE_AUTHORITY:
            if hint in source:
                return hint
    for hint in _SOURCE_AUTHORITY:
        if hint in _GENERIC_AUTHORITY_HINTS:
            continue
        if hint in title:
            return hint
    if not source or source in _GENERIC_SOURCES:
        for hint in _SOURCE_AUTHORITY:
            if hint in _GENERIC_AUTHORITY_HINTS:
                continue
            if hint in snippet:
                return hint
    for label in _MEDIA_LABELS:
        if label in source or label in title:
            return label
    if source and source not in _GENERIC_SOURCES:
        return source
    return _source_from_url(item.get("url"))


def _conclusion_sentence(
    docs: list[dict[str, Any]], name: str = ""
) -> tuple[str, dict[str, Any]]:
    ordered = sorted(
        docs,
        key=lambda d: (
            0 if d.get("is_primary") else 1,
            _source_authority(str(d.get("source") or "")),
        ),
    )
    candidates: list[tuple[int, str, dict[str, Any]]] = []
    for doc in ordered:
        if not _usable_url(doc.get("url")):
            continue
        authority = _source_authority(str(doc.get("source") or ""))
        for field in ("snippet", "content"):
            raw = clean_text(str(doc.get(field) or ""))
            if not raw:
                continue
            for sentence in re.split(r"[。！？；!?\n]|\s+\.|\.(?=\D)", raw):
                sentence = sentence.strip()
                if not (6 <= len(sentence) <= 120):
                    continue
                if "•" in sentence or sentence.startswith(("热点:", "热点：", "热搜:", "热搜：")):
                    continue
                if not any(h in sentence for h in _CONCLUSION_HINTS):
                    continue
                strong = any(marker in sentence for marker in _STRONG_CASE_MARKERS)
                if not strong and any(word in sentence for word in _CONCLUSION_BLOCKLIST):
                    continue
                score = 0
                if name and name in sentence:
                    score += 4
                if strong:
                    score += 3
                elif any(marker in sentence for marker in _GENERIC_HANDLING_MARKERS):
                    score += 1
                if authority < len(_SOURCE_AUTHORITY):
                    score += 3
                candidates.append((score, sentence, doc))
    if not candidates:
        return "", {}
    candidates.sort(key=lambda item: item[0], reverse=True)
    best = candidates[0]
    if name and name not in best[1]:
        return "", {}
    return _clean_sentence(best[1]), best[2]


def _tag_category_chips(
    events: list[dict[str, Any]], seen: set[str]
) -> list[dict[str, str]]:
    """把事件标签（如「耽美」）转成档案卡片的类别标签，规则可在后台调整。"""
    chips: list[dict[str, str]] = []
    tag_rules_cfg = rules.tag_rules()
    for event in events:
        tags = [str(tag) for tag in (event.get("tags") or [])]
        facts = event.get("facts") or {}
        text = " ".join([
            str(event.get("title") or ""),
            " ".join(tags),
            " ".join(
                str(item.get("desc") or "")
                for item in (facts.get("A") or []) + (facts.get("B") or [])
            ),
        ])
        for rule in tag_rules_cfg:
            if not rule.get("enabled"):
                continue
            label = str(rule.get("label") or "")
            if not label or label in seen or any(chip["label"] == label for chip in chips):
                continue
            if label in tags or any(word and word in text for word in (rule.get("keywords") or [])):
                chips.append({"label": label, "level": "yellow"})
        if len(chips) >= 4:
            break
    return chips


def _build_risk_profile(entity: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    """按核查表口径生成档案卡片的类别标签、风险点与官方结论摘要。"""
    if not events:
        return {}
    overall = entity.get("overall_level") or "blue"

    def event_key(event: dict[str, Any]) -> tuple[int, str]:
        return (
            grading.level_index(event.get("level")),
            str(event.get("evidence_at") or event.get("occurred_at") or ""),
        )

    ordered = sorted(events, key=event_key, reverse=True)
    top_events = [e for e in ordered if e.get("level") == overall] or ordered[:1]

    categories: list[dict[str, str]] = []
    seen: set[str] = set()
    for event in top_events:
        signals = grading._fact_risk_signals(event.get("facts") or {})
        title = str(event.get("title") or "")
        for key, label in _RISK_CATEGORY_RULES:
            chip_label = label
            # 税务/嫖娼仅展示“已确认”类别，避免把传闻、段子算进去；
            # 未确认但确有税务争议标题的，降级为“税务争议”关注标签。
            if key in {"tax", "prostitution"}:
                hit = bool(signals.get(f"{key}_confirmed"))
                if not hit and key == "tax" and signals.get("tax"):
                    if any(word in title for word in ("税务", "偷税", "逃税", "涉税")) and not any(
                        word in title for word in ("差点", "相声", "段子", "调侃")
                    ):
                        hit = True
                        chip_label = "税务争议"
            else:
                hit = signals.get(key)
            if hit and chip_label not in seen:
                if chip_label == "税务争议" and "税务违规" in seen:
                    continue
                seen.add(chip_label)
                tone = event.get("level") if event.get("level") in {"red", "orange", "yellow"} else "yellow"
                if chip_label == "税务争议":
                    tone = "yellow"
                categories.append({"label": chip_label, "level": tone})
        if len(categories) >= 6:
            break
    categories.extend(_tag_category_chips(top_events, seen))
    if overall == "blue" and any((e.get("facts") or {}).get("cleared") for e in top_events):
        categories.append({"label": "已澄清", "level": "blue"})

    def point_priority(event: dict[str, Any]) -> tuple[int, int, int, str]:
        signals = grading._fact_risk_signals(event.get("facts") or {})
        official = any(
            isinstance(b, dict)
            and str(b.get("type") or "") in _OFFICIAL_BASIS_TYPES
            and _is_trustworthy_basis(b)
            and _basis_has_official_handling(b)
            for b in (event.get("level_basis") or [])
        )
        confirmed = any(signals.get(key) for key in _CONFIRMED_SIGNALS)
        return (
            1 if event.get("red_flag") else 0,
            1 if official else 0,
            1 if confirmed else 0,
            str(event.get("evidence_at") or event.get("occurred_at") or ""),
        )

    points: list[str] = []
    for event in sorted(top_events, key=point_priority, reverse=True):
        title = _clean_headline(event.get("title"))
        if any(token in title for token in _POINT_TITLE_BLOCKLIST):
            continue
        facts = event.get("facts") or {}
        descs = [
            str(item.get("desc") or "").strip()
            for item in (facts.get("A") or []) + (facts.get("B") or [])
        ]
        descs = [d for d in descs if d and d not in _GENERIC_RISK_DESCS]
        point = descs[0] if descs else title
        if point and point not in points:
            points.append(point[:90])
        if len(points) >= 3:
            break
    if not points:
        points = [
            p for p in (_clean_headline(e.get("title")) for e in top_events[:3]) if p
        ]

    name = str(entity.get("name") or "")
    all_top_docs = [d for event in top_events for d in (event.get("documents") or [])]
    conclusion, conclusion_doc = _conclusion_sentence(all_top_docs, name)

    official_basis: tuple[dict[str, Any], dict[str, Any]] | None = None
    for event in top_events:
        for basis in (event.get("level_basis") or []):
            if (
                isinstance(basis, dict)
                and str(basis.get("type") or "") in _OFFICIAL_BASIS_TYPES
                and _is_trustworthy_basis(basis)
                and _basis_url_ok(basis)
                and _basis_has_official_handling(basis)
            ):
                official_basis = (event, basis)
                break
        if official_basis:
            break

    basis_type = ""
    source_org = ""
    source_url = ""
    status_date = ""
    official_conclusion = False
    if official_basis:
        best_event, item = official_basis
        basis_type = str(item.get("type") or "")
        source_org = _display_source(item)
        source_url = str(item.get("url") or "")
        status_date = str(
            item.get("date") or best_event.get("evidence_at")
            or best_event.get("occurred_at") or ""
        )[:10]
        title = _clean_headline(item.get("title"), 120)
        if title and not any(word in title for word in _CONCLUSION_BLOCKLIST):
            conclusion = title
            conclusion_doc = {}
            official_conclusion = True
    if conclusion_doc and not official_conclusion:
        source_org = _display_source(conclusion_doc) or source_org
        source_url = str(conclusion_doc.get("url") or source_url)
        status_date = str(conclusion_doc.get("published_at") or status_date)[:10]
        if not status_date:
            for event in top_events:
                if any(doc is conclusion_doc for doc in (event.get("documents") or [])):
                    status_date = str(
                        event.get("evidence_at") or event.get("occurred_at") or ""
                    )[:10]
                    break
    if not source_url:
        for event in top_events:
            for item in (event.get("level_basis") or []) + (event.get("documents") or []):
                if not isinstance(item, dict):
                    continue
                item_url = str(item.get("url") or "")
                if _usable_url(item_url):
                    source_org = _display_source(item)
                    source_url = item_url
                    status_date = status_date or str(
                        item.get("date") or item.get("published_at")
                        or event.get("evidence_at") or event.get("occurred_at") or ""
                    )[:10]
                    break
            if source_url:
                break
    if not status_date:
        status_date = str(
            ordered[0].get("evidence_at") or ordered[0].get("occurred_at") or ""
        )[:10]

    any_cleared = any(bool((e.get("facts") or {}).get("cleared")) for e in ordered)
    any_confirmed = any(
        any(grading._fact_risk_signals(e.get("facts") or {}).get(key) for key in _CONFIRMED_SIGNALS)
        for e in top_events
    )
    if overall == "blue" and any_cleared:
        case_status = "已澄清"
    elif basis_type in _OFFICIAL_BASIS_TYPES or any(e.get("red_flag") for e in top_events):
        case_status = "已定案"
    elif any_confirmed:
        case_status = "已定案"
    else:
        case_status = "持续关注"
    if case_status == "持续关注" and not any_confirmed and basis_type not in _OFFICIAL_BASIS_TYPES:
        conclusion = ""
    if not conclusion_doc and basis_type not in _OFFICIAL_BASIS_TYPES and not any_confirmed:
        conclusion = ""

    if not source_org and source_url:
        source_org = _source_from_url(source_url)

    return {
        "categories": categories,
        "mainRiskPoints": points,
        "officialConclusion": conclusion,
        "statusDate": status_date,
        "caseStatus": case_status,
        "sourceOrg": source_org,
        "sourceUrl": source_url,
    }


def get_entity_detail(entity_id: int, *, visitor: bool = False) -> dict[str, Any]:
    entity = get_entity(entity_id)
    if not entity:
        raise KeyError("实体不存在")
    with db() as conn:
        event_rows = conn.execute(
            "SELECT * FROM events WHERE entity_id=? ORDER BY COALESCE(occurred_at, first_seen_at) DESC, id DESC",
            (entity_id,),
        ).fetchall()
        events = []
        for row in event_rows:
            event = _event_dict(row)
            docs = _event_documents(conn, event["id"])
            for doc in docs:
                doc["is_primary"] = bool(doc.get("is_primary"))
            event["documents"] = docs
            tag_rows = conn.execute(
                """SELECT t.name FROM tags t JOIN event_tags et ON et.tag_id=t.id
                WHERE et.event_id=? ORDER BY t.id""",
                (event["id"],),
            ).fetchall()
            event["tags"] = [r["name"] for r in tag_rows]
            event["levelLabel"] = config.LEVEL_LABELS.get(event.get("level"), event.get("level"))
            events.append(event)
        logs = [dict(r) for r in conn.execute(
            "SELECT * FROM level_change_log WHERE entity_id=? ORDER BY id DESC LIMIT 50", (entity_id,)
        ).fetchall()]
        ai_tasks = [dict(r) for r in conn.execute(
            "SELECT id, capability, status, provider, model, error, latency_ms, created_at "
            "FROM ai_tasks WHERE entity_id=? ORDER BY id DESC LIMIT 20", (entity_id,)
        ).fetchall()]
        runs = [dict(r) for r in conn.execute(
            "SELECT * FROM collection_runs WHERE entity_id=? ORDER BY id DESC LIMIT 5", (entity_id,)
        ).fetchall()]
        override_row = conn.execute(
            "SELECT * FROM entity_level_override WHERE entity_id=?", (entity_id,)
        ).fetchone()

    platforms = _platform_items(entity_id, entity["name"])
    entity = dict(entity)
    entity["levelOverride"] = dict(override_row) if override_row else None
    entity["levelLabel"] = config.LEVEL_LABELS.get(entity.get("overall_level"), entity.get("overall_level"))
    entity["platforms"] = platforms
    entity["events"] = events
    entity["riskProfile"] = _build_risk_profile(entity, events)
    entity["logs"] = logs
    entity["aiTasks"] = ai_tasks
    entity["runs"] = runs
    entity["aiStatus"] = ai.status()
    entity["ruleVersion"] = grading.RULE_VERSION
    entity["sourceStatuses"] = [
        {"key": key, "name": value["name"], "available": value["available"], "note": value["note"]}
        for key, value in config.SOURCES.items()
    ]

    if visitor:
        entity.pop("taintedBasis", None)
        entity["tainted"] = bool(entity.get("tainted"))
        for event in entity["events"]:
            event.pop("taintedBasis", None)
            event.pop("levelScore", None)
            event.pop("facts", None)
            event["redFlagLabel"] = grading.RED_FLAGS.get(event.get("red_flag") or "", "官方定性/司法判决")
    return entity


def update_entity(entity_id: int) -> dict[str, Any]:
    entity = get_entity(entity_id)
    if not entity:
        raise KeyError("实体不存在")
    return {"entity": entity}


# ---------------------------------------------------------------------------
# 热搜
# ---------------------------------------------------------------------------
def _heuristic_hot_entities(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    seen = set()
    patterns = [
        r"^([\u4e00-\u9fa5]{2,4})(?:被|涉嫌|回应|道歉|塌房|翻车|官宣|发文|起诉|胜诉|澄清|辟谣)",
        r"^([\u4e00-\u9fa5]{2,4})[：:，,\s]",
    ]
    for item in items[:40]:
        title = clean_text(item.get("title"))
        for pattern in patterns:
            match = re.match(pattern, title)
            if match:
                name = match.group(1)
                if name not in seen and len(name) >= 2:
                    seen.add(name)
                    results.append({
                        "title": title, "entity": name, "category": "celebrity",
                        "source": item.get("source"), "url": item.get("url"),
                    })
                break
    return results


IMPLEMENTED_HOT_SOURCES = [
    "weibo", "weibo_ent", "zhihu", "douyin", "xiaohongshu",
    "baidu_hot", "toutiao_hot", "bilibili_hot",
]

_hot_scan_lock = asyncio.Lock()
_hot_scheduler_task: asyncio.Task | None = None
_hot_scheduler_last_run: str | None = None
_hot_scheduler_last_error = ""


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _next_fetch_at(last_fetch_at: str | None, interval: int, enabled: bool) -> str | None:
    if not enabled:
        return None
    base = _parse_iso(last_fetch_at)
    if base is None:
        return now_iso()
    return (base + timedelta(minutes=interval)).isoformat(timespec="seconds")


def _source_interval(meta: dict[str, Any], row: dict[str, Any] | None = None) -> int:
    default = int(meta.get("default_interval") or config.HOT_DEFAULT_INTERVAL)
    value = default
    if row and row.get("interval_minutes") is not None:
        value = int(row["interval_minutes"])
    return max(config.HOT_MIN_INTERVAL, min(config.HOT_MAX_INTERVAL, value))


def _ensure_hot_source_rows(conn: sqlite3.Connection) -> None:
    weibo_row = conn.execute(
        "SELECT interval_minutes FROM hot_source_config WHERE source_key='weibo'"
    ).fetchone()
    weibo_interval = int(weibo_row["interval_minutes"]) if weibo_row else None
    for key in IMPLEMENTED_HOT_SOURCES:
        meta = config.SOURCES.get(key, {})
        interval = _source_interval(meta)
        if key == "weibo_ent" and weibo_interval:
            interval = weibo_interval
        conn.execute(
            """INSERT OR IGNORE INTO hot_source_config
            (source_key, enabled, interval_minutes, updated_at)
            VALUES (?,?,?,?)""",
            (
                key,
                1 if meta.get("available") else 0,
                interval,
                now_iso(),
            ),
        )
        if key == "weibo_ent" and weibo_interval:
            conn.execute(
                """UPDATE hot_source_config SET interval_minutes=?, updated_at=?
                WHERE source_key=? AND interval_minutes != ?""",
                (weibo_interval, now_iso(), key, weibo_interval),
            )


_HOT_SETTINGS_KEY = "hot.scanSettings"


def hot_scan_settings() -> dict[str, Any]:
    """抓取监测的全局设置：定时抓取开关与自动建档策略（数据库持久化）。"""
    data: dict[str, Any] = {
        "enabled": True,
        "autoArchive": bool(config.HOT_ALERT_AUTO_COLLECT),
        "autoArchiveLimit": int(config.HOT_ALERT_MAX_ARCHIVES),
        "source": "default",
        "updatedAt": None,
    }
    try:
        with db() as conn:
            row = conn.execute(
                "SELECT value, updated_at FROM app_settings WHERE key=?", (_HOT_SETTINGS_KEY,)
            ).fetchone()
    except Exception:  # noqa: BLE001 - 数据库未就绪时回退默认值
        return data
    if not row:
        return data
    raw = pj(row["value"], {})
    if isinstance(raw, dict):
        if "enabled" in raw:
            data["enabled"] = bool(raw["enabled"])
        if "autoArchive" in raw:
            data["autoArchive"] = bool(raw["autoArchive"])
        try:
            data["autoArchiveLimit"] = max(
                1, min(20, int(raw.get("autoArchiveLimit", data["autoArchiveLimit"])))
            )
        except (TypeError, ValueError):
            pass
        data["source"] = "database"
        data["updatedAt"] = row["updated_at"]
    return data


def save_hot_scan_settings(payload: dict[str, Any]) -> dict[str, Any]:
    current = hot_scan_settings()
    limit_raw = payload.get("autoArchiveLimit", current["autoArchiveLimit"])
    try:
        limit = int(limit_raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("单次自动建档上限需为 1-20 的整数") from exc
    if not (1 <= limit <= 20):
        raise ValueError("单次自动建档上限需为 1-20 的整数")
    data = {
        "enabled": bool(payload.get("enabled", current["enabled"])),
        "autoArchive": bool(payload.get("autoArchive", current["autoArchive"])),
        "autoArchiveLimit": limit,
    }
    with db() as conn:
        conn.execute(
            """INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,?)
            ON CONFLICT(key) DO UPDATE SET
                value=excluded.value, updated_at=excluded.updated_at""",
            (_HOT_SETTINGS_KEY, j(data), now_iso()),
        )
    return hot_scan_settings()


async def scan_hot(
    ai_recognize: bool = False,
    *,
    source_keys: list[str] | None = None,
    trigger: str = "manual",
) -> dict[str, Any]:
    async with _hot_scan_lock:
        configured = hot_source_config()
        enabled_sources = [item["key"] for item in configured if item["enabled"]]
        targets = (
            enabled_sources if source_keys is None
            else [key for key in source_keys if key in IMPLEMENTED_HOT_SOURCES]
        )
        if not targets:
            raise scrapers.SourceError("没有启用任何热搜抓取源")
        scan_id = uuid.uuid4().hex[:12]
        started_at = now_iso()
        with db() as conn:
            _ensure_hot_source_rows(conn)
            conn.execute(
                """INSERT INTO hot_scans(scan_id, source_key, trigger, status, started_at)
                VALUES (?,?,?,'running',?)""",
                (scan_id, targets[0] if len(targets) == 1 else None, trigger, started_at),
            )
        try:
            result = await scrapers.scan_hot_boards(targets)
        except Exception as exc:  # noqa: BLE001
            with db() as conn:
                conn.execute(
                    "UPDATE hot_scans SET status='failed', error=?, finished_at=? WHERE scan_id=?",
                    (str(exc), now_iso(), scan_id),
                )
            raise
        fetched_at = result["fetched_at"]
        by_source = Counter(
            item.get("source_key") or item.get("source") or "" for item in result["items"]
        )
        error_by_key = {
            item.get("source_key"): item for item in result["errors"] if item.get("source_key")
        }
        stats = {
            "bySource": dict(by_source),
            "enabledSources": enabled_sources,
            "targets": targets,
            "trigger": trigger,
        }
        # 先抽取候选实体；配置了 OpenAI 兼容接口时用 AI 语义校验名称，
        # 避免仅凭字符长度把“女童住院”这类新闻当事人误判为名人/IP。
        candidates = detect_hot_negative_items(result["items"])
        ai_validation: dict[str, Any] = {"status": "disabled"}
        if config.AI_MODE == "api" and config.AI_ENABLED:
            relaxed_candidates = detect_hot_negative_items(result["items"], relaxed=True)
            ai_validation = await ai.validate_hot_entities(relaxed_candidates)
            if ai_validation.get("status") == "ok":
                verdicts = {
                    str(item.get("entity") or ""): bool(item.get("valid"))
                    for item in ai_validation.get("items") or []
                }
                candidates = [
                    candidate
                    for candidate in relaxed_candidates
                    if verdicts.get(candidate["entity_name"], True)
                ]
        candidates = _canonicalize_candidates(candidates)
        stats["aiValidation"] = ai_validation.get("status")
        stats["candidateCount"] = len(candidates)
        with db() as conn:
            _ensure_hot_source_rows(conn)
            for item in result["items"]:
                conn.execute(
                    """INSERT INTO hot_items
                    (scan_id, source, board, rank, title, url, hot_score, raw_json, fetched_at)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        scan_id, item.get("source") or "", item.get("board") or "",
                        item.get("rank"), item.get("title") or "", item.get("url") or "",
                        item.get("hot_score") or "", j(item), fetched_at,
                    ),
                )
            new_alert_ids = _record_hot_alerts(conn, scan_id, candidates)
            for key in targets:
                error = error_by_key.get(key)
                count = by_source.get(key, 0)
                status = "partial" if error and count else ("failed" if error else "ok")
                conn.execute(
                    """UPDATE hot_source_config SET
                    last_fetch_at=?, last_status=?, last_item_count=?, last_error=?, updated_at=?
                    WHERE source_key=?""",
                    (
                        fetched_at, status, count,
                        (error or {}).get("error") or "", now_iso(), key,
                    ),
                )
            conn.execute(
                """UPDATE hot_scans SET status='completed', item_count=?, error_count=?, stats=?,
                errors=?, finished_at=? WHERE scan_id=?""",
                (
                    len(result["items"]), len(result["errors"]), j(stats),
                    j(result["errors"]), now_iso(), scan_id,
                ),
            )
        recognition = {"items": recognize_hot_entities(result["items"]), "status": "heuristic"}
        if ai_recognize and config.AI_ENABLED:
            recognition = await ai.extract_hot_entities([x["title"] for x in result["items"]])
        settings = hot_scan_settings()
        if settings["autoArchive"] and new_alert_ids:
            _schedule_hot_alert_archive(
                new_alert_ids[: int(settings["autoArchiveLimit"])]
            )
        return {
            "scanId": scan_id,
            "fetchedAt": fetched_at,
            "items": result["items"],
            "errors": result["errors"],
            "recognition": recognition,
            "alerts": list_hot_alerts(20),
            "alertStats": hot_alert_stats(),
            "sources": hot_source_config(),
        }


def hot_source_config() -> list[dict[str, Any]]:
    with db() as conn:
        rows = {
            row["source_key"]: dict(row)
            for row in conn.execute("SELECT * FROM hot_source_config").fetchall()
        }
    items = []
    for key in IMPLEMENTED_HOT_SOURCES:
        meta = config.SOURCES.get(key, {"name": key, "note": ""})
        row = rows.get(key)
        interval = _source_interval(meta, row)
        enabled = bool(row["enabled"]) if row else bool(meta.get("available"))
        last_fetch_at = row.get("last_fetch_at") if row else None
        items.append({
            "key": key,
            "name": meta.get("name") or key,
            "enabled": enabled,
            "available": bool(meta.get("available")),
            "intervalMinutes": interval,
            "defaultIntervalMinutes": int(meta.get("default_interval") or config.HOT_DEFAULT_INTERVAL),
            "note": meta.get("note") or "",
            "updatedAt": row.get("updated_at") if row else None,
            "lastFetchAt": last_fetch_at,
            "lastStatus": row.get("last_status") if row else None,
            "lastItemCount": int(row.get("last_item_count") or 0) if row else 0,
            "lastError": (row.get("last_error") or "") if row else "",
            "nextFetchAt": _next_fetch_at(last_fetch_at, interval, enabled),
        })
    return items


def set_hot_source_config(
    source_key: str,
    *,
    enabled: bool | None = None,
    interval_minutes: int | None = None,
) -> list[dict[str, Any]]:
    if source_key not in IMPLEMENTED_HOT_SOURCES:
        raise ValueError("不支持的热搜源")
    if interval_minutes is not None:
        interval_minutes = int(interval_minutes)
        if not (config.HOT_MIN_INTERVAL <= interval_minutes <= config.HOT_MAX_INTERVAL):
            raise ValueError(
                f"抓取间隔需在 {config.HOT_MIN_INTERVAL}-{config.HOT_MAX_INTERVAL} 分钟之间"
            )
    meta = config.SOURCES.get(source_key, {})
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM hot_source_config WHERE source_key=?", (source_key,)
        ).fetchone()
        current_enabled = bool(row["enabled"]) if row else bool(meta.get("available"))
        current_interval = _source_interval(meta, dict(row) if row else None)
        new_enabled = current_enabled if enabled is None else bool(enabled)
        new_interval = current_interval if interval_minutes is None else interval_minutes
        conn.execute(
            """INSERT INTO hot_source_config(source_key, enabled, interval_minutes, updated_at)
            VALUES (?,?,?,?)
            ON CONFLICT(source_key) DO UPDATE SET
                enabled=excluded.enabled,
                interval_minutes=excluded.interval_minutes,
                updated_at=excluded.updated_at""",
            (source_key, 1 if new_enabled else 0, new_interval, now_iso()),
        )
        if source_key == "weibo":
            conn.execute(
                """UPDATE hot_source_config SET interval_minutes=?, updated_at=?
                WHERE source_key='weibo_ent'""",
                (new_interval, now_iso()),
            )
    return hot_source_config()


def set_hot_source_enabled(source_key: str, enabled: bool) -> list[dict[str, Any]]:
    return set_hot_source_config(source_key, enabled=enabled)


def hot_scheduler_status() -> dict[str, Any]:
    settings = hot_scan_settings()
    if not settings["enabled"]:
        schedule_source = "disabled"
    elif config.HOT_SCHEDULER_ENABLED:
        schedule_source = "container"
    else:
        # 容器内调度被环境变量关闭时，生产环境由 GitHub Actions 定时任务
        # 直接连数据库执行 scripts/hot_scan_once.py。
        schedule_source = "external"
    return {
        "enabled": bool(config.HOT_SCHEDULER_ENABLED),
        "running": bool(_hot_scheduler_task and not _hot_scheduler_task.done()),
        "tickSeconds": config.HOT_SCHEDULER_TICK,
        "lastRunAt": _hot_scheduler_last_run,
        "lastError": _hot_scheduler_last_error,
        "scheduleSource": schedule_source,
        "settings": settings,
    }


async def run_due_hot_scans() -> dict[str, Any]:
    """检查各源是否到期，将到期且启用的源合并为一次抓取。"""
    global _hot_scheduler_last_run, _hot_scheduler_last_error
    if not hot_scan_settings()["enabled"]:
        return {"triggered": [], "disabled": True}
    now = datetime.now(timezone.utc)
    due: list[str] = []
    for item in hot_source_config():
        if not item["enabled"]:
            continue
        if not item.get("lastFetchAt"):
            due.append(item["key"])
            continue
        next_at = _parse_iso(item.get("nextFetchAt"))
        if next_at is None or next_at <= now:
            due.append(item["key"])
    if not due:
        return {"triggered": []}
    try:
        result = await scan_hot(source_keys=due, trigger="scheduled")
        _hot_scheduler_last_run = now_iso()
        _hot_scheduler_last_error = ""
        return {
            "triggered": due,
            "scanId": result.get("scanId"),
            "items": len(result.get("items") or []),
        }
    except Exception as exc:  # noqa: BLE001
        _hot_scheduler_last_error = str(exc)
        raise


async def _hot_scheduler_loop() -> None:
    while True:
        try:
            await run_due_hot_scans()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(config.HOT_SCHEDULER_TICK)


def start_hot_scheduler() -> None:
    global _hot_scheduler_task
    if not config.HOT_SCHEDULER_ENABLED:
        return
    if _hot_scheduler_task and not _hot_scheduler_task.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _hot_scheduler_task = loop.create_task(_hot_scheduler_loop())


async def stop_hot_scheduler() -> None:
    global _hot_scheduler_task
    task = _hot_scheduler_task
    _hot_scheduler_task = None
    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def hot_scan_history(limit: int = 20) -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM hot_scans ORDER BY id DESC LIMIT ?",
            (max(1, min(limit, 100)),),
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["stats"] = pj(item.get("stats"), {})
        item["errors"] = pj(item.get("errors"), [])
        items.append(item)
    return items


# 热搜榜展示顺序：微博固定首位，其余保持产品既定顺序。
HOT_SOURCE_ORDER = [
    "微博热搜", "微博文娱榜", "百度热搜", "今日头条热榜", "B站热门",
    "知乎热榜", "抖音热榜",
]


def latest_hot(limit: int = 200) -> dict[str, Any]:
    """返回各热搜源各自最新一次抓取结果。

    不同榜单有独立的抓取间隔，若只读取“最近一次扫描”，间隔未到的榜单会整组消失。
    因此按来源分别取最新快照，再按固定顺序拼接，保证所有榜单同时可见。
    用单条 SQL 完成，避免跨区域数据库上逐来源多次往返。
    """
    with db() as conn:
        rows = conn.execute(
            """
            WITH ranked AS (
                SELECT source, scan_id,
                       ROW_NUMBER() OVER (PARTITION BY source ORDER BY id DESC) AS rn
                FROM hot_items
            ),
            latest AS (
                SELECT source, scan_id FROM ranked WHERE rn = 1
            )
            SELECT hi.*
            FROM hot_items hi
            JOIN latest l ON hi.source = l.source AND hi.scan_id = l.scan_id
            ORDER BY hi.rank
            """
        ).fetchall()
    if not rows:
        return {"scanId": None, "fetchedAt": None, "items": []}

    present = {row["source"] for row in rows}
    ordered = [name for name in HOT_SOURCE_ORDER if name in present]
    ordered += sorted(present - set(ordered))
    per_source = max(10, limit // max(1, len(ordered)))
    grouped: dict[str, list[dict[str, Any]]] = {name: [] for name in ordered}
    latest_scan_id = None
    latest_fetched_at = None
    for row in rows:
        bucket = grouped.get(row["source"])
        if bucket is None or len(bucket) >= per_source:
            continue
        item = dict(row)
        bucket.append(item)
        fetched_at = item.get("fetched_at")
        if fetched_at and (latest_fetched_at is None or fetched_at > latest_fetched_at):
            latest_fetched_at = fetched_at
        scan_id = item.get("scan_id")
        if scan_id is not None and (latest_scan_id is None or scan_id > latest_scan_id):
            latest_scan_id = scan_id

    items = [item for name in ordered for item in grouped[name]]
    return {
        "scanId": latest_scan_id,
        "fetchedAt": latest_fetched_at,
        "items": items,
        "recognition": {"items": recognize_hot_entities(items), "status": "heuristic"},
    }


HOT_ALERT_STATUS_LABELS = {
    "pending": "待收录",
    "collecting": "收录中",
    "archived": "已归档",
    "collected": "已建档",
    "failed": "收录失败",
    "ignored": "已忽略",
}


def _record_hot_alerts(
    conn: sqlite3.Connection, scan_id: str, candidates: list[dict[str, Any]]
) -> list[int]:
    """将已识别的热搜负面候选写入提示表，同一实体 + 标题在去重窗口内只保留一条。"""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=config.HOT_ALERT_DEDUPE_HOURS)
    new_ids: list[int] = []
    now = now_iso()
    for candidate in candidates:
        recent = conn.execute(
            """SELECT created_at FROM hot_alerts
            WHERE entity_name=? AND title=? ORDER BY id DESC LIMIT 1""",
            (candidate["entity_name"], candidate["title"]),
        ).fetchone()
        if recent:
            created = _parse_iso(recent["created_at"])
            if created and created >= cutoff:
                continue
        cur = conn.execute(
            """INSERT INTO hot_alerts
            (scan_id, source, source_key, title, url, hot_score, rank, entity_name,
             category, level, matched_terms, status, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?, 'pending', ?, ?)""",
            (
                scan_id, candidate["source"], candidate["source_key"], candidate["title"],
                candidate["url"], candidate["hot_score"], candidate["rank"],
                candidate["entity_name"], candidate["category"], candidate["level"],
                j(candidate["matched_terms"]), now, now,
            ),
        )
        new_ids.append(int(cur.lastrowid))
    return new_ids


def _current_hot_index() -> tuple[set[tuple[str, str]], set[str]]:
    """返回各榜单最新快照的 (来源, 规范化标题) 与标题集合，用于判断提示是否仍在榜。"""
    keys: set[tuple[str, str]] = set()
    titles: set[str] = set()
    with db() as conn:
        sources = [
            row["source"]
            for row in conn.execute("SELECT DISTINCT source FROM hot_items").fetchall()
            if row["source"]
        ]
        for source in sources:
            last = conn.execute(
                "SELECT scan_id FROM hot_items WHERE source=? ORDER BY id DESC LIMIT 1",
                (source,),
            ).fetchone()
            if not last:
                continue
            rows = conn.execute(
                "SELECT title FROM hot_items WHERE source=? AND scan_id=?",
                (source, last["scan_id"]),
            ).fetchall()
            for row in rows:
                norm = normalize_title(row["title"])
                if norm:
                    keys.add((source, norm))
                    titles.add(norm)
    return keys, titles


def _alert_still_on_hot(
    item: dict[str, Any], keys: set[tuple[str, str]], titles: set[str]
) -> bool:
    norm = normalize_title(item.get("title") or "")
    if not norm:
        return False
    source = item.get("source") or ""
    return (source, norm) in keys if source else norm in titles


def list_hot_alerts(
    limit: int = 20, *, status: str | None = None, visible_only: bool = False
) -> list[dict[str, Any]]:
    """visible_only 仅返回仍在榜、非蓝色且未忽略的提示，供首页展示。"""
    sql = """SELECT a.*, en.name AS archived_entity_name, en.overall_level AS entity_level,
        ev.title AS archived_event_title, ev.level AS event_level,
        ev.ai_status AS event_ai_status, ev.archived_at AS event_archived_at
        FROM hot_alerts a
        LEFT JOIN entities en ON en.id=a.entity_id
        LEFT JOIN events ev ON ev.id=a.event_id"""
    params: list[Any] = []
    if status:
        sql += " WHERE a.status=?"
        params.append(status)
    sql += " ORDER BY a.id DESC"
    if not visible_only:
        sql += " LIMIT ?"
        params.append(max(1, min(limit, 100)))
    else:
        sql += " LIMIT 500"
    with db() as conn:
        rows = conn.execute(sql, params).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["matched_terms"] = pj(item.get("matched_terms"), [])
        level = _resolved_hot_alert_level(
            item.get("level"), item.get("event_level"), item.get("entity_level"),
            event_pending=(
                item.get("event_ai_status") == "pending_agent"
                and not item.get("event_archived_at")
            ),
        )
        items.append({
            "id": item["id"],
            "scanId": item.get("scan_id"),
            "source": item.get("source"),
            "sourceKey": item.get("source_key"),
            "title": item.get("title"),
            "url": item.get("url"),
            "hotScore": item.get("hot_score"),
            "rank": item.get("rank"),
            "entityName": item.get("entity_name"),
            "archivedEntityName": item.get("archived_entity_name"),
            "category": item.get("category"),
            "level": level,
            "levelLabel": config.LEVEL_LABELS.get(level, level),
            "matchedTerms": item["matched_terms"],
            "entityId": item.get("entity_id"),
            "eventId": item.get("event_id"),
            "archivedEventTitle": item.get("archived_event_title"),
            "status": item.get("status"),
            "statusLabel": HOT_ALERT_STATUS_LABELS.get(item.get("status"), item.get("status")),
            "eventCount": int(item.get("event_count") or 0),
            "error": item.get("error") or "",
            "createdAt": item.get("created_at"),
            "updatedAt": item.get("updated_at"),
        })
    if visible_only:
        keys, titles = _current_hot_index()
        items = [
            item
            for item in items
            if item.get("status") != "ignored"
            and item.get("level") != "blue"
            and _alert_still_on_hot(item, keys, titles)
        ]
    return items[: max(1, min(limit, 100))]


def hot_alert_stats(visible_only: bool = False) -> dict[str, Any]:
    if visible_only:
        items = list_hot_alerts(100, visible_only=True)
        counts = Counter(item.get("status") or "unknown" for item in items)
        return {
            "total": len(items),
            "last24h": len(items),
            "pending": counts.get("pending", 0),
            "collecting": counts.get("collecting", 0),
            "archived": counts.get("archived", 0),
            "collected": counts.get("collected", 0),
            "failed": counts.get("failed", 0),
            "byStatus": dict(counts),
        }
    cutoff = (
        datetime.now(timezone.utc).astimezone() - timedelta(hours=24)
    ).isoformat(timespec="seconds")
    with db() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS c FROM hot_alerts GROUP BY status"
        ).fetchall()
        last24 = conn.execute(
            "SELECT COUNT(*) AS c FROM hot_alerts WHERE created_at >= ?", (cutoff,)
        ).fetchone()["c"]
    counts = {row["status"] or "unknown": row["c"] for row in rows}
    return {
        "total": sum(counts.values()),
        "last24h": last24,
        "pending": counts.get("pending", 0),
        "collecting": counts.get("collecting", 0),
        "archived": counts.get("archived", 0),
        "collected": counts.get("collected", 0),
        "failed": counts.get("failed", 0),
        "byStatus": counts,
    }


def _hot_alert_failure(alert_id: int, error: str) -> None:
    with db() as conn:
        conn.execute(
            "UPDATE hot_alerts SET status='failed', error=?, updated_at=? WHERE id=?",
            (error[:800], now_iso(), alert_id),
        )


def _match_hot_alert_event(events: list[dict[str, Any]], title: str) -> dict[str, Any] | None:
    alert_norm = normalize_title(title)
    best_event = None
    best_score = 0.0
    for event in events or []:
        candidates = [event.get("title") or ""]
        candidates.extend(doc.get("title") or "" for doc in (event.get("documents") or []))
        for candidate in candidates:
            if not candidate:
                continue
            score = similarity(title, candidate)
            candidate_norm = normalize_title(candidate)
            if alert_norm and candidate_norm and (
                alert_norm in candidate_norm or candidate_norm in alert_norm
            ):
                score = max(score, 0.9)
            if score > best_score:
                best_event, best_score = event, score
    return best_event if best_score >= 0.45 else None


def _create_hot_alert_event(entity: dict[str, Any], alert: dict[str, Any]) -> int:
    """历史收录未命中时，用热搜原文补建一条事件，确保提示可归档。"""
    title = clean_text(alert.get("title") or "")[:300]
    if not title:
        raise ValueError("热搜标题为空")
    now = now_iso()
    fp = fingerprint(title)
    with db() as conn:
        existing = conn.execute(
            "SELECT id FROM events WHERE entity_id=? AND fingerprint=?",
            (entity["id"], fp),
        ).fetchone()
        if existing:
            return int(existing["id"])
        cur = conn.execute(
            """INSERT INTO events
            (entity_id, fingerprint, title, summary, occurred_at, first_seen_at,
             last_seen_at, source_count, rule_version, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                entity["id"], fp, title, title, today_iso(), now, now, 0,
                grading.RULE_VERSION, now, now,
            ),
        )
        event_id = int(cur.lastrowid)
        _merge_doc_into_event(conn, entity["id"], event_id, {
            "title": title,
            "url": alert.get("url") or "",
            "source": alert.get("source") or "热搜榜",
            "snippet": f"{alert.get('source') or '热搜榜'}：{title}",
            "published_at": today_iso(),
            "source_type": "hot_board",
        })
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM documents WHERE event_id=?", (event_id,)
        ).fetchone()["c"]
        conn.execute(
            "UPDATE events SET source_count=?, updated_at=? WHERE id=?",
            (count, now_iso(), event_id),
        )
    return event_id


async def archive_hot_alert(alert_id: int) -> dict[str, Any] | None:
    """为热搜提示创建实体、收录历史舆情，并核验是否找到对应归档事件。"""
    with db() as conn:
        row = conn.execute("SELECT * FROM hot_alerts WHERE id=?", (alert_id,)).fetchone()
    if not row:
        return None
    alert = dict(row)
    if alert["status"] in {"collecting", "archived", "collected", "ignored"}:
        return None
    with db() as conn:
        conn.execute(
            "UPDATE hot_alerts SET status='collecting', error='', updated_at=? WHERE id=?",
            (now_iso(), alert_id),
        )
    entity = get_entity_by_name_or_alias(alert["entity_name"])
    if entity and entity.get("name") and entity["name"] != alert["entity_name"]:
        with db() as conn:
            conn.execute(
                "UPDATE hot_alerts SET entity_name=?, updated_at=? WHERE id=?",
                (entity["name"], now_iso(), alert_id),
            )
        alert["entity_name"] = entity["name"]
    if not entity:
        try:
            entity = create_or_get_entity(
                alert["entity_name"],
                category=alert.get("category") or "celebrity",
            )
        except Exception as exc:  # noqa: BLE001
            _hot_alert_failure(alert_id, f"创建档案失败：{exc}")
            return None
    with db() as conn:
        conn.execute(
            "UPDATE hot_alerts SET entity_id=?, updated_at=? WHERE id=?",
            (entity["id"], now_iso(), alert_id),
        )
    try:
        last_collected = _parse_iso(entity.get("last_collected_at"))
        if last_collected and (datetime.now(timezone.utc) - last_collected).total_seconds() < 900:
            detail = get_entity_detail(entity["id"])
        else:
            detail = await collect_entity(
                name=entity["name"],
                category=entity.get("category") or "celebrity",
                aliases=entity.get("aliases") or [],
                market_scope=entity.get("market_scope") or "domestic",
                mode="hot_alert",
            )
    except Exception as exc:  # noqa: BLE001
        _hot_alert_failure(alert_id, f"收录历史舆情失败：{exc}")
        return None
    events = detail.get("events") or []
    matched = _match_hot_alert_event(events, alert["title"])
    archive_error = ""
    if not matched:
        try:
            event_id = _create_hot_alert_event(entity, alert)
            try:
                await reanalyze_event(event_id)
            except Exception as exc:  # noqa: BLE001
                archive_error = f"热搜事件已归档，但定级失败：{exc}"
            matched = {"id": event_id}
            events = events + [{"id": event_id}]
        except Exception as exc:  # noqa: BLE001
            archive_error = f"热搜事件归档失败：{exc}"
    status = "archived" if matched else "collected"
    event_level = None
    if matched and matched.get("id"):
        with db() as conn:
            event_row = conn.execute(
                "SELECT level FROM events WHERE id=?", (matched["id"],)
            ).fetchone()
        event_level = event_row["level"] if event_row else None
    with db() as conn:
        conn.execute(
            """UPDATE hot_alerts SET entity_id=?, event_id=?, status=?, event_count=?,
            level=COALESCE(?, level), error=?, updated_at=? WHERE id=?""",
            (
                detail.get("id"), matched.get("id") if matched else None, status,
                len(events), event_level, archive_error[:800], now_iso(), alert_id,
            ),
        )
    return {
        "alertId": alert_id,
        "entityId": detail.get("id"),
        "eventId": matched.get("id") if matched else None,
        "status": status,
    }


_HOT_ALERT_TASKS: set[asyncio.Task] = set()


def _schedule_hot_alert_archive(alert_ids: list[int]) -> None:
    for alert_id in alert_ids:
        task = asyncio.create_task(archive_hot_alert(alert_id))
        _HOT_ALERT_TASKS.add(task)
        task.add_done_callback(_HOT_ALERT_TASKS.discard)


def queue_hot_alert_archive(alert_id: int) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT * FROM hot_alerts WHERE id=?", (alert_id,)).fetchone()
        if not row:
            raise KeyError("提示不存在")
        conn.execute(
            """UPDATE hot_alerts SET status='pending', event_id=NULL, error='',
            updated_at=? WHERE id=?""",
            (now_iso(), alert_id),
        )
    _schedule_hot_alert_archive([alert_id])
    return {"alertId": alert_id, "status": "pending"}


def delete_hot_alert(
    alert_id: int, *, delete_archive: bool = False, operator: str = "admin"
) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT * FROM hot_alerts WHERE id=?", (alert_id,)).fetchone()
    if not row:
        raise KeyError("提示不存在")
    alert = dict(row)
    deleted_entity = None
    if delete_archive and alert.get("entity_id"):
        entity = get_entity(alert["entity_id"])
        if entity:
            delete_entity(entity["id"], operator=operator)
            deleted_entity = entity["name"]
    with db() as conn:
        conn.execute("DELETE FROM hot_alerts WHERE id=?", (alert_id,))
    return {
        "deleted": True,
        "alertId": alert_id,
        "deletedEntity": deleted_entity,
        "operator": operator,
    }


# ---------------------------------------------------------------------------
# 管理端校正
# ---------------------------------------------------------------------------
def get_event_detail(event_id: int) -> dict[str, Any]:
    """管理端事件详情：含正文摘要、原文信源与标签。"""
    with db() as conn:
        row = conn.execute(
            """SELECT e.*, en.name AS entity_name FROM events e
            JOIN entities en ON en.id=e.entity_id WHERE e.id=?""",
            (event_id,),
        ).fetchone()
        if not row:
            raise KeyError("事件不存在")
        event = _event_dict(row)
        docs = _event_documents(conn, event_id)
        tag_rows = conn.execute(
            """SELECT t.name FROM tags t JOIN event_tags et ON et.tag_id=t.id
            WHERE et.event_id=? ORDER BY t.id""",
            (event_id,),
        ).fetchall()
    event["entityName"] = row["entity_name"]
    event["documents"] = [
        {
            "id": doc.get("id"),
            "title": doc.get("title") or "",
            "url": doc.get("url") or "",
            "source": doc.get("source") or "",
            "published_at": doc.get("published_at") or "",
            "snippet": doc.get("snippet") or "",
            "is_primary": bool(doc.get("is_primary")),
        }
        for doc in docs
    ]
    event["tags"] = [r["name"] for r in tag_rows]
    event["levelLabel"] = config.LEVEL_LABELS.get(event.get("level"), event.get("level"))
    return event


def update_event_tags(event_id: int, tags: list[str]) -> dict[str, Any]:
    """人工改写事件标签（支持任意自定义标签）。"""
    cleaned: list[str] = []
    for tag in tags or []:
        text = clean_text(str(tag))
        if text and text not in cleaned:
            cleaned.append(text[:40])
    with db() as conn:
        row = conn.execute("SELECT id FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise KeyError("事件不存在")
        conn.execute("DELETE FROM event_tags WHERE event_id=?", (event_id,))
        for tag in cleaned:
            conn.execute(
                "INSERT OR IGNORE INTO tags(name, category) VALUES (?, 'topic')", (tag,)
            )
            tag_row = conn.execute("SELECT id FROM tags WHERE name=?", (tag,)).fetchone()
            if tag_row:
                conn.execute(
                    "INSERT OR IGNORE INTO event_tags(event_id, tag_id) VALUES (?,?)",
                    (event_id, tag_row["id"]),
                )
    return get_event_detail(event_id)


def update_entity_profile(
    entity_id: int,
    *,
    name: str | None = None,
    category: str | None = None,
    aliases: list[str] | None = None,
    market_scope: str | None = None,
) -> dict[str, Any]:
    """人工补充 / 修改实体档案（名称、类型、别名、市场范围）。"""
    with db() as conn:
        row = conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
        if not row:
            raise KeyError("实体不存在")
        new_name = clean_text(name) if name is not None else row["name"]
        if not new_name:
            raise ValueError("实体名称不能为空")
        if new_name != row["name"]:
            duplicate = conn.execute(
                "SELECT id FROM entities WHERE name=? AND id<>?", (new_name, entity_id)
            ).fetchone()
            if duplicate:
                raise ValueError("已存在同名实体")
        allowed_categories = {"celebrity", "sports", "ip", "show"}
        new_category = (category or row["category"] or "celebrity").strip()
        if new_category not in allowed_categories:
            new_category = row["category"] or "celebrity"
        new_scope = (market_scope or row["market_scope"] or config.DEFAULT_MARKET_SCOPE).strip()
        if new_scope == "overseas_only":
            new_scope = "global"
        if new_scope not in config.MARKET_SCOPES:
            new_scope = row["market_scope"] or config.DEFAULT_MARKET_SCOPE
        if aliases is None:
            new_aliases = pj(row["aliases"], [])
        else:
            new_aliases = []
            for alias in aliases:
                text = clean_text(str(alias))
                if text and text not in new_aliases:
                    new_aliases.append(text[:40])
        conn.execute(
            """UPDATE entities SET name=?, category=?, aliases=?, market_scope=?,
            updated_at=? WHERE id=?""",
            (new_name, new_category, j(new_aliases), new_scope, now_iso(), entity_id),
        )
    if new_name != row["name"]:
        refresh_platform_links(entity_id, new_name)
    return get_entity_detail(entity_id)


def _merge_entity_rows(conn: sqlite3.Connection, source: Any, target: Any) -> None:
    """把别名重复实体并入主实体，保留事件、信源与依据。"""
    sid, tid = int(source["id"]), int(target["id"])
    events = conn.execute("SELECT * FROM events WHERE entity_id=? ORDER BY id", (sid,)).fetchall()
    for event in events:
        eid = int(event["id"])
        existing = conn.execute(
            "SELECT id FROM events WHERE entity_id=? AND fingerprint=?",
            (tid, event["fingerprint"]),
        ).fetchone()
        keep_id = int(existing["id"]) if existing else eid
        if existing:
            for tag_row in conn.execute(
                "SELECT tag_id FROM event_tags WHERE event_id=?", (eid,)
            ).fetchall():
                conn.execute(
                    "INSERT OR IGNORE INTO event_tags(event_id, tag_id) VALUES(?,?)",
                    (keep_id, tag_row["tag_id"]),
                )
        else:
            conn.execute("UPDATE events SET entity_id=? WHERE id=?", (tid, eid))
        for doc in conn.execute("SELECT * FROM documents WHERE event_id=?", (eid,)).fetchall():
            duplicate = conn.execute(
                "SELECT id FROM documents WHERE entity_id=? AND url=? AND title=? AND id<>?",
                (tid, doc["url"], doc["title"], doc["id"]),
            ).fetchone()
            if duplicate:
                conn.execute("DELETE FROM documents WHERE id=?", (doc["id"],))
            else:
                conn.execute(
                    "UPDATE documents SET event_id=?, entity_id=? WHERE id=?",
                    (keep_id, tid, doc["id"]),
                )
        conn.execute(
            "UPDATE level_basis SET entity_id=?, event_id=? WHERE event_id=?",
            (tid, keep_id, eid),
        )
        conn.execute(
            "UPDATE level_change_log SET entity_id=?, event_id=? WHERE event_id=?",
            (tid, keep_id, eid),
        )
        conn.execute(
            "UPDATE ai_tasks SET entity_id=?, event_id=? WHERE event_id=?",
            (tid, keep_id, eid),
        )
        if existing:
            conn.execute("DELETE FROM events WHERE id=?", (eid,))
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM documents WHERE event_id=?", (keep_id,)
        ).fetchone()["c"]
        conn.execute(
            "UPDATE events SET source_count=?, updated_at=? WHERE id=?",
            (count, now_iso(), keep_id),
        )
    for table in ("level_basis", "level_change_log", "ai_tasks", "corrections"):
        conn.execute(f"UPDATE {table} SET entity_id=? WHERE entity_id=?", (tid, sid))
    override = conn.execute(
        "SELECT 1 FROM entity_level_override WHERE entity_id=?", (sid,)
    ).fetchone()
    if override:
        if conn.execute(
            "SELECT 1 FROM entity_level_override WHERE entity_id=?", (tid,)
        ).fetchone():
            conn.execute("DELETE FROM entity_level_override WHERE entity_id=?", (sid,))
        else:
            conn.execute(
                "UPDATE entity_level_override SET entity_id=? WHERE entity_id=?", (tid, sid)
            )
    for row in conn.execute(
        "SELECT * FROM platform_status WHERE entity_id=?", (sid,)
    ).fetchall():
        duplicate = conn.execute(
            "SELECT id FROM platform_status WHERE entity_id=? AND platform=?",
            (tid, row["platform"]),
        ).fetchone()
        if duplicate:
            conn.execute("DELETE FROM platform_status WHERE id=?", (row["id"],))
        else:
            conn.execute("UPDATE platform_status SET entity_id=? WHERE id=?", (tid, row["id"]))
    conn.execute(
        "UPDATE hot_alerts SET entity_id=?, entity_name=? WHERE entity_id=?",
        (tid, target["name"], sid),
    )
    aliases = set(_aliases_of(target)) | set(_aliases_of(source)) | {clean_text(source["name"])}
    aliases.discard(clean_text(target["name"]))
    conn.execute(
        "UPDATE entities SET aliases=?, updated_at=? WHERE id=?",
        (j(sorted(aliases)), now_iso(), tid),
    )
    conn.execute("DELETE FROM entities WHERE id=?", (sid,))
    recalc_entity(conn, tid)


def merge_alias_duplicates() -> list[dict[str, Any]]:
    """启动时合并“实体名恰好是另一实体别名”的重复档案（幂等）。"""
    merged: list[dict[str, Any]] = []
    with db() as conn:
        rows = conn.execute("SELECT * FROM entities ORDER BY id").fetchall()
        alias_owner: dict[str, list[Any]] = {}
        for row in rows:
            name = clean_text(row["name"])
            for alias in _aliases_of(row):
                if alias and alias != name:
                    alias_owner.setdefault(alias, []).append(row)
        for row in rows:
            name = clean_text(row["name"])
            owners = [item for item in alias_owner.get(name, []) if item["id"] != row["id"]]
            if len(owners) != 1:
                continue
            target = owners[0]
            alive = conn.execute("SELECT 1 FROM entities WHERE id=?", (row["id"],)).fetchone()
            target_alive = conn.execute(
                "SELECT 1 FROM entities WHERE id=?", (target["id"],)
            ).fetchone()
            if not alive or not target_alive:
                continue
            _merge_entity_rows(conn, row, target)
            merged.append({"from": name, "to": clean_text(target["name"])})
    return merged


def reconcile_red_flag_events() -> int:
    """一次性校正历史 R6：缺少纪检监察证据的行政处罚事件改判为 R2 / 橙色。"""
    updated = 0
    with db() as conn:
        rows = conn.execute(
            """SELECT e.*, en.name AS entity_name, en.market_scope AS entity_market_scope,
            en.category AS entity_category FROM events e
            JOIN entities en ON en.id=e.entity_id
            WHERE e.red_flag='R6'"""
        ).fetchall()
    for row in rows:
        facts = pj(row["facts"], {})
        if not isinstance(facts, dict) or not any(
            facts.get(key) for key in ("A", "B", "C", "level_basis", "red_flags", "red_flag_candidates")
        ):
            continue
        entity = {
            "name": row["entity_name"],
            "market_scope": row["entity_market_scope"],
            "category": row["entity_category"],
        }
        try:
            result = grading.evaluate_level(entity, facts)
        except Exception:  # noqa: BLE001 - 单条历史数据异常不影响启动
            continue
        if result.get("redFlag") == "R6":
            continue
        with db() as conn:
            conn.execute(
                """UPDATE events SET level=?, level_score=?, red_flag=?, eval_status=?,
                tainted=?, tainted_basis=?, matched_rules=?, score_breakdown=?,
                rule_version=?, updated_at=? WHERE id=?""",
                (
                    result["level"], result["levelScore"], result["redFlag"],
                    result["evalStatus"], 1 if result["tainted"] else 0,
                    result["taintedBasis"], j(result["matchedRules"]),
                    j(result["scoreBreakdown"]), result["ruleVersion"], now_iso(), row["id"],
                ),
            )
            log_change(
                conn,
                entity_id=row["entity_id"],
                event_id=row["id"],
                from_level=row["level"],
                to_level=result["level"],
                from_score=row["level_score"],
                to_score=result["levelScore"],
                action="reconcile_red_flag",
                red_flag=result["redFlag"],
                reason="区分纪检监察通报与行政处罚",
                rule_version=result["ruleVersion"],
            )
            recalc_entity(conn, row["entity_id"])
        updated += 1
    return updated


def review_queue() -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            """SELECT e.*, en.name AS entity_name FROM events e
            JOIN entities en ON en.id=e.entity_id
            WHERE e.eval_status='pending_review'
               OR (e.level IN ('red','orange') AND (e.level_basis IS NULL OR e.level_basis='[]'))
            ORDER BY e.updated_at DESC"""
        ).fetchall()
        items = [
            {
                **decode_json_fields(dict(r), EVENT_JSON_FIELDS),
                "levelLabel": config.LEVEL_LABELS.get(r["level"], r["level"]),
            }
            for r in rows
        ]
        if items:
            ids = [item["id"] for item in items]
            placeholders = ",".join("?" for _ in ids)
            doc_rows = conn.execute(
                f"""SELECT id, event_id, title, url, source, published_at, is_primary
                FROM documents WHERE event_id IN ({placeholders})
                ORDER BY is_primary DESC, authority DESC, id ASC""",
                ids,
            ).fetchall()
            by_event: dict[int, list[dict[str, Any]]] = {}
            for row in doc_rows:
                by_event.setdefault(row["event_id"], []).append(dict(row))
            for item in items:
                docs = by_event.get(item["id"], [])
                item["documents"] = docs
                primary = next(
                    (doc for doc in docs if _usable_url(doc.get("url")) and not rules.is_blocked_doc(doc)),
                    None,
                )
                item["primaryUrl"] = (primary or {}).get("url") or ""
                item["primaryTitle"] = (primary or {}).get("title") or ""
    return items


def _ai_task_dict(row: sqlite3.Row) -> dict[str, Any]:
    task = dict(row)
    task["request_meta"] = pj(task.get("request_meta"), {})
    task["response_json"] = pj(task.get("response_json"), None)
    meta = task["request_meta"]
    event_ids = meta.get("event_ids") or []
    task["event_ids"] = event_ids
    task["event_count"] = len(event_ids)
    task["merged"] = bool(meta.get("batch") and len(event_ids) > 1)
    if task["merged"] and not task.get("event_title"):
        task["event_title"] = f"{len(event_ids)} 条事件合并判定"
    return task


def _refresh_agent_prompt(task: dict[str, Any]) -> None:
    """旧任务升级后自动重建提示词，确保拿到最新严格输出格式。"""
    meta = task.get("request_meta") or {}
    if meta.get("promptVersion") == ai.AGENT_PROMPT_VERSION:
        return
    entity_id = task.get("entity_id")
    event_ids = [int(x) for x in (meta.get("event_ids") or [])]
    if not entity_id or not event_ids:
        return
    entity = get_entity(int(entity_id))
    if not entity:
        return
    with db() as conn:
        events = [
            _event_dict(conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone())
            for event_id in event_ids
        ]
        docs_map = {event_id: _event_documents(conn, event_id) for event_id in event_ids}
    if any(not event for event in events) or not all(docs_map.get(event_id) for event_id in event_ids):
        return
    if len(event_ids) > 1:
        built = ai.build_batch_task(
            entity,
            [(event, docs_map[event_id]) for event, event_id in zip(events, event_ids)],
        )
    else:
        built = ai.build_task(entity, events[0], docs_map[event_ids[0]])
    new_meta = {
        **meta,
        "system": built["system"],
        "user": built["user"],
        "instructions": built["instructions"],
        "promptVersion": built.get("promptVersion") or ai.AGENT_PROMPT_VERSION,
    }
    with db() as conn:
        conn.execute(
            "UPDATE ai_tasks SET request_meta=? WHERE id=?",
            (j(new_meta), task["id"]),
        )
    task["request_meta"] = new_meta


def list_ai_tasks(status: str = "pending_agent", limit: int = 50) -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            """SELECT t.*, en.name AS entity_name, ev.title AS event_title
            FROM ai_tasks t
            LEFT JOIN entities en ON en.id=t.entity_id
            LEFT JOIN events ev ON ev.id=t.event_id
            WHERE t.status=? ORDER BY t.id DESC LIMIT ?""",
            (status, limit),
        ).fetchall()
        pending_counts = {
            int(row["entity_id"]): int(row["c"])
            for row in conn.execute(
                """SELECT entity_id, COUNT(*) AS c FROM events
                WHERE ai_status='pending_agent' AND entity_id IS NOT NULL
                GROUP BY entity_id"""
            ).fetchall()
        }
    tasks = [_ai_task_dict(r) for r in rows]
    for task in tasks:
        total = pending_counts.get(int(task.get("entity_id") or 0), 0)
        task["pending_events"] = total
        task["remaining_events"] = max(0, total - int(task.get("event_count") or 0))
    if status == "pending_agent":
        for task in tasks:
            try:
                _refresh_agent_prompt(task)
            except Exception:  # noqa: BLE001 - 提示词重建失败不影响任务列表
                continue
    return tasks


def get_ai_task(task_id: int) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute(
            """SELECT t.*, en.name AS entity_name, ev.title AS event_title
            FROM ai_tasks t
            LEFT JOIN entities en ON en.id=t.entity_id
            LEFT JOIN events ev ON ev.id=t.event_id
            WHERE t.id=?""",
            (task_id,),
        ).fetchone()
    if not row:
        raise KeyError("AI 任务不存在")
    return _ai_task_dict(row)


def submit_ai_task(task_id: int, payload: str | dict[str, Any]) -> dict[str, Any]:
    """接收 TRAE Agent 回填结果，重新定级并归档。支持单事件与同实体合并任务。"""
    task = get_ai_task(task_id)
    if task["status"] != "pending_agent":
        raise ValueError("任务已处理，不能重复提交")
    entity_id = task.get("entity_id")
    if not entity_id:
        raise ValueError("任务缺少实体")
    event_ids = [int(x) for x in (task["request_meta"].get("event_ids") or [])]
    with db() as conn:
        entity = _entity_dict(conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone())
    if not entity:
        raise KeyError("实体不存在")
    if len(event_ids) > 1:
        event_docs: dict[int, list[dict[str, Any]]] = {}
        with db() as conn:
            for event_id in event_ids:
                docs = _event_documents(conn, event_id)
                if docs:
                    event_docs[event_id] = docs
        if len(event_docs) != len(event_ids):
            raise ValueError("部分事件没有材料，无法定级")
        parsed = ai.parse_batch_output(payload, event_docs)
        meta = {
            "status": "ok",
            "provider": config.AI_PROVIDER_NAME or "TRAE Agent",
            "model": config.AI_AGENT_MODEL,
            "latency_ms": 0,
        }
        with db() as conn:
            for event_id, (facts, raw) in parsed.items():
                _apply_event_result(conn, entity, event_id, facts, {**meta, "raw": raw})
            conn.execute(
                """UPDATE ai_tasks SET status='agent_ok', provider=?, model=?,
                response_json=?, error='', latency_ms=0 WHERE id=?""",
                (meta["provider"], meta["model"], j(payload), task_id),
            )
            # AI 处理后合并同一事件，再为剩余 pending 事件生成下一批任务。
            _merge_same_events(conn, entity_id)
            _consolidate_agent_tasks(conn, entity)
            recalc_entity(conn, entity_id)
        return get_entity_detail(entity_id)
    event_id = task.get("event_id")
    if not event_id:
        raise ValueError("任务缺少事件")
    with db() as conn:
        event = _event_dict(conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone())
        docs = _event_documents(conn, event_id)
    if not event:
        raise KeyError("事件不存在")
    if not docs:
        raise ValueError("事件没有材料，无法定级")
    facts, raw = ai.parse_output(payload, docs)
    with db() as conn:
        meta = {
            "status": "ok",
            "provider": config.AI_PROVIDER_NAME or "TRAE Agent",
            "model": config.AI_AGENT_MODEL,
            "raw": raw,
            "latency_ms": 0,
        }
        _apply_event_result(conn, entity, event_id, facts, meta)
        conn.execute(
            """UPDATE ai_tasks SET status='agent_ok', provider=?, model=?,
            response_json=?, error='', latency_ms=0 WHERE id=?""",
            (meta["provider"], meta["model"], j(raw), task_id),
        )
        _merge_same_events(conn, entity_id)
        _consolidate_agent_tasks(conn, entity)
        recalc_entity(conn, entity_id)
    return get_entity_detail(entity_id)


def skip_ai_task(task_id: int, reason: str = "") -> None:
    with db() as conn:
        task = conn.execute(
            "SELECT entity_id, event_id, request_meta FROM ai_tasks WHERE id=?", (task_id,)
        ).fetchone()
        cur = conn.execute(
            "UPDATE ai_tasks SET status='skipped', error=? WHERE id=? AND status='pending_agent'",
            (reason[:500] or "人工跳过", task_id),
        )
        if cur.rowcount == 0:
            raise KeyError("AI 任务不存在或已处理")
        if not task:
            return
        meta = pj(task["request_meta"], {})
        event_ids = [int(x) for x in (meta.get("event_ids") or [])]
        if task["event_id"]:
            event_ids.append(int(task["event_id"]))
        for event_id in set(event_ids):
            conn.execute(
                "UPDATE events SET ai_status='rule_fallback' WHERE id=? AND ai_status='pending_agent'",
                (event_id,),
            )
        entity = _entity_dict(
            conn.execute("SELECT * FROM entities WHERE id=?", (task["entity_id"],)).fetchone()
        ) if task["entity_id"] else None
        if entity:
            _consolidate_agent_tasks(conn, entity)
            recalc_entity(conn, int(entity["id"]))


def _pending_task_events(conn: Any, event_ids: list[int]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for event_id in event_ids:
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            continue
        events.append(_event_dict(row))
    return events


def build_all_tasks_bundle() -> dict[str, Any]:
    """构造“处理全部任务”总指令：合并多个实体的待处理任务，一次回填。

    上限：AI_ALL_TASKS_MAX_EVENTS 条事件 / AI_ALL_TASKS_MAX_TASKS 项任务，
    且不超过队列单任务上限；超出部分保留在队列中，本轮回填后继续下一轮；
    事件ID全局唯一，返回 JSON 以事件ID为键即可准确对账。
    """
    event_cap = min(config.AI_ALL_TASKS_MAX_EVENTS, ai.agent_batch_limit())
    with db() as conn:
        rows = conn.execute(
            """SELECT t.*, en.name AS entity_name FROM ai_tasks t
            LEFT JOIN entities en ON en.id=t.entity_id
            WHERE t.status='pending_agent' ORDER BY t.id ASC"""
        ).fetchall()
        tasks = [_ai_task_dict(row) for row in rows]
        selected: list[dict[str, Any]] = []
        remaining_tasks = 0
        included_events = 0
        valid_tasks = 0
        entity_groups: dict[int, list[dict[str, Any]]] = {}
        for task in tasks:
            event_ids = [int(x) for x in (task["request_meta"].get("event_ids") or [])]
            if not event_ids and task.get("event_id"):
                event_ids = [int(task["event_id"])]
            events = _pending_task_events(conn, event_ids)
            events = [
                event for event in events
                if event.get("ai_status") == "pending_agent"
            ]
            if not events:
                # 任务全部事件已被合并/删除，任务失效。
                conn.execute("DELETE FROM ai_tasks WHERE id=?", (task["id"],))
                continue
            valid_tasks += 1
            if (
                len(selected) >= config.AI_ALL_TASKS_MAX_TASKS
                or included_events + len(events) > event_cap
            ):
                remaining_tasks += 1
                continue
            selected.append(task)
            included_events += len(events)
            entity_groups.setdefault(int(task["entity_id"]), []).extend(events)
        groups: list[tuple[dict[str, Any], list[tuple[dict[str, Any], list[dict[str, Any]]]]]] = []
        for entity_id, events in entity_groups.items():
            entity = _entity_dict(
                conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
            )
            if not entity:
                continue
            items = []
            for event in events:
                docs = _event_documents(conn, int(event["id"]))
                if docs:
                    items.append((event, docs))
            if items:
                groups.append((entity, items))
        # 再按提示词字符预算裁剪，避免“处理全部任务”总指令超出 TRAE 输入上限。
        groups = ai.fit_multi_entity_groups(groups)
        task_by_entity = {int(task["entity_id"]): task for task in selected}
        selected = [
            task_by_entity[int(entity["id"])]
            for entity, _ in groups
            if int(entity["id"]) in task_by_entity
        ]
        remaining_tasks = max(0, valid_tasks - len(selected))
        total_pending = int(conn.execute(
            "SELECT COUNT(*) c FROM events WHERE ai_status='pending_agent'"
        ).fetchone()["c"] or 0)
    if not groups:
        return {
            "prompt": "",
            "task_ids": [],
            "event_ids": [],
            "task_count": 0,
            "event_count": 0,
            "remaining_tasks": 0,
            "remaining_events": total_pending,
            "max_events": event_cap,
            "max_tasks": config.AI_ALL_TASKS_MAX_TASKS,
        }
    built = ai.build_multi_entity_task(groups)
    return {
        "prompt": f"{built['system']}\n\n{built['user']}",
        "task_ids": [int(task["id"]) for task in selected],
        "event_ids": built["event_ids"],
        "task_count": len(selected),
        "event_count": len(built["event_ids"]),
        "entity_names": built["entity_names"],
        "remaining_tasks": remaining_tasks,
        "remaining_events": max(0, total_pending - len(built["event_ids"])),
        "max_events": event_cap,
        "max_tasks": config.AI_ALL_TASKS_MAX_TASKS,
        "promptVersion": built["promptVersion"],
    }


def submit_ai_tasks_batch(
    payload: str | dict[str, Any],
    event_ids: list[int] | None = None,
) -> dict[str, Any]:
    """一次性回填“处理全部任务”的结果：跨实体、以事件ID为键。"""
    with db() as conn:
        if event_ids:
            target_ids = [int(x) for x in event_ids]
        else:
            target_ids = [
                int(row["id"]) for row in conn.execute(
                    "SELECT id FROM events WHERE ai_status='pending_agent' ORDER BY id"
                ).fetchall()
            ]
        if not target_ids:
            raise ValueError("当前没有待处理事件，请刷新队列")
        event_docs: dict[int, list[dict[str, Any]]] = {}
        events: dict[int, dict[str, Any]] = {}
        for event_id in target_ids:
            row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            if not row:
                continue
            event = _event_dict(row)
            if event.get("ai_status") != "pending_agent":
                raise ValueError(f"事件 {event_id} 已处理，请刷新队列后重新复制任务")
            docs = _event_documents(conn, event_id)
            if not docs:
                raise ValueError(f"事件 {event_id} 没有材料，无法定级")
            events[event_id] = event
            event_docs[event_id] = docs
    if not event_docs:
        raise ValueError("待处理事件均不存在，请刷新队列")
    parsed = ai.parse_batch_output(payload, event_docs)
    meta = {
        "status": "ok",
        "provider": config.AI_PROVIDER_NAME or "TRAE Agent",
        "model": config.AI_AGENT_MODEL,
        "latency_ms": 0,
    }
    entity_by_id: dict[int, dict[str, Any]] = {}
    with db() as conn:
        for event_id in events:
            entity_id = int(events[event_id]["entity_id"])
            if entity_id not in entity_by_id:
                entity_by_id[entity_id] = _entity_dict(
                    conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
                )
        for event_id, (facts, raw) in parsed.items():
            entity = entity_by_id[int(events[event_id]["entity_id"])]
            _apply_event_result(conn, entity, event_id, facts, {**meta, "raw": raw})
        # 标记覆盖到的任务：其事件全部已回填。
        covered = set(parsed)
        for task_row in conn.execute(
            "SELECT id, request_meta FROM ai_tasks WHERE status='pending_agent'"
        ).fetchall():
            meta_obj = pj(task_row["request_meta"], {})
            ids = [int(x) for x in (meta_obj.get("event_ids") or [])]
            if not ids:
                raw_event = conn.execute(
                    "SELECT event_id FROM ai_tasks WHERE id=?", (task_row["id"],)
                ).fetchone()
                ids = [int(raw_event["event_id"])] if raw_event and raw_event["event_id"] else []
            if ids and set(ids) <= covered:
                conn.execute(
                    """UPDATE ai_tasks SET status='agent_ok', provider=?, model=?,
                    response_json=?, error='', latency_ms=0 WHERE id=?""",
                    (meta["provider"], meta["model"], j(payload), task_row["id"]),
                )
        for entity_id, entity in entity_by_id.items():
            _merge_same_events(conn, entity_id)
            _consolidate_agent_tasks(conn, entity)
            recalc_entity(conn, entity_id)
        remaining_events = conn.execute(
            "SELECT COUNT(*) c FROM events WHERE ai_status='pending_agent'"
        ).fetchone()["c"]
    return {
        "applied_event_ids": sorted(parsed),
        "entity_count": len(entity_by_id),
        "remaining_events": int(remaining_events or 0),
    }


def flag_event_unrelated(
    event_id: int,
    *,
    reason: str = "",
    operator: str = "admin",
) -> dict[str, Any]:
    """前台人工校正：标记“该舆情与实体无关”，进入待复核队列。"""
    with db() as conn:
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise KeyError("事件不存在")
        old = _event_dict(row)
        now = now_iso()
        due = (datetime.now() + timedelta(days=7)).isoformat(timespec="seconds")
        conn.execute(
            """UPDATE events SET unrelated_flag=1, eval_status='pending_review',
            basis_due_at=?, updated_at=? WHERE id=?""",
            (due, now, event_id),
        )
        note = reason.strip() or "前台标记：该舆情与实体无关"
        log_change(
            conn, entity_id=old["entity_id"], event_id=event_id,
            from_level=old.get("level"), to_level=old.get("level"),
            from_score=old.get("level_score"), to_score=old.get("level_score"),
            action="flag_unrelated", reason=note,
            rule_version=grading.RULE_VERSION, operator=operator,
        )
        conn.execute(
            """INSERT INTO corrections(entity_id, event_id, field, old_value, new_value, reason, operator, created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (old["entity_id"], event_id, "unrelated_flag", "0", "1", note, operator, now),
        )
        recalc_entity(conn, old["entity_id"])
    return get_entity_detail(old["entity_id"])


def batch_review_archive(
    event_ids: list[int],
    *,
    reason: str = "",
    operator: str = "admin",
) -> dict[str, Any]:
    """待复核判定页：批量按原定级归档选中事件。"""
    archived: list[int] = []
    failed: list[dict[str, Any]] = []
    note = reason.strip() or "批量按原定级归档"
    affected: set[int] = set()
    for raw_id in event_ids:
        event_id = int(raw_id)
        try:
            with db() as conn:
                row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
                if not row:
                    raise ValueError("事件不存在")
                event = _event_dict(row)
                level = event.get("level") or "blue"
                basis_list = pj(event.get("level_basis"), []) or []
                if level in {"red", "orange"} and not basis_list:
                    raise ValueError("红色/橙色归档必须先补充定级依据")
                now = now_iso()
                conn.execute(
                    """UPDATE events SET eval_status='effective', basis_due_at=NULL,
                    unrelated_flag=0, archived_at=?, updated_at=? WHERE id=?""",
                    (now, now, event_id),
                )
                log_change(
                    conn, entity_id=event["entity_id"], event_id=event_id,
                    from_level=level, to_level=level,
                    from_score=event.get("level_score"), to_score=event.get("level_score"),
                    action="batch_archive", reason=note,
                    rule_version=grading.RULE_VERSION, operator=operator,
                )
                conn.execute(
                    """INSERT INTO corrections(entity_id, event_id, field, old_value, new_value, reason, operator, created_at)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (event["entity_id"], event_id, "eval_status",
                     event.get("eval_status") or "", "effective", note, operator, now),
                )
                affected.add(int(event["entity_id"]))
            archived.append(event_id)
        except (KeyError, ValueError) as exc:
            failed.append({"id": event_id, "error": str(exc)})
    for entity_id in affected:
        with db() as conn:
            recalc_entity(conn, entity_id)
    return {"archived": archived, "failed": failed}


def batch_review_delete(event_ids: list[int], *, operator: str = "admin") -> dict[str, Any]:
    """待复核判定页：批量删除选中事件。"""
    deleted: list[int] = []
    failed: list[dict[str, Any]] = []
    for raw_id in event_ids:
        event_id = int(raw_id)
        try:
            delete_event(event_id, operator=operator)
            deleted.append(event_id)
        except (KeyError, ValueError) as exc:
            failed.append({"id": event_id, "error": str(exc)})
    return {"deleted": deleted, "failed": failed}


def override_event_level(
    event_id: int,
    level: str,
    *,
    reason: str,
    basis: dict[str, Any] | None = None,
    operator: str = "admin",
) -> dict[str, Any]:
    if level not in {"red", "orange", "yellow", "blue"}:
        raise ValueError("非法等级")
    if level in {"red", "orange"} and not basis:
        raise ValueError("红色/橙色必须提供定级依据")
    with db() as conn:
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise KeyError("事件不存在")
        old = _event_dict(row)
        basis_list = pj(old.get("level_basis"), [])
        if basis:
            basis_list.append(basis)
            _save_basis(conn, old["entity_id"], event_id, basis_list)
        now = now_iso()
        conn.execute(
            """UPDATE events SET level=?, eval_status='effective', level_basis=?,
            basis_due_at=NULL, archived_at=COALESCE(archived_at, ?), updated_at=? WHERE id=?""",
            (level, j(basis_list), now, now, event_id),
        )
        log_change(
            conn, entity_id=old["entity_id"], event_id=event_id,
            from_level=old.get("level"), to_level=level,
            from_score=old.get("level_score"), to_score=old.get("level_score"),
            action="manual_override", reason=reason, rule_version=grading.RULE_VERSION, operator=operator,
        )
        conn.execute(
            """INSERT INTO corrections(entity_id, event_id, field, old_value, new_value, reason, operator, created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (old["entity_id"], event_id, "level", old.get("level"), level, reason, operator, now),
        )
        recalc_entity(conn, old["entity_id"])
    return get_entity_detail(old["entity_id"])


def adjudicate_event(
    event_id: int,
    level: str,
    *,
    reason: str,
    basis: dict[str, Any] | None = None,
    operator: str = "admin",
) -> dict[str, Any]:
    """管理后台对“待复核”事件作出判定，确认等级后完成归档。"""
    if level not in {"red", "orange", "yellow", "blue"}:
        raise ValueError("非法等级")
    if not reason.strip():
        raise ValueError("请填写判定理由")
    with db() as conn:
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise KeyError("事件不存在")
        old = _event_dict(row)
        basis_list = list(pj(old.get("level_basis"), []) or [])
        if basis:
            basis_list.append(basis)
        if level in {"red", "orange"} and not basis_list:
            raise ValueError("红色/橙色归档必须提供定级依据")
        if basis:
            _save_basis(conn, old["entity_id"], event_id, basis_list)
        now = now_iso()
        conn.execute(
            """UPDATE events SET level=?, eval_status='effective', level_basis=?,
            basis_due_at=NULL, unrelated_flag=0, archived_at=?, updated_at=? WHERE id=?""",
            (level, j(basis_list), now, now, event_id),
        )
        log_change(
            conn, entity_id=old["entity_id"], event_id=event_id,
            from_level=old.get("level"), to_level=level,
            from_score=old.get("level_score"), to_score=old.get("level_score"),
            action="adjudicated_archive", reason=reason.strip(),
            rule_version=grading.RULE_VERSION, operator=operator,
        )
        conn.execute(
            """INSERT INTO corrections(entity_id, event_id, field, old_value, new_value, reason, operator, created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (old["entity_id"], event_id, "eval_status", old.get("eval_status"),
             "effective", reason.strip(), operator, now),
        )
        recalc_entity(conn, old["entity_id"])
    return get_entity_detail(old["entity_id"])


def add_event_basis(
    event_id: int,
    basis: dict[str, Any],
    *,
    reason: str = "补充依据",
    operator: str = "admin",
) -> dict[str, Any]:
    if not basis.get("title") or not (basis.get("source") or basis.get("url")):
        raise ValueError("依据必须包含标题与来源/链接")
    with db() as conn:
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise KeyError("事件不存在")
        event = _event_dict(row)
        basis_list = pj(event.get("level_basis"), [])
        basis_list.append(basis)
        _save_basis(conn, event["entity_id"], event_id, basis_list)
        conn.execute(
            "UPDATE events SET level_basis=?, basis_due_at=NULL, updated_at=? WHERE id=?",
            (j(basis_list), now_iso(), event_id),
        )
        conn.execute(
            """INSERT INTO corrections(entity_id, event_id, field, old_value, new_value, reason, operator, created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (event["entity_id"], event_id, "level_basis", j(pj(event.get("level_basis"), [])), j(basis_list), reason, operator, now_iso()),
        )
        recalc_entity(conn, event["entity_id"])
    return get_entity_detail(event["entity_id"])


def set_event_tainted(
    event_id: int,
    tainted: bool,
    *,
    basis: str = "",
    reason: str = "",
    operator: str = "admin",
) -> dict[str, Any]:
    if tainted and not basis:
        raise ValueError("标记劣迹必须填写依据")
    with db() as conn:
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise KeyError("事件不存在")
        old = _event_dict(row)
        conn.execute(
            "UPDATE events SET tainted=?, tainted_basis=?, tainted_revoked_at=?, updated_at=? WHERE id=?",
            (1 if tainted else 0, basis if tainted else None, None if tainted else now_iso(), now_iso(), event_id),
        )
        conn.execute(
            """INSERT INTO corrections(entity_id, event_id, field, old_value, new_value, reason, operator, created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (old["entity_id"], event_id, "tainted", str(old.get("tainted")), str(tainted), reason or basis, operator, now_iso()),
        )
        recalc_entity(conn, old["entity_id"])
    return get_entity_detail(old["entity_id"])


def mark_event_cleared(
    event_id: int,
    *,
    evidence_type: str,
    title: str,
    source: str,
    url: str,
    date_value: str,
    double_reviewed: bool = False,
    operator: str = "admin",
) -> dict[str, Any]:
    if evidence_type not in grading.HARD_EVIDENCE_TYPES:
        raise ValueError("澄清必须使用硬证据：法院胜诉/官方澄清/处罚撤销/指控撤回")
    with db() as conn:
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise KeyError("事件不存在")
        event = _event_dict(row)
        facts = pj(event.get("facts"), {})
        basis = {
            "id": f"clear_{event_id}",
            "type": evidence_type,
            "title": title,
            "source": source,
            "url": url,
            "date": date_value or today_iso(),
            "verified": True,
        }
        facts.setdefault("cleared_basis", []).append(basis)
        facts.setdefault("level_basis", []).append(basis)
        facts["cleared"] = True
        entity = get_entity(event["entity_id"]) or {}
        result = grading.apply_hard_evidence_downgrade(
            event.get("level") or "blue", entity, facts, double_reviewed=double_reviewed
        )
        new_level = result["level"]
        new_status = result["evalStatus"]
        conn.execute(
            "UPDATE events SET cleared=1, cleared_basis=?, level=?, eval_status=?, facts=?, updated_at=? WHERE id=?",
            (j(pj(event.get("cleared_basis"), []) + [basis]), new_level, new_status, j(facts), now_iso(), event_id),
        )
        log_change(
            conn, entity_id=event["entity_id"], event_id=event_id,
            from_level=event.get("level"), to_level=new_level,
            from_score=event.get("level_score"), to_score=event.get("level_score"),
            action="downgrade", reason=f"{result['reason']} / {operator}", rule_version=grading.RULE_VERSION,
        )
        conn.execute(
            """INSERT INTO corrections(entity_id, event_id, field, old_value, new_value, reason, operator, created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (event["entity_id"], event_id, "cleared", "false", "true", title, operator, now_iso()),
        )
        recalc_entity(conn, event["entity_id"])
    return get_entity_detail(event["entity_id"])


def count_entities() -> int:
    with db() as conn:
        return int(conn.execute("SELECT COUNT(*) AS c FROM entities").fetchone()["c"])


def admin_entities(limit: int = 500) -> list[dict[str, Any]]:
    items = list_entities(limit)
    with db() as conn:
        overrides = {
            row["entity_id"]: dict(row)
            for row in conn.execute("SELECT * FROM entity_level_override").fetchall()
        }
    for item in items:
        item["levelOverride"] = overrides.get(item["id"])
        item["levelLabel"] = config.LEVEL_LABELS.get(
            item.get("overall_level"), item.get("overall_level")
        )
    return items


def override_entity_level(
    entity_id: int, level: str, *, reason: str = "", operator: str = "admin"
) -> dict[str, Any]:
    if level not in config.LEVEL_ORDER:
        raise ValueError("非法等级")
    if not reason.strip():
        raise ValueError("请填写人工定级理由")
    with db() as conn:
        entity = conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
        if not entity:
            raise KeyError("实体不存在")
        conn.execute(
            """INSERT INTO entity_level_override(entity_id, level, reason, operator, created_at)
            VALUES (?,?,?,?,?)
            ON CONFLICT(entity_id) DO UPDATE SET
                level=excluded.level, reason=excluded.reason,
                operator=excluded.operator, created_at=excluded.created_at""",
            (entity_id, level, reason.strip(), operator, now_iso()),
        )
        recalc_entity(conn, entity_id)
        log_change(
            conn, entity_id=entity_id, event_id=None,
            from_level=entity["overall_level"], to_level=level,
            from_score=entity["overall_level_score"], to_score=entity["overall_level_score"],
            action="entity_manual_override", reason=reason.strip(),
            rule_version=grading.RULE_VERSION, operator=operator,
        )
    return get_entity_detail(entity_id)


def clear_entity_level_override(entity_id: int, *, operator: str = "admin") -> dict[str, Any]:
    with db() as conn:
        entity = conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
        if not entity:
            raise KeyError("实体不存在")
        override = conn.execute(
            "SELECT * FROM entity_level_override WHERE entity_id=?", (entity_id,)
        ).fetchone()
        if not override:
            raise ValueError("当前没有人工定级")
        conn.execute("DELETE FROM entity_level_override WHERE entity_id=?", (entity_id,))
        aggregated = recalc_entity(conn, entity_id)
        log_change(
            conn, entity_id=entity_id, event_id=None,
            from_level=override["level"], to_level=aggregated["level"],
            from_score=entity["overall_level_score"], to_score=aggregated["levelScore"],
            action="entity_override_revoked", reason="管理员恢复自动定级",
            rule_version=grading.RULE_VERSION, operator=operator,
        )
    return get_entity_detail(entity_id)


def delete_entity(entity_id: int, *, operator: str = "admin") -> dict[str, Any]:
    with db() as conn:
        entity = conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
        if not entity:
            raise KeyError("实体不存在")
        conn.execute("DELETE FROM ai_tasks WHERE entity_id=?", (entity_id,))
        conn.execute("DELETE FROM collection_runs WHERE entity_id=?", (entity_id,))
        conn.execute("DELETE FROM corrections WHERE entity_id=?", (entity_id,))
        conn.execute("DELETE FROM level_change_log WHERE entity_id=?", (entity_id,))
        conn.execute(
            """UPDATE hot_alerts SET entity_id=NULL, event_id=NULL, status='ignored',
            error='实体已删除', updated_at=? WHERE entity_id=?""",
            (now_iso(), entity_id),
        )
        conn.execute("DELETE FROM entities WHERE id=?", (entity_id,))
    return {"deleted": True, "entityId": entity_id, "name": entity["name"], "operator": operator}


def delete_event(event_id: int, *, operator: str = "admin") -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise KeyError("事件不存在")
        entity_id = row["entity_id"]
        entity = conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
        conn.execute("DELETE FROM ai_tasks WHERE event_id=?", (event_id,))
        conn.execute("DELETE FROM corrections WHERE event_id=?", (event_id,))
        conn.execute("DELETE FROM events WHERE id=?", (event_id,))
        recalc_entity(conn, entity_id)
        log_change(
            conn, entity_id=entity_id, event_id=None,
            from_level=row["level"], to_level=None,
            from_score=row["level_score"], to_score=None,
            action="event_deleted", reason=f"管理员删除事件：{row['title']}",
            rule_version=grading.RULE_VERSION, operator=operator,
        )
    detail = get_entity_detail(entity_id)
    detail["deletedEvent"] = {"id": event_id, "title": row["title"], "entityName": entity["name"]}
    return detail


# ---------------------------------------------------------------------------
# 批量收录
# ---------------------------------------------------------------------------
_BATCH_TASKS: set[asyncio.Task] = set()


def get_batch_job(job_id: int) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT * FROM batch_jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        raise KeyError("批量任务不存在")
    job = dict(row)
    job["payload"] = pj(job.get("payload"), {})
    job["results"] = pj(job.get("results"), [])
    return job


def list_batch_jobs(limit: int = 20) -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM batch_jobs ORDER BY id DESC LIMIT ?",
            (max(1, min(limit, 100)),),
        ).fetchall()
    jobs = []
    for row in rows:
        job = dict(row)
        job["payload"] = pj(job.get("payload"), {})
        job["results"] = pj(job.get("results"), [])
        jobs.append(job)
    return jobs


_BATCH_ENTRY_SPLIT = re.compile(r"[|｜]")
_BATCH_ALIAS_SPLIT = re.compile(r"[,，、;；]")


def _parse_batch_entry(raw: str) -> tuple[str, list[str]]:
    """解析批量输入行：`名称 | 别名1,别名2`。"""
    parts = _BATCH_ENTRY_SPLIT.split(str(raw or ""), maxsplit=1)
    name = clean_text(parts[0])
    aliases: list[str] = []
    if len(parts) > 1:
        for alias in _BATCH_ALIAS_SPLIT.split(parts[1]):
            alias = clean_text(alias)
            if alias and alias != name and alias not in aliases:
                aliases.append(alias)
    return name, aliases


async def start_batch_collect(
    names: list[str], *, category: str = "celebrity", max_names: int = 30
) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in names:
        name, aliases = _parse_batch_entry(raw)
        if not name or name in seen:
            continue
        seen.add(name)
        entries.append({"name": name, "aliases": aliases})
    if not entries:
        raise ValueError("请至少填写一个有效名称")
    if len(entries) > max_names:
        raise ValueError(f"单次最多收录 {max_names} 个名称")
    with db() as conn:
        cur = conn.execute(
            """INSERT INTO batch_jobs(kind, payload, status, total, created_at)
            VALUES ('collect', ?, 'running', ?, ?)""",
            (
                j({
                    "names": [entry["name"] for entry in entries],
                    "items": entries,
                    "category": category,
                }),
                len(entries),
                now_iso(),
            ),
        )
        job_id = int(cur.lastrowid)
    task = asyncio.create_task(_run_batch_collect(job_id, entries, category))
    _BATCH_TASKS.add(task)
    task.add_done_callback(_BATCH_TASKS.discard)
    return get_batch_job(job_id)


async def _run_batch_collect(
    job_id: int, entries: list[dict[str, Any]], category: str
) -> None:
    results: list[dict[str, Any]] = []
    # 与单实体收录保持一致：默认串行 + 间隔，避免并发触发搜索引擎限流。
    semaphore = asyncio.Semaphore(config.BATCH_COLLECT_CONCURRENCY)
    delay = config.BATCH_COLLECT_DELAY
    started = 0
    start_lock = asyncio.Lock()

    async def run_one(entry: dict[str, Any]) -> dict[str, Any]:
        nonlocal started
        name = entry["name"]
        async with semaphore:
            async with start_lock:
                is_first = started == 0
                started += 1
            if delay and not is_first:
                await asyncio.sleep(delay)
            try:
                detail = await collect_entity(
                    name=name,
                    category=category,
                    aliases=entry.get("aliases") or None,
                    mode="collect",
                )
                return {
                    "name": name,
                    "ok": True,
                    "entityId": detail.get("id"),
                    "events": len(detail.get("events") or []),
                    "level": detail.get("overall_level"),
                }
            except Exception as exc:  # noqa: BLE001
                return {"name": name, "ok": False, "error": str(exc)}

    tasks = [asyncio.create_task(run_one(entry)) for entry in entries]
    try:
        for future in asyncio.as_completed(tasks):
            results.append(await future)
            with db() as conn:
                conn.execute(
                    "UPDATE batch_jobs SET done=?, results=? WHERE id=?",
                    (len(results), j(results), job_id),
                )
        with db() as conn:
            conn.execute(
                "UPDATE batch_jobs SET status='completed', finished_at=? WHERE id=?",
                (now_iso(), job_id),
            )
    except Exception as exc:  # noqa: BLE001
        with db() as conn:
            conn.execute(
                "UPDATE batch_jobs SET status='failed', error=?, results=?, finished_at=? WHERE id=?",
                (str(exc), j(results), now_iso(), job_id),
            )


# ---------------------------------------------------------------------------
# AI 总量监测
# ---------------------------------------------------------------------------
def ai_stats(limit: int = 20) -> dict[str, Any]:
    cutoff = (
        datetime.now(timezone.utc).astimezone() - timedelta(hours=24)
    ).isoformat(timespec="seconds")
    with db() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM ai_tasks").fetchone()["c"]
        status_rows = conn.execute(
            "SELECT status, COUNT(*) AS c FROM ai_tasks GROUP BY status"
        ).fetchall()
        provider_rows = conn.execute(
            "SELECT provider, COUNT(*) AS c FROM ai_tasks GROUP BY provider ORDER BY c DESC"
        ).fetchall()
        capability_rows = conn.execute(
            "SELECT capability, COUNT(*) AS c FROM ai_tasks GROUP BY capability ORDER BY c DESC"
        ).fetchall()
        summary = conn.execute(
            """SELECT COALESCE(AVG(latency_ms), 0) AS avg_latency,
            COALESCE(SUM(CASE WHEN status IN ('error','failed') THEN 1 ELSE 0 END), 0) AS errors,
            COALESCE(SUM(CASE WHEN status IN ('skipped','fallback','rule_fallback') THEN 1 ELSE 0 END), 0) AS fallback
            FROM ai_tasks"""
        ).fetchone()
        last24 = conn.execute(
            "SELECT COUNT(*) AS c FROM ai_tasks WHERE created_at >= ?", (cutoff,)
        ).fetchone()["c"]
        recent_rows = conn.execute(
            """SELECT t.*, en.name AS entity_name, ev.title AS event_title
            FROM ai_tasks t
            LEFT JOIN entities en ON en.id=t.entity_id
            LEFT JOIN events ev ON ev.id=t.event_id
            ORDER BY t.id DESC LIMIT ?""",
            (max(1, min(limit, 100)),),
        ).fetchall()
    recent = []
    for row in recent_rows:
        item = dict(row)
        item["request_meta"] = pj(item.get("request_meta"), {})
        recent.append(item)
    return {
        "total": total,
        "byStatus": {row["status"] or "unknown": row["c"] for row in status_rows},
        "byProvider": {row["provider"] or "unknown": row["c"] for row in provider_rows},
        "byCapability": {row["capability"] or "unknown": row["c"] for row in capability_rows},
        "last24h": last24,
        "avgLatencyMs": round(float(summary["avg_latency"] or 0), 1),
        "errors": int(summary["errors"] or 0),
        "fallback": int(summary["fallback"] or 0),
        "pendingAgent": next(
            (row["c"] for row in status_rows if row["status"] == "pending_agent"), 0
        ),
        "recent": recent,
    }


def update_platform_status(
    entity_id: int,
    platform: str,
    *,
    status: str,
    note: str = "",
    evidence_url: str = "",
    operator: str = "admin",
) -> dict[str, Any]:
    if status not in config.PLATFORM_STATUS_LABELS:
        raise ValueError("非法平台状态")
    if status.startswith("VERIFIED_") and not evidence_url:
        raise ValueError("已核验状态必须提供核验证据链接")
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM platform_status WHERE entity_id=? AND platform=?", (entity_id, platform)
        ).fetchone()
        if not row:
            raise KeyError("平台记录不存在")
        conn.execute(
            """UPDATE platform_status SET status=?, note=?, evidence_url=?, verified_by=?,
            verified_at=?, method='manual' WHERE id=?""",
            (status, note, evidence_url, operator, now_iso(), row["id"]),
        )
        conn.execute(
            """INSERT INTO corrections(entity_id, event_id, field, old_value, new_value, reason, operator, created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (entity_id, None, f"platform:{platform}", row["status"], status, note, operator, now_iso()),
        )
    return get_entity_detail(entity_id)


def dashboard_stats() -> dict[str, Any]:
    with db() as conn:
        row = conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM entities) AS entities,
                (SELECT COUNT(*) FROM events) AS events,
                (SELECT COUNT(*) FROM events WHERE level='red') AS red,
                (SELECT COUNT(*) FROM events WHERE eval_status='pending_review') AS pending,
                (SELECT COUNT(*) FROM hot_items) AS hot_items,
                (SELECT COUNT(*) FROM collection_runs) AS runs,
                (SELECT COUNT(*) FROM ai_tasks WHERE status='pending_agent') AS ai_pending
            """
        ).fetchone()
    return {
        "entities": row["entities"], "events": row["events"], "red": row["red"],
        "pending": row["pending"], "hotItems": row["hot_items"], "runs": row["runs"],
        "aiPending": row["ai_pending"],
    }


def init_default_data() -> None:
    """预留初始化钩子：当前不写入演示数据，避免污染真实收录。"""
    return


async def reanalyze_event(event_id: int) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            raise KeyError("事件不存在")
        event = _event_dict(row)
        entity = get_entity(event["entity_id"])
        docs = _event_documents(conn, event_id)
    if not entity:
        raise KeyError("实体不存在")
    if not docs:
        raise ValueError("事件没有材料，无法分析")
    facts, meta = await _analyze_event(entity, event, docs)
    with db() as conn:
        log_ai_task(
            conn, entity_id=entity["id"], event_id=event_id, capability="AI-06",
            status=meta.get("status") or "fallback",
            provider=meta.get("provider") or (config.AI_PROVIDER_NAME if meta.get("status") == "ok" else "rule-engine"),
            model=meta.get("model") or "rule-fallback",
            request_meta={"event_id": event_id, "manual": True, **(meta.get("task") or {})},
            response_json=meta.get("raw") or facts,
            error=meta.get("error") or "",
            latency_ms=int(meta.get("latency_ms") or 0),
        )
        _apply_event_result(conn, entity, event_id, facts, meta)
        _merge_same_events(conn, entity["id"])
        _consolidate_agent_tasks(conn, entity)
        recalc_entity(conn, entity["id"])
    return get_entity_detail(entity["id"])
