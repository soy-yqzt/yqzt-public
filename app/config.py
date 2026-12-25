"""舆情侦探 - 全局配置。

所有密钥均通过环境变量注入，代码中不保存真实凭证。
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = Path(os.getenv("DATA_DIR", "").strip() or str(BASE_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.getenv("DB_PATH", "").strip() or str(DATA_DIR / "yqzt.db"))
# 外部 PostgreSQL（Render/Neon/Supabase 等）。设置后优先使用，DB_PATH 仅作为首次导入的快照来源。
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
# PostgreSQL 首次启动且库为空时，自动从本地 SQLite 快照导入数据。
AUTO_SEED_FROM_SQLITE = os.getenv("AUTO_SEED_FROM_SQLITE", "1").strip().lower() not in {"0", "false", "off"}
STATIC_DIR = BASE_DIR / "static"

# ---------------------------------------------------------------------------
# AI（OpenAI 兼容接口）
# ---------------------------------------------------------------------------
AI_API_KEY = os.getenv("AI_API_KEY", "").strip()
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
AI_MODEL = os.getenv("AI_MODEL", "gpt-4o-mini")
AI_PROVIDER_NAME = os.getenv("AI_PROVIDER_NAME", "OpenAI-compatible").strip()
AI_TIMEOUT = float(os.getenv("AI_TIMEOUT", "45"))
AI_MAX_EVENTS = int(os.getenv("AI_MAX_EVENTS", "8"))
# api=后端直连 OpenAI 兼容接口；trae_agent=进入队列，由 TRAE 客户端处理；rule=纯规则
AI_MODE = os.getenv("AI_MODE", "").strip().lower()
if AI_MODE not in {"api", "trae_agent", "rule"}:
    AI_MODE = "api" if AI_API_KEY else "rule"
AI_AGENT_MODEL = os.getenv("AI_AGENT_MODEL", "trae-client").strip()
AI_ENABLED = AI_MODE in {"api", "trae_agent"}
# TRAE 单任务提示词字符预算：TRAE 客户端对超长输入会拒绝处理，
# 超出时自动减少本批事件数（至少保留 1 个事件）。
AI_AGENT_PROMPT_BUDGET = int(os.getenv("AI_AGENT_PROMPT_BUDGET", "16000"))
# 处理全部任务：一次合并回填的事件/任务上限（过多会导致 AI 输出被截断、事件遗漏）。
AI_ALL_TASKS_MAX_EVENTS = int(os.getenv("AI_ALL_TASKS_MAX_EVENTS", "24"))
AI_ALL_TASKS_MAX_TASKS = int(os.getenv("AI_ALL_TASKS_MAX_TASKS", "8"))

# 可选：管理端令牌。为空时开发模式不校验。
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "").strip()

# 市场范围：domestic=仅境内，global=境内外（含境外主体与境外市场）
MARKET_SCOPES = {
    "domestic": "境内",
    "global": "境内外",
}
DEFAULT_MARKET_SCOPE = "domestic"

# 抓取参数
SCRAPE_TIMEOUT = float(os.getenv("SCRAPE_TIMEOUT", "15"))
SCRAPE_CONCURRENCY = int(os.getenv("SCRAPE_CONCURRENCY", "4"))
HISTORY_MAX_RESULTS = int(os.getenv("HISTORY_MAX_RESULTS", "40"))
# 百度网页搜索对数据中心出口风控较严，命中安全验证时自动降级到其他引擎；
# 如线上长期不可用，可设置 BAIDU_SEARCH_ENABLED=0 关闭该补充检索。
BAIDU_SEARCH_ENABLED = os.getenv("BAIDU_SEARCH_ENABLED", "1").strip().lower() not in {"0", "false", "off"}

# ---------------------------------------------------------------------------
# 热搜抓取调度
# ---------------------------------------------------------------------------
HOT_SCHEDULER_ENABLED = os.getenv("HOT_SCHEDULER_ENABLED", "1").strip().lower() not in {"0", "false", "off"}
HOT_SCHEDULER_TICK = max(30, int(os.getenv("HOT_SCHEDULER_TICK", "60") or 60))
HOT_DEFAULT_INTERVAL = 60
HOT_MIN_INTERVAL = 5
HOT_MAX_INTERVAL = 1440
# 热搜负面舆情：识别后是否自动建档并收录历史舆情
HOT_ALERT_AUTO_COLLECT = os.getenv("HOT_ALERT_AUTO_COLLECT", "1").strip().lower() not in {"0", "false", "off"}
# 单次抓取最多自动收录几条，避免一次性触发过多检索
HOT_ALERT_MAX_ARCHIVES = max(1, int(os.getenv("HOT_ALERT_MAX_ARCHIVES", "6") or 6))
# 同一实体 + 标题在该时间窗口内不重复生成提示
HOT_ALERT_DEDUPE_HOURS = max(1, int(os.getenv("HOT_ALERT_DEDUPE_HOURS", "6") or 6))
# 批量收录：默认串行并留出间隔，避免多路并发同时请求搜索引擎触发限流。
BATCH_COLLECT_CONCURRENCY = max(1, min(3, int(os.getenv("BATCH_COLLECT_CONCURRENCY", "1") or 1)))
BATCH_COLLECT_DELAY = max(0.0, float(os.getenv("BATCH_COLLECT_DELAY", "2") or 2))
# 小红书免费镜像不稳定，可通过环境变量覆盖为自建/可用接口。
XHS_HOT_API = os.getenv("XHS_HOT_API", "").strip()
# 部分免费额度接口需要令牌；URL 中可用 {token} 占位，也可在请求头中引用 {token}。
XHS_HOT_API_TOKEN = os.getenv("XHS_HOT_API_TOKEN", "").strip()
# 可选：JSON 格式请求头，例如 {"Authorization": "Bearer {token}"}
XHS_HOT_API_HEADERS = os.getenv("XHS_HOT_API_HEADERS", "").strip()

# ---------------------------------------------------------------------------
# 平台在线情况
# ---------------------------------------------------------------------------
# 统一原则：没有经过人工/授权接口核验时，一律显示“未核验”，
# 只提供平台站内搜索入口，不得声称“在架”。
PLATFORMS = [
    {
        "key": "cctv",
        "name": "央视网",
        "kind": "news",
        "url": "https://search.cctv.com/search.php?qtext={kw}",
    },
    {
        "key": "tencent",
        "name": "腾讯视频",
        "kind": "video",
        "url": "https://v.qq.com/x/search/?q={kw}",
    },
    {
        "key": "iqiyi",
        "name": "爱奇艺",
        "kind": "video",
        "url": "https://so.iqiyi.com/so/q_{kw}",
    },
    {
        "key": "youku",
        "name": "优酷",
        "kind": "video",
        "url": "https://so.youku.com/search/q_{kw}",
    },
    {
        "key": "mgtv",
        "name": "芒果TV",
        "kind": "video",
        "url": "https://so.mgtv.com/so?k={kw}",
    },
    {
        "key": "bilibili",
        "name": "B站",
        "kind": "video",
        "url": "https://search.bilibili.com/all?keyword={kw}",
    },
]

PLATFORM_STATUS_LABELS = {
    "VERIFIED_AVAILABLE": "可检索到在线内容",
    "RELATED_ONLY": "仅检索到相关内容",
    "VERIFIED_NONE": "未检索到相关内容",
    "VERIFIED_REMOVED": "已核验：已下架",
    "UNVERIFIED": "查询失败 / 未核验",
    "PENDING": "待平台核验",
}

# ---------------------------------------------------------------------------
# 抓取源
# ---------------------------------------------------------------------------
SOURCES = {
    "baidu_hot": {
        "name": "百度热搜",
        "tier": "hot",
        "url": "https://top.baidu.com/board?tab=realtime",
        "available": True,
        "default_interval": 10,
        "note": "公开页面，解析内嵌 JSON",
    },
    "toutiao_hot": {
        "name": "今日头条热榜",
        "tier": "hot",
        "url": "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc",
        "available": True,
        "default_interval": 10,
        "note": "公开 JSON 接口",
    },
    "bilibili_hot": {
        "name": "B站热门",
        "tier": "hot",
        "url": "https://api.bilibili.com/x/web-interface/popular?ps=30&pn=1",
        "available": True,
        "default_interval": 15,
        "note": "公开 JSON 接口",
    },
    "bilibili_search": {
        "name": "B站搜索",
        "tier": "history",
        "url": "https://api.bilibili.com/x/web-interface/search/type",
        "available": True,
        "note": "公开 JSON 接口，用于历史检索",
    },
    "sogou": {
        "name": "搜狗搜索",
        "tier": "history",
        "url": "https://www.sogou.com/web",
        "available": True,
        "note": "网页搜索结果页；高频访问可能触发验证码",
    },
    "so": {
        "name": "360搜索",
        "tier": "history",
        "url": "https://www.so.com/s",
        "available": True,
        "note": "网页搜索结果页，当前环境召回效果最好",
    },
    "bing": {
        "name": "必应搜索",
        "tier": "history",
        "url": "https://www.bing.com/search",
        "available": True,
        "note": "网页搜索结果页；中文短名召回不稳定",
    },
    "baidu": {
        "name": "百度搜索",
        "tier": "history",
        "url": "https://www.baidu.com/s",
        "available": True,
        "note": "网页搜索结果页，优先移动端；数据中心出口可能触发安全验证",
    },
    "weibo": {
        "name": "微博热搜",
        "tier": "hot",
        "url": "https://api.codelife.cc/api/top/list?lang=cn&id=KqndgxeLl9",
        "available": True,
        "default_interval": 5,
        "note": "免费公开镜像（codelife），无需登录",
    },
    "weibo_ent": {
        "name": "微博文娱榜",
        "tier": "hot",
        "url": "https://tophub.app/n/3QeLwJEd7k",
        "available": True,
        "default_interval": 5,
        "note": "公开镜像（今日热榜），无需登录，刷新频率与微博热搜一致",
        "fallback_urls": [
            "https://tophub.today/n/3QeLwJEd7k",
        ],
    },
    "zhihu": {
        "name": "知乎热榜",
        "tier": "hot",
        "url": "https://api.zhihu.com/topstory/hot-list?limit=50",
        "available": True,
        "default_interval": 15,
        "note": "公开 JSON 接口，无需登录",
    },
    "douyin": {
        "name": "抖音热榜",
        "tier": "hot",
        "url": "https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/",
        "available": True,
        "default_interval": 10,
        "note": "公开 JSON 接口（网页版热榜）",
    },
    "xiaohongshu": {
        "name": "小红书热榜",
        "tier": "hot",
        "url": "https://www.xiaohongshu.com/explore",
        "available": False,
        "default_interval": 60,
        "note": "暂无可验证的免费匿名接口；配置 XHS_HOT_API 与令牌后可在后台启用",
        "fallback_urls": [
            "https://api.vvhan.com/api/hotlist/xhsHot",
            "https://api.pearktrue.cn/api/hotlist/xhs/",
        ],
    },
}

# ---------------------------------------------------------------------------
# 检索词矩阵（来源：PRD v1.0 5.4）
# ---------------------------------------------------------------------------
NEGATIVE_QUERY_GROUPS = [
    {
        "code": "Q1",
        "label": "官方定性",
        "terms": ["通报", "警方", "立案", "判决", "处罚", "封禁", "下架", "解约", "道歉", "声明"],
        "query": "{name} 警方通报 行政拘留 处罚",
    },
    {
        "code": "Q2",
        "label": "违法犯罪",
        "terms": ["偷税", "漏税", "逃税", "吸毒", "嫖娼", "性侵", "猥亵", "家暴", "酒驾", "赌博", "诈骗", "非法集资", "行贿"],
        "query": "{name} 偷税 逃税 嫖娼 行政拘留",
    },
    {
        "code": "Q3",
        "label": "道德争议",
        "terms": ["出轨", "代孕", "弃养", "多人运动", "学术不端", "学历造假", "霸凌", "性骚扰", "耍大牌", "不当言论", "辱华"],
        "query": "{name} 私生活 出轨 争议",
    },
    {
        "code": "Q4",
        "label": "泛负面",
        "terms": ["塌房", "翻车", "劣迹", "失德", "违法", "犯罪", "黑料", "爆料", "争议"],
        "query": "{name} 塌房 旧闻 黑料",
    },
    {
        "code": "Q5",
        "label": "税务处罚",
        "terms": ["偷税", "逃税", "偷逃税", "追缴", "罚款", "税务"],
        "query": "{name} 偷逃税 追缴 罚款",
    },
    {
        "code": "Q6",
        "label": "澄清反证",
        "terms": ["澄清", "辟谣", "胜诉", "不实", "造谣", "不予立案"],
        "query": "{name} 澄清 胜诉",
    },
]

# 境内外实体补充检索式：只走必应，避免多引擎成倍放大请求。
OVERSEAS_QUERY_GROUPS = [
    {
        "code": "O1",
        "label": "境外司法",
        "terms": ["境外", "海外", "起诉", "判决", "指控", "逮捕"],
        "query": "{name} 境外 起诉 判决 指控",
        "engine": "bing",
    },
    {
        "code": "O2",
        "label": "境外市场",
        "terms": ["海外", "抵制", "解约", "道歉", "封杀"],
        "query": "{name} 海外 抵制 解约 道歉",
        "engine": "bing",
    },
    {
        "code": "O3",
        "label": "中国影响",
        "terms": ["中国", "封杀", "下架", "争议", "代言"],
        "query": "{name} 中国 封杀 下架 争议",
        "engine": "bing",
    },
]

# 负面词 -> 事件性质（A）
NEGATIVE_TERMS = {
    "A0": ["辱华", "种族歧视", "精日", "台独", "港独", "参拜靖国神社", "政治立场", "民族感情"],
    "A0p": ["争议言论", "立场争议", "出席争议", "疑似"],
    "A1": ["性侵", "强奸", "猥亵", "吸毒", "贩毒", "刑事", "逮捕", "起诉", "指控", "立案侦查"],
    "A2": ["偷税", "漏税", "逃税", "税务", "罚款", "补缴", "追缴", "行政拘留", "嫖娼", "收容教育", "处罚决定", "行政处罚", "判处", "获刑"],
    "A3": ["出轨", "劈腿", "小三", "插足", "代孕", "弃养", "多人运动", "私德", "虐童", "虐待", "家暴"],
    "A4": ["论文抄袭", "学术不端", "学历造假", "学位撤销", "虚假代言", "数据造假", "抄袭", "侵权"],
    "A5": ["不当言论", "炫富", "哭穷", "低俗", "调侃", "辱骂", "骂人", "价值观"],
    "A6": ["争议", "旧闻", "塌房", "翻车", "爆料", "黑料", "审美"],
    "A7": ["造谣", "不实", "辟谣", "澄清", "胜诉", "不予立案", "诬告"],
}

# 处置后果（B）
ACTION_TERMS = {
    "B0": ["全网封杀", "全网下架", "作品下架", "行业抵制"],
    "B1": ["官媒", "人民日报", "央视", "新华社", "广电总局", "网信办", "行业协会", "通报批评", "点名"],
    "B2": ["判决", "判处", "法院", "有期徒刑", "缓刑", "罚金", "终审"],
    "B3": ["禁言", "禁止关注", "限流", "封禁", "封号", "行业抵制", "抵制"],
    "B4": ["解约", "品牌切割", "除名", "换角", "代言取消", "索赔"],
    "B5": ["批评", "舆论", "网友", "热议"],
    "B6": ["胜诉", "澄清", "撤销处罚", "撤回指控", "不予立案", "辟谣"],
}

# 传播影响（C）
SPREAD_TERMS = {
    "C1": ["人民日报", "央视", "新华社", "侠客岛", "钧正平", "央媒", "官媒"],
    "C2": ["热搜", "热榜", "霸榜", "全网热议", "爆"],
    "C3": ["KOL", "大V", "垂类", "媒体", "博主"],
    "C4": ["讨论", "关注"],
}

OFFICIAL_MEDIA = ["人民日报", "央视", "新华社", "侠客岛", "钧正平", "中国新闻网", "中新网", "人民网", "新华网", "广电总局", "网信办"]
AUTHORITY_SOURCES = {
    "cctv": 100,
    "央视网": 100,
    "人民网": 98,
    "新华网": 98,
    "中国新闻网": 92,
    "中新网": 92,
    "澎湃新闻": 88,
    "新京报": 84,
    "南方都市报": 82,
    "封面新闻": 80,
    "财新": 88,
    "第一财经": 82,
    "bilibili": 50,
    "B站": 50,
    "搜狗": 40,
    "必应": 40,
}

# 证据地域：用于区分“境内司法/行政处罚”与“境外司法/处罚”。
DOMESTIC_URL_HINTS = (
    "gov.cn", "court.gov.cn", "spp.gov.cn", "chinatax.gov.cn",
    # 境内主流内容平台：其内容与运营主体均在境内，可作为境内来源
    "bilibili.com", "qq.com", "163.com", "baidu.com", "sogou.com",
    "sohu.com", "sina.com.cn", "weibo.com", "zhihu.com", "douyin.com",
    "toutiao.com", "thepaper.cn", "jiemian.com", "chinanews.com",
    "people.com.cn", "xinhuanet.com", "cctv.com", "ifeng.com", "caixin.com",
)
FOREIGN_URL_HINTS = (
    "bbc.com", "bbc.co.uk", "cnn.com", "nytimes.com", "reuters.com", "apnews.com",
    "theguardian.com", "bloomberg.com", "wsj.com", "forbes.com", "espn.com",
    "skysports.com", "marca.com", "as.com", "globo.com", "uol.com.br",
    "straitstimes.com", "scmp.com", "cna.com.tw", "nikkei.com", "asahi.com",
    "yomiuri.co.jp", "lemonde.fr", "spiegel.de", "elpais.com", "washingtonpost.com",
    "latimes.com", "usatoday.com", "nbcnews.com", "cbsnews.com", "abcnews.go.com",
    "foxnews.com", "tmz.com", "people.com", "variety.com", "hollywoodreporter.com",
    "billboard.com",
)
DOMESTIC_SOURCE_HINTS = tuple(OFFICIAL_MEDIA) + (
    "中国", "国家", "政府", "税务", "公安", "法院", "检察", "纪委", "监委",
    "文旅", "广电", "网信", "市场监管", "澎湃", "新京报", "南方都市报",
    "财新", "第一财经", "封面新闻", "红星新闻", "上游新闻", "极目新闻", "九派新闻",
    "腾讯", "网易", "百度", "搜狐", "新浪", "微博", "B站", "哔哩哔哩",
    "抖音", "今日头条", "搜狗", "知乎",
)
FOREIGN_SOURCE_HINTS = (
    "BBC", "CNN", "纽约时报", "路透", "美联社", "卫报", "彭博", "华尔街日报",
    "福布斯", "ESPN", "天空体育", "马卡报", "阿斯报", "环球报", "联合早报",
    "南华早报", "日经", "朝日", "读卖", "费加罗", "明镜", "世界报",
    "华盛顿邮报", "洛杉矶时报", "今日美国", "NBC", "CBS", "ABC", "福克斯",
    "TMZ", "好莱坞报道", "公告牌",
)
DOMESTIC_CONTEXT_HINTS = (
    "中国警方", "中国法院", "中国税务", "国家税务总局", "公安部", "最高法",
    "最高检", "文旅部", "广电总局", "网信办", "市场监管总局", "境内", "国内",
    "北京警方", "上海警方", "广州警方", "深圳警方", "杭州警方",
    "中国演出行业协会", "中国互联网协会",
)
FOREIGN_CONTEXT_HINTS = (
    "境外", "海外", "美国", "英国", "法国", "德国", "日本", "韩国", "印度",
    "巴西", "西班牙", "意大利", "加拿大", "澳大利亚", "俄罗斯", "新加坡",
    "马来西亚", "泰国", "越南", "墨西哥", "阿根廷", "葡萄牙", "荷兰", "瑞士",
    "瑞典", "挪威", "丹麦", "比利时", "奥地利", "波兰", "土耳其", "以色列",
    "阿联酋", "沙特", "香港", "澳门", "台湾", "联邦法院", "地区法院", "州法院",
    "好莱坞", "英超", "西甲", "NBA", "FIFA", "UEFA", "欧足联", "国际足联",
)

# 标签词库
TAG_KEYWORDS = {
    "税务": ["偷税", "漏税", "逃税", "税务", "补缴", "罚款"],
    "司法": ["判决", "法院", "立案", "逮捕", "起诉", "刑事", "有期徒刑", "胜诉", "不予立案"],
    "私德": ["出轨", "代孕", "弃养", "插足", "家暴", "私德", "嫖娼"],
    "政治敏感": ["辱华", "台独", "港独", "靖国神社", "种族歧视", "政治立场", "精日"],
    "封禁下架": ["封杀", "下架", "封禁", "禁言", "停播", "抵制"],
    "品牌解约": ["解约", "品牌切割", "代言取消", "除名", "换角"],
    "学术不端": ["论文抄袭", "学术不端", "学历造假", "学位撤销"],
    "不当言论": ["不当言论", "炫富", "低俗", "调侃", "辱骂"],
    "澄清反证": ["澄清", "辟谣", "胜诉", "不实", "造谣", "诬告"],
    "体育": ["兴奋剂", "禁赛", "赌球", "假球", "赛场", "退赛"],
    "节目/IP": ["综艺", "节目", "剧集", "电影", "版权", "抄袭"],
    "官方通报": ["通报", "行政处罚", "警方", "公安", "纪检", "监察"],
}

KEYWORD_VERSION = "2026.12.07"

LEVEL_LABELS = {
    "red": "红·重大",
    "orange": "橙·较大",
    "yellow": "黄·关注",
    "blue": "蓝·常规",
}
LEVEL_ORDER = ["blue", "yellow", "orange", "red"]
