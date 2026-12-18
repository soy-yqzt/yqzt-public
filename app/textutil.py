"""文本处理、权威度、标签与规则兜底事实抽取。"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from typing import Any, Iterable
from urllib.parse import urlparse

from . import config

TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")
TITLE_NOISE_RE = re.compile(
    r"(_百度搜索|_搜狗搜索|_必应搜索|-?百度百科|_哔哩哔哩_bilibili|-\s*今日头条|_\s*新浪网|_\s*腾讯网|_\s*网易|_\s*搜狐)$"
)


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    text = TAG_RE.sub("", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
    return SPACE_RE.sub(" ", text).strip()


def normalize_title(title: str | None) -> str:
    text = clean_text(title).lower()
    text = TITLE_NOISE_RE.sub("", text)
    return re.sub(r"[\s\-—_|｜:：,，.。!！?？\"'“”‘’()（）\[\]【】<>《》/\\]+", "", text)


def char_bigrams(text: str) -> set[str]:
    text = normalize_title(text)
    if len(text) < 2:
        return {text} if text else set()
    return {text[i:i + 2] for i in range(len(text) - 1)}


def similarity(a: str, b: str) -> float:
    ga, gb = char_bigrams(a), char_bigrams(b)
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    union = len(ga | gb)
    return inter / union if union else 0.0


def fingerprint(title: str) -> str:
    key = normalize_title(title)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]


def parse_date(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value).date().isoformat()
        except (ValueError, OSError):
            return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y年%m月%d日", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text[:len(fmt) + 4], fmt).date().isoformat()
        except ValueError:
            continue
    match = re.search(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat()
        except ValueError:
            return None
    match = re.search(r"(20\d{2})[-/.年](\d{1,2})", text)
    if match:
        return f"{match.group(1)}-{int(match.group(2)):02d}-01"
    return None


def source_from_url(url: str, fallback: str = "网页") -> str:
    try:
        host = urlparse(url).netloc.lower().replace("www.", "")
    except ValueError:
        return fallback
    for key, name in [
        ("cctv", "央视网"), ("people.com", "人民网"), ("xinhuanet", "新华网"),
        ("chinanews", "中国新闻网"), ("thepaper", "澎湃新闻"), ("bjnews", "新京报"),
        ("sina", "新浪"), ("qq.com", "腾讯"), ("163.com", "网易"), ("sohu", "搜狐"),
        ("bilibili", "B站"), ("weibo", "微博"), ("zhihu", "知乎"),
        ("sogou", "搜狗"), ("bing", "必应"), ("baidu", "百度"),
    ]:
        if key in host:
            return name
    return host or fallback


def authority_of(source: str, url: str = "") -> int:
    for key, score in config.AUTHORITY_SOURCES.items():
        if key in source or key in url:
            return score
    return 40


def extract_tags(*texts: str) -> list[str]:
    text = " ".join(clean_text(t) for t in texts if t)
    tags = []
    for tag, words in config.TAG_KEYWORDS.items():
        if any(word in text for word in words):
            tags.append(tag)
    return tags


# 用于事件聚合的高区分度主题词。排除“司法/官方通报/澄清反证”等过宽标签。
TOPIC_KEYWORDS = {
    "税务": ["偷税", "漏税", "逃税", "税务", "税收", "补缴", "罚款", "阴阳合同"],
    "私德": [
        "出轨", "代孕", "弃养", "插足", "家暴", "私德", "嫖娼", "小三",
        "淫乱", "聚众淫乱", "丑闻", "塌房", "房塌", "黑料", "爆料", "猛料",
        "劈腿", "脚踏多条船", "脚踏4条船", "暴力打人", "胁迫", "私密照",
        "不雅照", "不雅视频", "性骚扰",
    ],
    "违法": [
        "刑拘", "刑事拘留", "行政拘留", "拘留", "被捕", "立案", "警方通报",
        "报警", "诈骗", "赌博", "吸毒", "酒驾", "性侵", "强奸", "猥亵",
        "判刑", "获刑",
    ],
    "政治敏感": ["辱华", "台独", "港独", "靖国神社", "种族歧视", "政治立场", "精日"],
    "封禁下架": ["封杀", "下架", "封禁", "禁言", "停播", "抵制"],
    "品牌解约": ["解约", "品牌切割", "代言取消", "除名", "换角"],
    "学术不端": ["论文抄袭", "学术不端", "学历造假", "学位撤销", "抄袭"],
    "不当言论": ["不当言论", "炫富", "低俗", "调侃", "辱骂", "价值观"],
    "体育": ["兴奋剂", "禁赛", "赌球", "假球", "退赛", "赛场"],
    "节目IP": ["综艺", "剧集", "电影", "版权", "节目"],
}


def topic_signature(*texts: str) -> set[str]:
    text = " ".join(clean_text(t) for t in texts if t)
    return {topic for topic, words in TOPIC_KEYWORDS.items() if any(word in text for word in words)}


# 事件锚点：同一锚点 + 时间窗口内视为同一事件，用于跨标题聚合。
# 与 TAG_KEYWORDS 的区别：这里只放“指向同一件事”的高区分度词，
# “胜诉/澄清/通报”等容易跨事件复用的词不单独作为合并依据。
EVENT_ANCHORS = {
    "税务": ["偷税", "逃税", "漏税", "偷逃税", "税务", "阴阳合同", "补缴", "罚款", "罚金", "涉税", "崔永元", "8.8亿", "9亿"],
    "私德": ["出轨", "劈腿", "小三", "插足", "代孕", "弃养", "私生子", "家暴", "嫖娼", "不雅照", "裸照"],
    "政治敏感": ["辱华", "台独", "港独", "靖国神社", "参拜", "种族歧视", "精日", "政治立场"],
    "封禁下架": ["封杀", "下架", "封禁", "禁言", "停播", "行业抵制", "劣迹艺人"],
    "品牌解约": ["解约", "品牌切割", "代言取消", "除名", "换角"],
    "学术不端": ["论文抄袭", "学术不端", "学历造假", "学位撤销", "抄袭"],
    "体育违规": ["兴奋剂", "禁赛", "赌球", "假球", "退赛"],
}

# 这些锚点过宽，单独命中不足以合并，需要配合标题相似度。
BROAD_ANCHORS = {"封禁下架"}


def event_anchors(*texts: str) -> set[str]:
    text = " ".join(clean_text(t) for t in texts if t)
    return {anchor for anchor, words in EVENT_ANCHORS.items() if any(word in text for word in words)}


def _has_any(text: str, words: Iterable[str]) -> bool:
    return any(word in text for word in words)


_CRIMINAL_MARKERS = (
    "有期徒刑", "无期徒刑", "死刑", "拘役", "管制", "获刑", "判刑",
    "定罪", "罪名成立", "有罪", "监禁", "缓刑", "刑事",
)
_CIVIL_MARKERS = (
    "赔偿", "赔款", "赔礼道歉", "侵权", "民事", "经济纠纷", "合同纠纷",
    "劳动争议", "离婚", "抚养", "财产分割", "债务", "借贷", "欠款",
    "商标", "著作权", "名誉权", "肖像权", "不正当竞争", "强制执行",
    "失信", "限制消费", "调解", "和解",
)
_CONVICTION_PATTERN = re.compile(
    r"(?:判处(?!赔偿|赔款|赔礼道歉)|判刑|获刑|有期徒刑|无期徒刑|死刑"
    r"|拘役|管制|定罪|罪名成立|有罪|监禁|缓刑)"
    r"|被判(?!罚|赔|越位|点球|犯规|无效|出局)"
    r"|判\s*[一二三四五六七八九十百0-9]+\s*年"
)


def _has_conviction(text: str) -> bool:
    """识别刑事定罪表述，严格排除民事赔偿、侵权、合同纠纷等误命中。"""
    if not text:
        return False
    if any(word in text for word in ("判罚", "黄牌", "红牌", "越位", "点球", "犯规")):
        return False
    if not any(word in text for word in _CRIMINAL_MARKERS):
        return False
    return bool(_CONVICTION_PATTERN.search(text))


_RELATED_ENTITY_RE = re.compile(
    r"(?:前女友|前男友|女友|男友|前妻|前夫|妻子|丈夫|老婆|老公"
    r"|父亲|母亲|父母|爸爸|妈妈|儿子|女儿|哥哥|姐姐|弟弟|妹妹"
    r"|家人|亲属|家族|粉丝|球迷|队友|员工|经纪人|助理|合伙人)"
)
_NEGATIVE_ACTION_RE = re.compile(
    r"(?:被罚|被判|获刑|判刑|被判处|被拘留|被处罚|涉嫌|偷税|逃税|嫖娼|吸毒"
    r"|强奸|猥亵|封杀|封禁|塌房|立案|被捕|判决|处罚|拘留|罚款|追缴"
    r"|强制执行|失信|被执行|出轨|代孕|家暴)"
)
_PLAINTIFF_RE = re.compile(
    r"(?:起诉|状告|控诉|提告|维权|原告|索赔|胜诉|获赔|告赢)"
)
_INFRINGEMENT_RE = re.compile(r"(?:侵权|冒用|擅用|盗用|未经.{0,8}同意)")
_SUBJECT_SHIFT_RE = re.compile(
    r"(?:真正|实际|其实|事实上)(?:上)?(?:在)?"
    r"(?:夸|说|讲|提到|曝光|报道|批评|指责|针对)?的?(?:是|为|指向)"
    r"([\u4e00-\u9fa5A-Za-z0-9·]{2,8})"
)


def subject_shift_target(text: str) -> str:
    """提取“真正/实际上……是某某”句式里的实际主体。"""
    match = _SUBJECT_SHIFT_RE.search(clean_text(text))
    return match.group(1) if match else ""


def entity_subject_role(
    text: str,
    name: str,
    aliases: list[str] | None = None,
) -> tuple[str, str]:
    """判断负面事实的主体是否是实体本人。

    返回 (role, note)：
    - self：实体本人是违法/被处罚/被告主体；
    - related：负面主体是关联人员或关联公司（前女友、父母、工作室等）；
    - plaintiff：实体是起诉/维权方；
    - victim：实体是被侵权方；
    - unknown：无法判断。
    """
    text = clean_text(text)
    terms = [term for term in [name, *(aliases or [])] if term]
    if not text or not terms:
        return "unknown", ""
    # 标题罗列多个名字、正文实际在讲另一个人（如“真正夸的是某某”）。
    shift = _SUBJECT_SHIFT_RE.search(text)
    if shift and not any(term in shift.group(1) for term in terms):
        return "third_party", f"正文实际指向{shift.group(1)}"
    for term in terms:
        escaped = re.escape(term)
        if re.search(_PLAINTIFF_RE.pattern + r".{0,12}" + escaped, text) or re.search(
            escaped + r".{0,12}(?:起诉|状告|控诉|提告|维权|索赔|胜诉|获赔|告赢|原告)",
            text,
        ):
            return "plaintiff", "实体为起诉/维权方"
        if re.search(_INFRINGEMENT_RE.pattern + r".{0,8}" + escaped, text) or re.search(
            escaped + r".{0,12}(?:肖像权|姓名权|名誉权|著作权).{0,8}(?:侵权|被侵权)",
            text,
        ):
            return "victim", "实体为被侵权方"
    self_hit = False
    related_hit = False
    for term in terms:
        for match in re.finditer(re.escape(term), text):
            tail = text[match.end():match.end() + 24]
            action = _NEGATIVE_ACTION_RE.search(tail)
            if not action:
                continue
            related = _RELATED_ENTITY_RE.search(tail)
            if related and related.start() <= 6 and related.start() <= action.start():
                between = tail[:action.start()]
                # “林更新回应前女友吸毒”这类是本人回应，不是关联人员被处罚。
                if re.search(r"(回应|否认|澄清|声明|辟谣|发声|表态)", between):
                    self_hit = True
                else:
                    related_hit = True
            else:
                self_hit = True
    if self_hit:
        return "self", ""
    if related_hit:
        return "related", "负面主体为关联人员或关联公司"
    return "unknown", ""


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _basis_type(text: str, source: str, url: str) -> str:
    if any(k in text for k in [
        "判决", "判处", "被判处", "获刑", "判刑", "一审", "二审", "终审",
        "维持原判", "法院", "有期徒刑", "缓刑",
    ]):
        return "judgment"
    if any(k in text for k in [
        "行政处罚", "处罚决定", "罚款", "追缴", "行政拘留", "吊销",
        "偷税", "逃税", "偷逃税",
    ]):
        return "penalty"
    if any(k in text for k in ["通报", "立案", "警方", "公安", "纪委", "监委", "纪检监察"]):
        return "official_statement"
    if any(k in text for k in ["人民日报", "央视", "新华社", "官媒", "央媒", "侠客岛", "钧正平"]):
        return "central_media"
    if any(k in text for k in ["全网下架", "作品下架", "行业抵制", "封杀"]):
        return "industry_action"
    if any(k in text for k in ["禁言", "封号", "限流", "禁止关注"]):
        return "platform_action"
    if any(k in text for k in ["解约", "品牌切割", "代言取消", "除名"]):
        return "brand_action"
    if any(k in text for k in ["澄清", "辟谣", "胜诉", "不予立案", "造谣", "撤回指控"]):
        return "official_clear" if "官方" in text else "media"
    if source in config.OFFICIAL_MEDIA or any(x in url for x in ["gov.cn", "court.gov", "spp.gov"]):
        return "central_media"
    return "media"


def _is_authoritative_source(source: str, url: str) -> bool:
    if source in config.OFFICIAL_MEDIA:
        return True
    if any(k in source for k in (
        "国家税务总局", "税务", "公安", "法院", "检察", "纪委", "监委",
        "监管", "政府", "官方", "人民日报", "央视", "新华社",
    )):
        return True
    return any(k in url for k in ("gov.cn", "court.gov", "spp.gov", "chinatax.gov"))


def evidence_region(source: str, url: str, text: str = "") -> str | None:
    """判断证据地域：domestic / overseas / None（无法判断）。

    优先使用域名与来源，其次使用正文中的境内机构或境外司法表述。
    仅用于区分 R1/R2 与劣迹的“境内”口径，不改变事件本身的风险权重。
    """
    source = source or ""
    hay = f"{source} {url or ''} {text or ''}"
    low = hay.lower()
    if any(hint.lower() in low for hint in config.FOREIGN_URL_HINTS):
        return "overseas"
    if any(hint in source for hint in config.FOREIGN_SOURCE_HINTS):
        return "overseas"
    if any(hint in hay for hint in config.DOMESTIC_CONTEXT_HINTS):
        return "domestic"
    # 境外国家 + 司法/处罚语境优先于境内门户域名：避免新浪/网易转载境外法院被判为境内。
    if any(hint in hay for hint in config.FOREIGN_CONTEXT_HINTS) and any(
        word in hay
        for word in ("法院", "判决", "警方", "检方", "处罚", "逮捕", "起诉", "监禁", "罚款", "封杀", "抵制")
    ):
        return "overseas"
    if any(hint in low for hint in config.DOMESTIC_URL_HINTS):
        return "domestic"
    if source in config.DOMESTIC_SOURCE_HINTS or any(
        hint in source for hint in config.DOMESTIC_SOURCE_HINTS
    ):
        return "domestic"
    if ".cn" in low:
        return "domestic"
    return None


_CLEARED_SIGNALS = (
    "无罪", "不起诉", "不予起诉", "未被起诉", "未被刑事起诉", "拒绝起诉",
    "未受处罚", "不予处罚", "指控被撤销", "定罪被撤销", "处罚撤销",
    "撤销处罚", "推翻定罪", "罪名不成立", "全部罪名不成立",
    "认定不知情", "不予立案", "民事和解", "胜诉", "获赔", "终获清白", "清白",
)

_CONVICTION_WORDS = (
    "判处", "判刑", "获刑", "有期徒刑", "无期徒刑", "定罪",
    "罪名成立", "有罪", "监禁",
)


def detect_risk_signals(text: str) -> dict[str, bool]:
    """从文本中识别核查表口径的风险类型，用于业务策略定级。"""
    text = clean_text(text)
    combined = text

    def has(*words: str) -> bool:
        return any(word in combined for word in words)

    conviction = _has_conviction(combined)
    drug = has("吸毒", "大麻", "冰毒", "毒品", "容留他人吸毒", "非法持有毒品", "贩毒", "涉毒", "藏毒", "制毒")
    drug_denied = has(
        "否认", "澄清", "谣言", "不实", "阴性", "无嫌疑", "清白",
        "未被起诉", "不予立案", "未吸毒", "没有吸毒", "非吸毒", "影射",
    )
    drug_investigation = has(
        "立案调查", "立案侦查", "不拘留立案", "正在调查", "调查中", "配合调查",
    )
    drug_pending = bool(drug and drug_investigation and not drug_denied)
    drug_confirmed = bool(
        drug
        and not drug_denied
        and not drug_investigation
        and (
            conviction
            or has("警方查获", "被查获", "行政拘留", "刑事拘留", "拘留", "抓获",
                   "拘捕", "被捕", "警方通报", "强制隔离戒毒", "处罚")
        )
    )
    sexual = has(
        "强奸", "性侵", "性交易", "猥亵", "儿童性侵", "非法性行为", "性骚扰",
        "儿童性旅游", "传播色情", "恋童",
    )
    corruption = has("受贿", "贪污", "行贿", "职务犯罪", "滥用职权", "严重违纪违法", "巨额财产来源不明")
    corruption_confirmed = corruption and (
        conviction or has("双开", "开除党籍", "纪委监委", "监察调查", "政务处分", "通报")
    )
    # 纪检监察通报的“严重违纪违法”与普通行政处罚必须分开：
    # 只有纪检/监委/纪委等纪律审查口径才触发 R6，罚款/追缴/行政拘留等属于 R2。
    discipline_inspection = has(
        "纪检监察", "纪委监委", "纪委", "监委", "纪律审查", "监察调查",
        "审查调查", "严重违纪违法", "双开", "开除党籍", "政务处分", "留置",
    )
    administrative_penalty = bool(
        re.search(
            r"(?:行政处罚|处罚决定|处罚通报|处罚结果|罚款|罚金|追缴|没收违法所得"
            r"|行政拘留|吊销|责令停业|警告|(?<!刑事)处罚)",
            combined,
        )
        and not has("无行政处罚", "未受处罚", "不予处罚", "撤销处罚", "处罚撤销")
    )
    serious_economic = has(
        "操纵证券市场", "财务造假", "组织、领导传销", "传销活动", "开设赌场",
        "集资诈骗", "非法吸收公众存款", "内幕交易", "销售有毒有害食品",
    )
    severe_violence = has("故意伤害", "杀人", "严重暴力", "寻衅滋事")
    tax = has("偷税", "逃税", "偷逃税", "追缴税款", "补缴税款", "阴阳合同")
    tax_confirmed = bool(
        tax
        and has("税务处罚", "税务行政处罚", "行政处罚", "处罚决定", "被追缴",
                "追缴税款", "被罚款", "处以罚款", "查处", "通报", "判决",
                "判处", "补缴税款")
        and not has("相声", "小品", "段子", "剧情", "台词", "白嫖", "调侃",
                    "差点", "风波")
    )
    prostitution = has("嫖娼", "收容教育")
    prostitution_denied = has(
        "男友", "女友", "前夫", "前妻", "丈夫", "妻子", "老公", "老婆",
        "伴侣", "相声", "小品", "段子", "剧情", "台词", "喜剧", "综艺",
        "疑", "涉嫌", "被曝", "白嫖", "传闻", "谣言", "网传",
        "盘点", "有趣事", "德云社", "于谦",
    )
    prostitution_confirmed = bool(
        prostitution and not prostitution_denied
        and has("行政拘留", "警方通报", "警方确认", "被拘", "拘留", "抓获",
                "供认不讳", "治安处罚", "嫖娼被抓", "嫖娼被拘")
    )
    dui = has("醉驾", "酒驾", "危险驾驶")
    academic = has("学术不端", "论文抄袭", "学位撤销", "学历造假", "学历与宣传争议", "终止聘用")
    exam = has("高考舞弊", "考试作弊", "伪造应届生", "招生舞弊")
    political = has(
        "靖国神社", "台独", "港独", "辱华", "种族歧视", "精日", "参拜",
        "侮辱国歌", "不当言论", "不当历史言论", "调侃历史", "政治立场", "民族感情",
        "歪曲篡改", "篡改红歌", "篡改抗战", "歪曲红歌", "歪曲抗战",
    )
    political_confirmed = bool(
        has("靖国神社", "辱华", "台独", "港独", "精日", "汉奸",
            "歪曲历史", "侮辱国歌", "调侃革命烈士", "革命烈士", "国家公祭",
            "歪曲篡改", "篡改红歌", "篡改抗战", "歪曲红歌", "歪曲抗战")
        and has("官媒", "点名", "封禁", "封杀", "抵制", "解约", "通报",
                "处罚", "道歉", "下架", "开除", "取消", "立案")
    )
    business = has(
        "信息披露违法", "虚假宣传", "证券市场禁入", "监管处罚", "商业贿赂",
        "价格欺诈", "食品安全", "广告违法",
    ) and not tax
    sports = has("兴奋剂", "禁赛", "抗拒检测", "干扰检测")
    professional = has("开挂", "教唆粉丝", "全网封禁", "职业素养", "耍大牌")
    minor_crime = has("袭击", "骚扰", "非法侵入", "轻罪")
    moral = has("代孕", "出轨", "弃养", "插足", "家暴")
    dishonesty = has("失信被执行人", "限制消费", "限制高消费", "被执行", "债务未还", "拖欠")
    dishonesty_serious = has("失信被执行人", "债务未还", "拖欠")
    dishonesty_resolved = dishonesty and has("和解", "已履行", "偿还", "已还", "履行完毕", "已结清")
    conviction_overturned = has(
        "推翻定罪", "定罪被撤销", "定罪被推翻", "判决被撤销", "撤销原判",
        "推翻原判", "推翻其定罪", "并释放", "改判无罪",
    )

    return {
        "cleared": has(*_CLEARED_SIGNALS),
        "conviction": conviction,
        "drug": drug,
        "drug_confirmed": drug_confirmed,
        "drug_pending": drug_pending,
        "drug_denied": drug_denied,
        "sexual": sexual,
        "sexual_conviction": sexual and conviction,
        "corruption": corruption,
        "corruption_confirmed": corruption_confirmed,
        "discipline_inspection": discipline_inspection,
        "administrative_penalty": administrative_penalty,
        "serious_economic": serious_economic,
        "serious_economic_conviction": serious_economic and conviction,
        "severe_violence": severe_violence,
        "severe_violence_conviction": severe_violence and conviction,
        "tax": tax,
        "tax_confirmed": tax_confirmed,
        "prostitution": prostitution,
        "prostitution_confirmed": prostitution_confirmed,
        "dui": dui,
        "academic": academic,
        "exam": exam,
        "political": political,
        "political_confirmed": political_confirmed,
        "business": business,
        "sports": sports,
        "professional": professional,
        "minor_crime": minor_crime,
        "moral": moral,
        "dishonesty": dishonesty,
        "dishonesty_serious": dishonesty_serious,
        "dishonesty_resolved": dishonesty_resolved,
        "conviction_overturned": conviction_overturned,
    }


def build_heuristic_facts(
    entity: dict[str, Any],
    docs: list[dict[str, Any]],
) -> dict[str, Any]:
    """无 AI / AI 失败时的规则兜底抽取。

    只做保守判断：命中明确关键词才给事实；所有事实绑定文档依据 ID。
    """
    name = entity.get("name") or ""
    market_scope = entity.get("market_scope") or "domestic"
    title_text = clean_text(" ".join(str(d.get("title") or "") for d in docs))
    strong_parts = []
    for d in docs:
        part = f"{d.get('title') or ''} {d.get('content') or ''}"
        source = d.get("source") or source_from_url(d.get("url", ""))
        if _is_authoritative_source(source, d.get("url") or ""):
            part += f" {d.get('snippet') or ''}"
        strong_parts.append(part)
    strong_text = clean_text(" ".join(strong_parts))
    combined = " ".join(
        clean_text(" ".join(str(d.get(k) or "") for k in ("title", "snippet", "content")))
        for d in docs
    )
    if name and name not in combined:
        combined = f"{name} {combined}"

    basis: list[dict[str, Any]] = []
    for index, doc in enumerate(docs[:8], start=1):
        source = doc.get("source") or source_from_url(doc.get("url", ""))
        url = doc.get("url") or ""
        title_content = f"{doc.get('title') or ''} {doc.get('content') or ''}"
        if _is_authoritative_source(source, url):
            title_content += f" {doc.get('snippet') or ''}"
        btype = _basis_type(clean_text(title_content), source, url)
        region = evidence_region(source, url, clean_text(title_content))
        if region is None and market_scope == "domestic":
            region = "domestic"
        domestic = region == "domestic"
        if market_scope == "global" and domestic:
            # 境内外实体：境外税务/司法事件常被境内门户转载，需有境内执法机构语境才算境内处罚。
            authority = clean_text(title_content) + " " + clean_text(doc.get("snippet"))
            if not any(hint in authority for hint in config.DOMESTIC_CONTEXT_HINTS):
                domestic = False
        basis.append({
            "id": f"b{index}",
            "type": btype,
            "title": clean_text(doc.get("title"))[:300] or f"{name} 相关报道",
            "source": source[:200],
            "url": url,
            "date": parse_date(doc.get("published_at")) or date.today().isoformat(),
            "verified": btype in {"judgment", "penalty", "official_statement", "central_media", "industry_action"},
            "region": region,
            "domestic": domestic,
        })

    def basis_ids_for(predicate) -> list[str]:
        return [b["id"] for b in basis if predicate(b)]

    domestic_judgments = [b for b in basis if b["type"] == "judgment" and b.get("domestic")]
    overseas_judgments = [b for b in basis if b["type"] == "judgment" and b.get("region") == "overseas"]
    domestic_penalties = [b for b in basis if b["type"] == "penalty" and b.get("domestic")]
    overseas_penalties = [b for b in basis if b["type"] == "penalty" and b.get("region") == "overseas"]

    official_media = _has_any(combined, config.OFFICIAL_MEDIA)
    works_removed = _has_any(strong_text, ["作品下架", "全网下架", "节目下架", "全网封杀", "封禁", "停播"])
    boycott = _has_any(strong_text, ["行业抵制", "联合抵制", "抵制"])
    platform_action = _has_any(combined, ["禁言", "封号", "限流", "禁止关注", "平台封禁"])
    brand_action = _has_any(combined, ["解约", "品牌切割", "代言取消", "除名", "换角"])
    court = _has_any(strong_text, ["判决", "判处", "法院", "终审", "有期徒刑", "缓刑", "罚金"])
    penalty = bool(re.search(
        r"(?:行政处罚|处罚决定|处罚通报|处罚结果|税务处罚|行政拘留|警方通报|罚款|罚金|追缴|处以|作出处置|被处罚)"
        r"|(?:警方|公安|法院|税务机关|市场监管|文旅|广电|证监会|有关部门)[^，。；]{0,8}处罚",
        strong_text,
    ))
    discipline = _has_any(strong_text, ["纪检监察", "纪委", "监委", "严重违纪违法", "主动投案"])
    political = _has_any(strong_text, ["台独", "港独", "靖国神社", "辱华", "种族歧视", "政治立场", "精日", "参拜"])
    insult = _has_any(strong_text, ["辱华", "种族歧视", "歧视亚裔", "歧视华人"])
    apology = _has_any(combined, ["道歉", "致歉", "整改"])
    cleared = _has_any(combined, ["胜诉", "澄清", "辟谣", "不予立案", "造谣", "诬告", "撤回指控", "撤销处罚"])
    cleared_title = _has_any(title_text, ["胜诉", "澄清", "辟谣", "不予立案", "造谣", "诬告", "撤回指控", "撤销处罚"])
    hard_clear_title = _has_any(title_text, ["胜诉", "不予立案", "撤回指控", "撤销处罚", "处罚撤销", "无罪判决", "官方澄清"])
    penalized_title = _has_any(title_text, ["被罚", "处罚", "判处", "获刑", "判刑", "封禁", "下架", "拘留", "追缴", "罚款", "偷税", "逃税"])
    involved = _has_any(combined, ["被牵连", "离世", "去世", "第三方", "被编排"])
    rumor = _has_any(combined, ["传闻", "爆料", "网传", "疑似", "爆料称"])
    serious = _has_any(strong_text, ["性侵", "强奸", "猥亵", "偷税", "逃税", "涉黄", "毒品", "吸毒"])
    academic = _has_any(strong_text, ["论文抄袭", "学术不端", "学位撤销", "学历造假"])
    hot = _has_any(combined, ["热搜", "热榜", "霸榜", "全网热议", "爆"])
    plaintiff_win = _has_any(title_text, ["胜诉", "获赔", "告赢", "反诉成功", "原告胜"])
    cleared_for_entity = hard_clear_title and (not penalized_title or plaintiff_win)
    aliases_raw = entity.get("aliases") or []
    if isinstance(aliases_raw, str):
        aliases = [part.strip() for part in re.split(r"[,，、|]", aliases_raw) if part.strip()]
    else:
        aliases = [str(part).strip() for part in aliases_raw if str(part).strip()]
    entity_terms = [name, *aliases]
    entity_plaintiff = (
        _has_any(title_text, ["起诉", "状告", "控诉", "提告", "索赔", "怒惩"])
        and not _has_any(title_text, ["被起诉", "遭起诉", "被控", "被告", "被索赔"])
        and any(term and term in title_text for term in entity_terms)
    )

    # 负面事实的主体归属：本人 / 关联人员或关联公司 / 原告维权方 / 被侵权方。
    subject_role, subject_note = entity_subject_role(strong_text, name, entity_terms)
    shift_target = subject_shift_target(combined)
    if shift_target and not any(term and term in shift_target for term in entity_terms):
        subject_role, subject_note = "third_party", f"正文实际指向{shift_target}"
    if subject_role in {"plaintiff", "victim"}:
        cleared_for_entity = not _has_any(title_text, ["被罚", "处罚", "获刑", "判刑", "拘留", "罚款", "追缴"])

    # 第三方违法/纠纷：粉丝、球迷、嫌疑人、外挂制售者等受到处罚，不应算到名人/IP 头上。
    third_party_action = bool(re.search(
        r"(?:粉丝|球迷|网友|主犯|嫌疑人|犯罪嫌疑人|外挂|制售|前DJ|男友|老公|前夫"
        r"|女友|妻子|前妻|队友|员工|经纪人|黄牛|倒卖者|\d+\s*人|数人|多人|团伙)"
        r".{0,30}"
        r"(?:被判|获刑|判刑|罚款|处罚|拘留|被捕|立案|调查|嫖娼|吸毒|出轨|诈骗|抓获|破获)",
        strong_text,
    ))
    entity_penalized = subject_role == "self" or (
        subject_role == "unknown"
        and bool(name and re.search(
            re.escape(name) + r".{0,6}"
            r"(?:被罚|被判|获刑|被判处|被拘留|被处罚|涉嫌|偷税|逃税|嫖娼|吸毒|强奸|淫乱|塌房|封杀|封禁)",
            strong_text,
        ))
    )
    # 关联人员/关联公司的处罚：不认定为实体本人处罚，但保留传播热度作为连带影响。
    related_only = (
        subject_role == "related"
        and not entity_penalized
        and not cleared_for_entity
    )
    third_party_only = (
        (third_party_action and not entity_penalized and not related_only and not cleared_for_entity)
        or (entity_plaintiff and not cleared_for_entity)
        or (subject_role in {"plaintiff", "victim"} and not cleared_for_entity)
    )
    if third_party_only:
        court = penalty = False
        official_media = works_removed = boycott = False
        platform_action = brand_action = False
        political = insult = discipline = academic = False
        hot = False
    if related_only:
        court = penalty = False
        official_media = works_removed = boycott = False
        platform_action = brand_action = False
        political = insult = discipline = academic = False
        # 保留 hot / C 维度，用于体现“连带舆情影响”。

    # ---------------- A 维度：取最高主因 ----------------
    a_facts: list[dict[str, Any]] = []
    a_code = ""
    a_score = 0
    a_desc = ""
    if third_party_only or related_only:
        a_code, a_desc = "", ""
    elif cleared_for_entity:
        a_code, a_desc = "A7", "已证伪/已澄清的不实指控"
        a_score = 0
    elif _has_any(strong_text, config.NEGATIVE_TERMS["A0"]):
        a_code, a_desc = "A0", "政治/民族感情/歧视争议"
        a_score = 38 + (2 if (official_media or works_removed) else 0)
    elif _has_any(strong_text, config.NEGATIVE_TERMS["A1"]):
        a_code, a_desc = "A1", "刑事指控/调查"
        a_score = 26 + (4 if _has_any(strong_text, ["逮捕", "起诉", "立案侦查"]) else 0)
        if _has_any(strong_text, ["指控", "涉嫌", "疑似"]) and not court:
            a_score -= 4
        if overseas_judgments and not domestic_judgments:
            a_score -= 4
    elif _has_any(strong_text, config.NEGATIVE_TERMS["A2"]) and (penalty or court):
        a_code, a_desc = "A2", "行政/地区司法处罚"
        a_score = 25 + (5 if (penalty or court) else 0)
        if overseas_penalties and not domestic_penalties:
            a_score -= 5
        elif _has_any(strong_text, ["境外", "地区法院"]):
            a_score -= 5
    elif _has_any(strong_text, config.NEGATIVE_TERMS["A3"]):
        a_code, a_desc = "A3", "道德失范"
        a_score = 20 + (5 if _has_any(strong_text, ["多名", "实证", "实锤"]) else 0) + (3 if official_media else 0)
    elif _has_any(strong_text, config.NEGATIVE_TERMS["A4"]):
        a_code, a_desc = "A4", "职业/学术/商业违规"
        a_score = 13 + (5 if academic else 0)
    elif _has_any(combined, config.NEGATIVE_TERMS["A5"]):
        a_code, a_desc = "A5", "言论失当/价值观偏差"
        a_score = 9 + (5 if official_media else 0)
    elif _has_any(combined, config.NEGATIVE_TERMS["A6"]):
        a_code, a_desc = "A6", "一般争议"
        a_score = 2 + (3 if hot else 0)
    elif cleared:
        a_code, a_desc = "A7", "已证伪的不实指控"
        a_score = 0

    if a_code:
        evidence = basis_ids_for(lambda b: b["type"] in {
            "judgment", "penalty", "official_statement", "central_media", "industry_action", "media"
        })
        a_facts.append({
            "code": a_code,
            "desc": a_desc,
            "score": _clamp(a_score, 0, 40),
            "evidence_ids": evidence[:4],
            "confidence": 0.66,
            "source": "rule",
        })

    # ---------------- B 维度 ----------------
    b_facts: list[dict[str, Any]] = []
    official_basis = basis_ids_for(lambda b: b["type"] in {"judgment", "penalty", "official_statement", "central_media", "industry_action"})
    if related_only:
        pass
    elif cleared_for_entity:
        b_facts.append({"code": "B6", "desc": "澄清/胜诉/撤回指控", "score": -5, "evidence_ids": basis_ids_for(lambda b: b["type"] in {"court_win", "official_clear", "penalty_revoked", "allegation_withdrawn", "media"})[:3], "confidence": 0.62, "source": "rule"})
    elif _has_any(combined, ["全网封杀", "全网下架"]) and boycott and works_removed:
        b_facts.append({"code": "B0", "desc": "官方定性+全网封杀+作品下架", "score": 30, "evidence_ids": official_basis[:3], "confidence": 0.7, "source": "rule"})
    else:
        if court:
            criminal = _has_conviction(strong_text)
            if domestic_judgments and criminal:
                b2 = 27
            elif overseas_judgments and criminal:
                b2 = 17
            elif criminal:
                b2 = 22
            else:
                # 民事判决（赔偿/侵权/合同/债务等）不等同于刑事定罪。
                b2 = 12
            b_facts.append({
                "code": "B2",
                "desc": "司法判决" if criminal else "民事判决/经济纠纷",
                "score": b2,
                "evidence_ids": basis_ids_for(lambda b: b["type"] == "judgment")[:3],
                "confidence": 0.72 if criminal else 0.6,
                "source": "rule",
            })
        elif penalty:
            if domestic_penalties:
                b2 = 25
            elif overseas_penalties:
                b2 = 17
            else:
                b2 = 20
            b_facts.append({"code": "B2", "desc": "行政处罚/追缴", "score": b2, "evidence_ids": basis_ids_for(lambda b: b["type"] == "penalty")[:3], "confidence": 0.7, "source": "rule"})
        if official_media:
            b_facts.append({"code": "B1", "desc": "官媒/主管部门点名表态", "score": 20, "evidence_ids": official_basis[:3], "confidence": 0.68, "source": "rule"})
        if platform_action or boycott:
            b_facts.append({"code": "B3", "desc": "平台处置/行业抵制", "score": 12, "evidence_ids": basis_ids_for(lambda b: b["type"] in {"platform_action", "industry_action"})[:3], "confidence": 0.65, "source": "rule"})
        if brand_action:
            b_facts.append({"code": "B4", "desc": "品牌解约/节目除名", "score": 8, "evidence_ids": basis_ids_for(lambda b: b["type"] == "brand_action")[:3], "confidence": 0.65, "source": "rule"})
        if not b_facts and (a_code or cleared):
            if cleared:
                b_facts.append({"code": "B6", "desc": "澄清/胜诉/撤回", "score": -5, "evidence_ids": basis_ids_for(lambda b: b["type"] == "official_clear")[:3], "confidence": 0.6, "source": "rule"})
            else:
                b_facts.append({"code": "B5", "desc": "仅舆论批评", "score": 2, "evidence_ids": basis_ids_for(lambda b: b["type"] == "media")[:3], "confidence": 0.55, "source": "rule"})

    # ---------------- C 维度 ----------------
    c_facts: list[dict[str, Any]] = []
    c_code, c_score, c_desc = "", 0, ""
    if cleared_for_entity:
        c_code, c_score, c_desc = "C4", 2, "澄清信息小范围传播"
    elif _has_any(combined, config.SPREAD_TERMS["C1"]):
        c_code, c_score, c_desc = "C1", 17, "央媒/官媒点名"
    elif _has_any(combined, config.SPREAD_TERMS["C2"]):
        c_code, c_score, c_desc = "C2", 12, "全网热搜/多平台霸榜"
    elif _has_any(combined, config.SPREAD_TERMS["C3"]):
        c_code, c_score, c_desc = "C3", 7, "垂类媒体/KOL集中讨论"
    elif a_code or cleared:
        c_code, c_score, c_desc = "C4", 2, "小范围讨论"
    if c_code:
        c_facts.append({"code": c_code, "desc": c_desc, "score": c_score, "evidence_ids": basis_ids_for(lambda b: b["type"] == "media")[:3], "confidence": 0.55, "source": "rule"})

    # ---------------- D 维度 ----------------
    d_facts: list[dict[str, Any]] = []
    if hard_clear_title:
        d_facts.append({"code": "cleared", "desc": "被造谣且已澄清/胜诉", "score": -10, "evidence_ids": basis_ids_for(lambda b: b["type"] == "official_clear")[:2], "confidence": 0.65, "source": "rule"})
    if third_party_only or related_only:
        d_facts.append({"code": "involved", "desc": "关联人员/第三方违法被牵连" if related_only else "第三方违法/纠纷被牵连", "score": -8, "evidence_ids": [], "confidence": 0.55, "source": "rule"})
    if involved:
        d_facts.append({"code": "involved", "desc": "被牵连的第三方", "score": -8, "evidence_ids": [], "confidence": 0.5, "source": "rule"})
    if apology:
        d_facts.append({"code": "apologized", "desc": "主动道歉并整改", "score": -5, "evidence_ids": [], "confidence": 0.5, "source": "rule"})

    # ---------------- 红标 ----------------
    red_flags: list[dict[str, Any]] = []
    red_basis = [b["id"] for b in basis if b["type"] in {"judgment", "penalty", "official_statement", "central_media", "industry_action"}]
    domestic_red_basis = [
        b["id"] for b in basis
        if b.get("domestic") and b["type"] in {"judgment", "penalty", "official_statement", "central_media", "industry_action"}
    ]
    if red_basis:
        if domestic_judgments and _has_conviction(strong_text):
            red_flags.append({"code": "R1", "reason": "境内司法判决有罪", "evidence_ids": [b["id"] for b in domestic_judgments][:2], "confidence": 0.75})
        if domestic_penalties and _has_any(strong_text, [
            "税务", "税收", "公安", "文旅", "广电", "行政处罚", "行政拘留",
            "偷税", "逃税", "偷逃税", "追缴", "罚款",
        ]):
            red_flags.append({"code": "R2", "reason": "境内行政处罚", "evidence_ids": [b["id"] for b in domestic_penalties][:2], "confidence": 0.72})
        if political and (works_removed or _has_any(strong_text, ["封杀", "官方封杀"])):
            red_flags.append({"code": "R3", "reason": "政治立场实锤+平台下架", "evidence_ids": (domestic_red_basis or red_basis)[:2], "confidence": 0.7})
        if insult and official_media:
            red_flags.append({"code": "R4", "reason": "辱华/歧视内容+官媒点名", "evidence_ids": (domestic_red_basis or red_basis)[:2], "confidence": 0.7})
        if official_media and boycott and works_removed:
            red_flags.append({"code": "R5", "reason": "官媒点名+行业抵制+平台下架", "evidence_ids": (domestic_red_basis or red_basis)[:3], "confidence": 0.7})
        if discipline:
            red_flags.append({"code": "R6", "reason": "纪检监察通报严重违纪违法", "evidence_ids": (domestic_red_basis or red_basis)[:2], "confidence": 0.72})

    clear_basis = [b["id"] for b in basis if b["type"] in {"official_clear", "judgment", "official_statement"} and _has_any(clean_text(b["title"]), ["澄清", "辟谣", "胜诉", "不予立案", "撤回指控", "撤销处罚"])]
    for b in basis:
        title = clean_text(b["title"])
        if any(k in title for k in ["胜诉", "不予立案", "撤回指控", "撤销处罚"]):
            b["type"] = "court_win" if "胜诉" in title else ("official_clear" if "不予立案" in title else "penalty_revoked")
            if b["id"] not in clear_basis:
                clear_basis.append(b["id"])

    tainted_candidate = bool(
        (domestic_judgments and _has_conviction(strong_text))
        or (domestic_penalties and _has_any(strong_text, [
            "税务", "公安", "文旅", "广电", "行政处罚", "行政拘留",
            "偷税", "逃税", "偷逃税", "追缴", "罚款",
        ]))
        or (official_media and boycott and works_removed)
    ) and not third_party_only and not related_only
    tainted_ids = [
        b["id"] for b in basis
        if b.get("domestic") and b["type"] in {"judgment", "penalty", "industry_action", "central_media"}
    ] or (domestic_red_basis or red_basis)[:1]

    flags = {
        "hasDomesticCriminalJudgment": bool(
            domestic_judgments and _has_conviction(strong_text)
        ) and not third_party_only and not related_only,
        "hasDomesticAdministrativePenalty": bool(
            domestic_penalties and _has_any(strong_text, [
                "税务", "公安", "文旅", "广电", "行政处罚", "行政拘留",
                "偷税", "逃税", "偷逃税", "追缴", "罚款",
            ])
        ) and not third_party_only and not related_only,
        "hasOfficialMediaNaming": bool(official_media),
        "hasIndustryBoycott": bool(boycott),
        "hasWorksRemoved": bool(works_removed),
        "hasPoliticalSensitivity": bool(political),
        "nationalHeat": bool(hot),
        "seriousAllegation": bool(serious) and not third_party_only and not related_only,
        "officialAcademic": bool(academic and _has_any(strong_text, ["官方", "撤销", "处罚", "通报"])) and not related_only,
        "unclarifiedRumor": bool(rumor and not cleared) and not third_party_only and not related_only,
        "officialAction": bool(
            (not third_party_only and not related_only)
            and (
                discipline or penalty or platform_action or works_removed
                or _has_conviction(strong_text)
            )
        ),
    }

    return {
        "A": a_facts,
        "B": b_facts,
        "C": c_facts,
        "D": d_facts,
        "modifiers": [],
        "red_flags": red_flags,
        "level_basis": basis,
        "cleared": bool(cleared),
        "cleared_basis": [b for b in basis if b["id"] in clear_basis],
        "tainted_candidate": tainted_candidate,
        "tainted_basis_ids": tainted_ids if tainted_candidate else [],
        "flags": flags,
        "risk_signals": detect_risk_signals(combined),
        "evidence_at": max([b["date"] for b in basis], default=None),
        "market_scope": market_scope,
        "subject_role": subject_role,
        "subject_note": subject_note,
        "ai_status": "rule_fallback",
    }
