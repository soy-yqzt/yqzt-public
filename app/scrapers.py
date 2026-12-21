"""真实抓取源：百度热搜、今日头条热榜、B站热门/搜索、微博/知乎/抖音/小红书热榜、网页搜索。

说明：
- 只访问公开页面/公开接口，不绕过登录、验证码或付费墙；
- 所有结果保留原始 URL 与抓取时间；
- 微博使用免费公开镜像，知乎/抖音使用公开 JSON 接口，小红书使用可配置的免费镜像；
  任一渠道失效时记录真实错误，不伪造数据。
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urljoin

import httpx
from bs4 import BeautifulSoup

from . import config
from .textutil import clean_text, parse_date, source_from_url

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BASE_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
    "Cache-Control": "no-cache",
}


class SourceError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _client() -> httpx.AsyncClient:
    # trust_env=True 会读取 HTTP_PROXY / HTTPS_PROXY，适配远程沙箱出口。
    return httpx.AsyncClient(
        headers=BASE_HEADERS,
        timeout=config.SCRAPE_TIMEOUT,
        follow_redirects=True,
        trust_env=True,
    )


async def _get(client: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
    response = await client.get(url, **kwargs)
    if response.status_code >= 400:
        raise SourceError(f"HTTP {response.status_code}: {url}")
    return response


def _doc(
    *,
    title: str,
    url: str,
    source: str,
    snippet: str = "",
    published_at: str | None = None,
    source_type: str = "web",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    item = {
        "title": clean_text(title),
        "url": url,
        "source": source,
        "snippet": clean_text(snippet)[:600],
        "published_at": published_at,
        "source_type": source_type,
        "fetched_at": now_iso(),
    }
    if extra:
        item.update(extra)
    return item


# ---------------------------------------------------------------------------
# 热搜榜
# ---------------------------------------------------------------------------
async def baidu_hot(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await _get(client, config.SOURCES["baidu_hot"]["url"])
    html = response.text
    match = re.search(r"<!--s-data:(.*?)-->", html, re.S)
    if not match:
        raise SourceError("百度热搜未找到内嵌数据")
    data = json.loads(match.group(1))
    cards = (data.get("data") or {}).get("cards") or []
    results: list[dict[str, Any]] = []
    rank = 0
    for card in cards:
        for item in card.get("content") or []:
            word = clean_text(item.get("word") or item.get("query") or "")
            if not word:
                continue
            rank += 1
            query = item.get("query") or word
            results.append(_doc(
                title=word,
                url=f"https://www.baidu.com/s?wd={quote(query)}",
                source="百度热搜",
                snippet=clean_text(item.get("desc") or ""),
                published_at=None,
                source_type="hot",
                extra={"rank": rank, "hot_score": str(item.get("hotScore") or ""), "board": card.get("title") or "实时热搜"},
            ))
    if not results:
        raise SourceError("百度热搜数据为空")
    return results


async def toutiao_hot(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await _get(
        client,
        config.SOURCES["toutiao_hot"]["url"],
        headers={"Referer": "https://www.toutiao.com/"},
    )
    data = response.json()
    items = data.get("data") or []
    results = []
    for index, item in enumerate(items, start=1):
        title = clean_text(item.get("Title") or item.get("title") or "")
        if not title:
            continue
        cluster_id = item.get("ClusterId") or item.get("cluster_id")
        url = item.get("Url") or item.get("url") or (
            f"https://www.toutiao.com/trending/{cluster_id}/" if cluster_id else "https://www.toutiao.com/"
        )
        results.append(_doc(
            title=title,
            url=url,
            source="今日头条热榜",
            snippet=clean_text(item.get("LabelDesc") or item.get("label_desc") or ""),
            source_type="hot",
            extra={"rank": index, "hot_score": str(item.get("HotValue") or item.get("hot_value") or ""), "board": "头条热榜"},
        ))
    if not results:
        raise SourceError("头条热榜数据为空")
    return results


async def bilibili_hot(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await _get(
        client,
        config.SOURCES["bilibili_hot"]["url"],
        headers={"Referer": "https://www.bilibili.com/v/popular/rank/all"},
    )
    data = response.json()
    items = ((data.get("data") or {}).get("list")) or []
    results = []
    for index, item in enumerate(items, start=1):
        title = clean_text(item.get("title") or "")
        if not title:
            continue
        url = item.get("short_link_v2") or (
            f"https://www.bilibili.com/video/{item.get('bvid')}" if item.get("bvid") else "https://www.bilibili.com/v/popular/rank/all"
        )
        results.append(_doc(
            title=title,
            url=url,
            source="B站热门",
            snippet=clean_text(item.get("desc") or ""),
            published_at=parse_date(item.get("pubdate")),
            source_type="hot",
            extra={"rank": index, "hot_score": str(((item.get("stat") or {}).get("view")) or ""), "board": "B站热门"},
        ))
    if not results:
        raise SourceError("B站热门数据为空")
    return results


_TITLE_KEYS = ("title", "word", "name", "hot_word", "hotWord", "keyword", "query")
_URL_KEYS = ("url", "link", "href", "mobileUrl", "mobile_url")
_HOT_KEYS = ("hot", "hotValue", "hot_value", "heat", "score", "num", "hotNum")
_RANK_KEYS = ("rank", "index", "position", "order")
_DESC_KEYS = ("desc", "description", "summary", "excerpt", "snippet")


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def _pick(entry: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = entry.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _as_rank(value: Any, index: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return index


def _generic_hot_lists(payload: Any) -> list[list[Any]]:
    """在常见热榜 JSON 结构中收集候选条目列表。"""
    candidates: list[list[Any]] = []

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 5 or len(candidates) >= 8:
            return
        if isinstance(node, list):
            candidates.append(node)
            return
        if isinstance(node, dict):
            for key in ("data", "items", "list", "result", "word_list", "hot_list", "hotList", "content", "records"):
                if key in node:
                    walk(node[key], depth + 1)

    walk(payload)
    for candidate in candidates:
        dicts = [entry for entry in candidate if isinstance(entry, dict)]
        if dicts and any(any(key in entry for key in _TITLE_KEYS) for entry in dicts):
            return dicts
        if len(candidate) >= 3 and all(isinstance(entry, str) for entry in candidate):
            return candidate
    return []


def _parse_generic_hot(
    payload: Any,
    *,
    source: str,
    board: str,
    default_url: str = "",
) -> list[dict[str, Any]]:
    entries = _generic_hot_lists(payload)
    results: list[dict[str, Any]] = []
    for index, entry in enumerate(entries[:100], start=1):
        if isinstance(entry, str):
            title = clean_text(entry)
            url = default_url.replace("{kw}", quote(title)) if "{kw}" in default_url else default_url
            hot_score = ""
            snippet = ""
            rank = index
        else:
            title = clean_text(_as_text(_pick(entry, _TITLE_KEYS)))
            if not title:
                continue
            url = _as_text(_pick(entry, _URL_KEYS))
            if not url:
                url = default_url.replace("{kw}", quote(title)) if "{kw}" in default_url else default_url
            hot_score = _as_text(_pick(entry, _HOT_KEYS))
            snippet = clean_text(_as_text(_pick(entry, _DESC_KEYS)))
            rank = _as_rank(_pick(entry, _RANK_KEYS), index)
        if not title:
            continue
        results.append(_doc(
            title=title,
            url=url,
            source=source,
            snippet=snippet,
            source_type="hot",
            extra={"rank": rank, "hot_score": hot_score, "board": board},
        ))
    return results


async def weibo_hot(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await _get(
        client,
        config.SOURCES["weibo"]["url"],
        headers={"Referer": "https://weibo.com/"},
    )
    payload = response.json()
    raw = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(raw, list):
        raw = _generic_hot_lists(payload)
    results = []
    for index, item in enumerate(raw or [], start=1):
        if not isinstance(item, dict):
            continue
        title = clean_text(_as_text(_pick(item, _TITLE_KEYS)))
        if not title:
            continue
        url = _as_text(_pick(item, _URL_KEYS)) or f"https://s.weibo.com/weibo?q={quote(title)}"
        results.append(_doc(
            title=title,
            url=url,
            source="微博热搜",
            snippet=clean_text(_as_text(_pick(item, _DESC_KEYS))),
            source_type="hot",
            extra={
                "rank": _as_rank(_pick(item, _RANK_KEYS), index),
                "hot_score": _as_text(_pick(item, _HOT_KEYS)),
                "board": "微博热搜",
            },
        ))
    if not results:
        raise SourceError("微博热搜数据为空")
    return results


async def weibo_ent_hot(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    meta = config.SOURCES["weibo_ent"]
    errors: list[str] = []
    for url in [meta["url"], *(meta.get("fallback_urls") or [])]:
        try:
            response = await _get(
                client, url, headers={"Referer": "https://tophub.app/"}
            )
        except SourceError as exc:
            errors.append(f"{url}: {exc}")
            continue
        soup = BeautifulSoup(response.text, "html.parser")
        table = None
        for block in soup.select("div.jc.rank-all-item"):
            classes = block.get("class") or []
            if "history-content" in classes or "snapshot-content" in classes:
                continue
            table = block.select_one("table.table")
            if table:
                break
        results = []
        for index, row in enumerate(table.select("tr") if table else [], start=1):
            cells = row.find_all("td")
            if len(cells) < 3:
                continue
            link = cells[1].find("a")
            if not link:
                continue
            title = clean_text(link.get_text(" ", strip=True))
            if not title:
                continue
            rank_text = re.sub(r"[^\d]", "", cells[0].get_text(strip=True))
            results.append(_doc(
                title=title,
                url=link.get("href") or f"https://s.weibo.com/weibo?q={quote(title)}",
                source="微博文娱榜",
                snippet="",
                source_type="hot",
                extra={
                    "rank": int(rank_text) if rank_text else index,
                    "hot_score": clean_text(cells[2].get_text(strip=True)),
                    "board": "微博文娱榜",
                },
            ))
        if results:
            return results
        errors.append(f"{url}: 未解析到微博文娱榜数据")
    raise SourceError("微博文娱榜数据为空；" + " | ".join(errors))


async def zhihu_hot(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await _get(
        client,
        config.SOURCES["zhihu"]["url"],
        headers={"Referer": "https://www.zhihu.com/hot"},
    )
    payload = response.json()
    items = payload.get("data") if isinstance(payload, dict) else payload
    results = []
    for index, item in enumerate(items or [], start=1):
        if not isinstance(item, dict):
            continue
        target = item.get("target") if isinstance(item.get("target"), dict) else {}
        title = clean_text(_as_text(target.get("title") or item.get("title")))
        if not title:
            continue
        target_id = target.get("id") or item.get("id")
        target_type = target.get("type") or "question"
        url = (
            f"https://www.zhihu.com/{target_type}/{target_id}"
            if target_id else "https://www.zhihu.com/hot"
        )
        results.append(_doc(
            title=title,
            url=url,
            source="知乎热榜",
            snippet=clean_text(_as_text(target.get("excerpt") or item.get("excerpt"))),
            source_type="hot",
            extra={
                "rank": index,
                "hot_score": _as_text(item.get("detail_text") or item.get("hot")),
                "board": "知乎热榜",
            },
        ))
    if not results:
        raise SourceError("知乎热榜数据为空")
    return results


async def douyin_hot(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await _get(
        client,
        config.SOURCES["douyin"]["url"],
        headers={"Referer": "https://www.douyin.com/"},
    )
    payload = response.json()
    items: list[Any] = []
    if isinstance(payload, dict):
        data = payload.get("data")
        items = payload.get("word_list") or (
            data.get("word_list") if isinstance(data, dict) else None
        ) or []
    results = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        title = clean_text(_as_text(item.get("word") or item.get("title")))
        if not title:
            continue
        results.append(_doc(
            title=title,
            url=f"https://www.douyin.com/search/{quote(title)}",
            source="抖音热榜",
            source_type="hot",
            extra={
                "rank": index,
                "hot_score": _as_text(item.get("hot_value") or item.get("hotValue")),
                "board": "抖音热榜",
            },
        ))
    if not results:
        raise SourceError("抖音热榜数据为空")
    return results


def _xhs_headers() -> dict[str, str]:
    headers = {"Referer": "https://www.xiaohongshu.com/"}
    raw = config.XHS_HOT_API_HEADERS
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {}
        if isinstance(parsed, dict):
            for key, value in parsed.items():
                headers[str(key)] = str(value).replace("{token}", config.XHS_HOT_API_TOKEN)
    if config.XHS_HOT_API_TOKEN and "Authorization" not in headers:
        headers["Authorization"] = f"Bearer {config.XHS_HOT_API_TOKEN}"
    return headers


async def xiaohongshu_hot(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    candidates: list[str] = []
    if config.XHS_HOT_API:
        candidates.append(config.XHS_HOT_API)
    candidates.extend(config.SOURCES["xiaohongshu"].get("fallback_urls") or [])
    errors: list[str] = []
    for candidate in candidates:
        if "{token}" in candidate and not config.XHS_HOT_API_TOKEN:
            errors.append(f"{candidate}: 未配置 XHS_HOT_API_TOKEN")
            continue
        url = candidate.replace("{token}", quote(config.XHS_HOT_API_TOKEN))
        try:
            response = await _get(
                client,
                url,
                headers=_xhs_headers(),
            )
            payload = response.json()
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            errors.append(f"{url}: {detail}")
            continue
        results = _parse_generic_hot(
            payload,
            source="小红书热榜",
            board="小红书热榜",
            default_url="https://www.xiaohongshu.com/search_result?keyword={kw}",
        )
        if results:
            return results
        errors.append(f"{url}: 未解析到热榜数据")
    raise SourceError(
        "小红书免费渠道不可用，可设置 XHS_HOT_API 覆盖；" + " | ".join(errors)
    )


async def scan_hot_boards(enabled_keys: list[str] | None = None) -> dict[str, Any]:
    """并行抓取可用的热搜源，单源失败不影响整体。"""
    available = {
        "baidu_hot": baidu_hot,
        "toutiao_hot": toutiao_hot,
        "bilibili_hot": bilibili_hot,
        "weibo": weibo_hot,
        "weibo_ent": weibo_ent_hot,
        "zhihu": zhihu_hot,
        "douyin": douyin_hot,
        "xiaohongshu": xiaohongshu_hot,
    }
    if enabled_keys is None:
        sources = list(available.items())
    else:
        sources = [(key, available[key]) for key in enabled_keys if key in available]
    if not sources:
        raise SourceError("没有启用任何热搜抓取源")
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    async with _client() as client:
        tasks = [func(client) for _, func in sources]
        responses = await asyncio.gather(*tasks, return_exceptions=True)
    for (key, _), response in zip(sources, responses):
        if isinstance(response, Exception):
            errors.append({
                "source": config.SOURCES[key]["name"],
                "source_key": key,
                "error": str(response),
            })
        else:
            for item in response:
                item["source_key"] = key
                results.append(item)
    return {"items": results, "errors": errors, "fetched_at": now_iso()}


# ---------------------------------------------------------------------------
# 站内/网页搜索
# ---------------------------------------------------------------------------
async def bilibili_search(client: httpx.AsyncClient, keyword: str, limit: int = 10) -> list[dict[str, Any]]:
    last_error: Exception | None = None
    response = None
    for attempt in range(2):
        response = await _get(
            client,
            config.SOURCES["bilibili_search"]["url"],
            params={"search_type": "video", "keyword": keyword, "page": 1},
            headers={"Referer": "https://search.bilibili.com/", "Origin": "https://search.bilibili.com"},
        )
        if response.status_code != 412:
            break
        last_error = SourceError("B站搜索触发风控(412)")
        await asyncio.sleep(1.2 + attempt)
    if response is None or response.status_code == 412:
        raise last_error or SourceError("B站搜索失败")
    data = response.json()
    if data.get("code") != 0:
        raise SourceError(f"B站搜索失败: {data.get('message')}")
    items = ((data.get("data") or {}).get("result")) or []
    results = []
    for item in items[:limit]:
        title = clean_text(item.get("title") or "")
        if not title:
            continue
        url = item.get("arcurl") or ""
        if url.startswith("//"):
            url = "https:" + url
        results.append(_doc(
            title=title,
            url=url,
            source="B站",
            snippet=clean_text(item.get("description") or ""),
            published_at=parse_date(item.get("pubdate")),
            source_type="video",
            extra={"author": item.get("author") or "", "play": item.get("play") or 0},
        ))
    return results


def _unwrap_redirect(href: str) -> str:
    """解开 360 / 搜狗的跳转链接，尽量还原目标地址。"""
    if not href:
        return ""
    from urllib.parse import parse_qs, unquote, urlparse

    if "so.com/jump" in href or "/link?" in href:
        query = parse_qs(urlparse(href).query)
        for key in ("u", "url", "m"):
            values = query.get(key) or []
            if values and values[0].startswith("http"):
                return unquote(values[0])
    return href


def _h3_anchor(heading) -> str:
    """360 移动端把 h3 包在 a 里，桌面端 a 在 h3 内部；统一提取。"""
    link = heading.find("a")
    if link is not None and link.get("href"):
        return _unwrap_redirect(link.get("href"))
    parent = heading.find_parent("a")
    if parent is not None and parent.get("href"):
        return _unwrap_redirect(parent.get("href"))
    node = heading.parent
    while node is not None and getattr(node, "name", None) not in ("body", "html", None):
        for attr in ("data-mdurl", "data-url"):
            value = node.get(attr)
            if value and str(value).startswith("http"):
                return str(value)
        node = node.parent
    return ""


async def so_search(client: httpx.AsyncClient, keyword: str, limit: int = 10) -> list[dict[str, Any]]:
    """360 搜索。当前网络环境下中文召回最稳定，作为历史检索主引擎。

    桌面端对高频访问会限流（返回无结果页），因此优先走移动端，
    失败后再回退桌面端。
    """
    last_error: Exception | None = None
    for url, params, referer in (
        ("https://m.so.com/s", {"q": keyword}, "https://m.so.com/"),
        (config.SOURCES["so"]["url"], {"q": keyword}, "https://www.so.com/"),
    ):
        try:
            response = await _get(client, url, params=params, headers={"Referer": referer})
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            continue
        soup = BeautifulSoup(response.text, "lxml")
        results = []
        seen = set()
        for heading in soup.select("h3"):
            title = clean_text(heading.get_text("", strip=True))
            href = _h3_anchor(heading)
            if not title or not href or href.startswith("javascript"):
                continue
            if title in seen or href in seen:
                continue
            seen.add(title)
            seen.add(href)
            container = heading.find_parent(["div", "li"]) or heading.parent
            snippet = ""
            if container is not None:
                snippet = clean_text(container.get_text(" ", strip=True)).replace(title, "", 1)
            source = source_from_url(href, "360搜索")
            for media in ["央视网", "人民网", "新华网", "中国新闻网", "中新网", "澎湃新闻", "新京报", "腾讯新闻", "网易", "新浪", "搜狐", "微博", "海报新闻", "海峡网"]:
                if media in title:
                    source = media
                    break
            results.append(_doc(
                title=title,
                url=href,
                source=source,
                snippet=snippet[:600],
                published_at=parse_date(snippet),
                source_type="web",
            ))
            if len(results) >= limit:
                break
        if results:
            return results
        last_error = SourceError("360搜索未解析到结果")
    raise last_error or SourceError("360搜索失败")


async def sogou_search(client: httpx.AsyncClient, keyword: str, limit: int = 10) -> list[dict[str, Any]]:
    response = await _get(
        client,
        config.SOURCES["sogou"]["url"],
        params={"query": keyword},
        headers={"Referer": "https://www.sogou.com/"},
    )
    if "captcha" in str(response.url):
        raise SourceError("搜狗触发验证码")
    soup = BeautifulSoup(response.text, "lxml")
    results = []
    seen = set()
    for heading in soup.select("h3"):
        title = clean_text(heading.get_text("", strip=True))
        href = _h3_anchor(heading)
        if not title or not href or title in seen or href.startswith("javascript"):
            continue
        seen.add(title)
        seen.add(href)
        if href.startswith("/"):
            href = urljoin("https://www.sogou.com", href)
        container = heading.find_parent("div")
        snippet = ""
        if container is not None:
            snippet = clean_text(container.get_text(" ", strip=True)).replace(title, "", 1)
        source = source_from_url(href, "搜狗搜索")
        for media in ["央视网", "人民网", "新华网", "中国新闻网", "中新网", "澎湃新闻", "新京报", "新浪", "腾讯", "网易", "海报新闻", "海峡网"]:
            if media in title:
                source = media
                break
        results.append(_doc(
            title=title,
            url=href,
            source=source,
            snippet=snippet[:500],
            published_at=parse_date(snippet),
            source_type="web",
        ))
        if len(results) >= limit:
            break
    if not results:
        raise SourceError("搜狗搜索未解析到结果")
    return results


async def bing_search(client: httpx.AsyncClient, keyword: str, limit: int = 10) -> list[dict[str, Any]]:
    response = await _get(
        client,
        config.SOURCES["bing"]["url"],
        params={"q": keyword, "setlang": "zh-CN", "cc": "CN"},
        headers={"Referer": "https://www.bing.com/"},
    )
    soup = BeautifulSoup(response.text, "lxml")
    results = []
    seen = set()
    for block in soup.select("li.b_algo"):
        link = block.select_one("h2 a")
        if not link:
            continue
        title = clean_text(link.get_text(" ", strip=True))
        href = link.get("href") or ""
        if not title or not href or href in seen:
            continue
        seen.add(href)
        snippet_node = block.select_one(".b_caption p") or block.select_one(".b_snippet")
        snippet = clean_text(snippet_node.get_text(" ", strip=True)) if snippet_node else ""
        cite = block.select_one("cite")
        source = source_from_url(href, clean_text(cite.get_text(" ", strip=True)) if cite else "必应搜索")
        results.append(_doc(
            title=title,
            url=href,
            source=source,
            snippet=snippet[:600],
            published_at=parse_date(snippet),
            source_type="web",
        ))
        if len(results) >= limit:
            break
    if not results:
        raise SourceError("必应搜索未解析到结果")
    return results


def _baidu_data_url(node) -> str:
    """从百度结果的 data-log / data-url 中提取真实目标地址。"""
    if node is None:
        return ""
    for attr in ("data-log", "data-url", "data-mdurl"):
        value = node.get(attr)
        if not value:
            continue
        match = re.search(r'"mu"\s*:\s*"([^"]+)"', str(value))
        candidate = match.group(1) if match else str(value)
        candidate = html.unescape(candidate).replace("\\/", "/")
        if candidate.startswith("http"):
            return candidate
    return ""


async def _baidu_real_url(client: httpx.AsyncClient, href: str) -> str:
    """百度跳转链接无法直接解码，跟随一次 302 还原真实媒体地址。"""
    if "baidu.com/link" not in href and "/link?" not in href:
        return href
    try:
        response = await client.get(
            href, headers={"Referer": "https://m.baidu.com/"}, follow_redirects=False
        )
        location = response.headers.get("location") or ""
    except Exception:  # noqa: BLE001 - 单条跳转解析失败时丢弃该结果
        return ""
    location = html.unescape(str(location))
    return location if location.startswith("http") else ""


async def baidu_search(client: httpx.AsyncClient, keyword: str, limit: int = 10) -> list[dict[str, Any]]:
    """百度网页搜索，优先移动端（桌面端更容易触发安全验证）。

    百度对数据中心出口风控较严：命中安全验证时明确报错，由上层降级到其他引擎。
    跳转链接会尽量还原成真实媒体地址，避免被来源屏蔽规则误过滤。
    """
    last_error: Exception | None = None
    for url, params, referer in (
        ("https://m.baidu.com/s", {"word": keyword}, "https://m.baidu.com/"),
        (config.SOURCES["baidu"]["url"], {"wd": keyword}, "https://www.baidu.com/"),
    ):
        try:
            response = await _get(client, url, params=params, headers={"Referer": referer})
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            continue
        text = response.text or ""
        if "wappass.baidu.com" in str(response.url) or ("安全验证" in text and len(text) < 20000):
            last_error = SourceError("百度触发安全验证")
            continue
        soup = BeautifulSoup(text, "lxml")
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        for heading in soup.select("h3"):
            title = clean_text(heading.get_text("", strip=True))
            link = heading.find("a")
            href = (
                _baidu_data_url(link)
                or _baidu_data_url(heading)
                or _baidu_data_url(heading.parent)
                or (link.get("href") if link else "")
                or ""
            )
            if not title or not href or href.startswith("javascript"):
                continue
            if href.startswith("/"):
                href = urljoin("https://m.baidu.com", href)
            href = await _baidu_real_url(client, href)
            if not href or href in seen or title in seen:
                continue
            seen.add(href)
            seen.add(title)
            container = heading.find_parent(["div", "li"]) or heading.parent
            snippet = ""
            if container is not None:
                abstract = container.select_one(".c-abstract, .c-span-last, .content-right")
                snippet = (
                    clean_text(abstract.get_text(" ", strip=True))
                    if abstract is not None
                    else clean_text(container.get_text(" ", strip=True)).replace(title, "", 1)
                )
            source = source_from_url(href, "百度搜索")
            for media in [
                "央视网", "人民网", "新华网", "中国新闻网", "中新网", "澎湃新闻",
                "新京报", "腾讯新闻", "网易", "新浪", "搜狐", "微博", "海报新闻", "海峡网",
            ]:
                if media in title:
                    source = media
                    break
            results.append(_doc(
                title=title,
                url=href,
                source=source,
                snippet=snippet[:600],
                published_at=parse_date(snippet),
                source_type="web",
            ))
            if len(results) >= limit:
                break
        if results:
            return results
        last_error = SourceError("百度搜索未解析到结果")
    raise last_error or SourceError("百度搜索失败")


async def search_web(
    keyword: str,
    limit_per_query: int = 8,
    engines: tuple[str, ...] = ("so",),
    overseas: bool = False,
) -> dict[str, Any]:
    """多检索式搜索。默认 360（当前环境召回最稳）；可在失败时补搜必应/搜狗。

    overseas=True 时追加境外司法/市场影响的检索式（只走必应）。
    """
    engine_funcs = {"so": so_search, "sogou": sogou_search, "bing": bing_search, "baidu": baidu_search, "bilibili": bilibili_search}
    groups = list(config.NEGATIVE_QUERY_GROUPS)
    if overseas:
        groups.extend(config.OVERSEAS_QUERY_GROUPS)
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    seen: set[str] = set()

    async with _client() as client:
        # 搜索引擎有反爬限流，串行 + 随机间隔比并发更稳定。
        tasks: list[tuple[str, str]] = []
        for group in groups:
            if group.get("engine"):
                tasks.append((group["engine"], group["code"]))
                continue
            for engine in engines:
                tasks.append((engine, group["code"]))

        async def run(engine: str, query: str):
            try:
                return await engine_funcs[engine](client, query, limit_per_query)
            except Exception as exc:  # noqa: BLE001
                return exc

        responses = []
        failed: list[int] = []
        for index, (engine, code) in enumerate(tasks):
            group = next(g for g in groups if g["code"] == code)
            query = group["query"].format(name=keyword)
            responses.append(await run(engine, query))
            if isinstance(responses[-1], Exception):
                failed.append(index)
            if index < len(tasks) - 1:
                await asyncio.sleep(1.0 + (index % 3) * 0.4)

        # 被限流或偶发失败时，间隔后重试一次。
        for index in failed:
            engine, code = tasks[index]
            group = next(g for g in groups if g["code"] == code)
            await asyncio.sleep(2.0)
            responses[index] = await run(engine, group["query"].format(name=keyword))

    for (engine, code), response in zip(tasks, responses):
        if isinstance(response, Exception):
            errors.append({"engine": engine, "query_group": code, "error": str(response)})
            continue
        for item in response:
            text = (item.get("title") or "") + " " + (item.get("snippet") or "")
            if keyword and keyword not in text:
                continue
            key = item.get("url") or item.get("title")
            if key in seen:
                continue
            seen.add(key)
            item["query_group"] = code
            results.append(item)

    # 主引擎结果不足时补搜；补搜只发生在默认引擎组合上，避免递归。
    async def merge_fallback(extra_engine: str) -> None:
        fallback = await search_web(keyword, limit_per_query, (extra_engine,))
        errors.extend(fallback["errors"])
        for item in fallback["items"]:
            key = item.get("url") or item.get("title")
            if key not in seen:
                seen.add(key)
                results.append(item)

    if engines == ("so",):
        if len(results) < 5:
            await merge_fallback("sogou")
        # 360/搜狗被限流时，B 站搜索通常仍可用，作为第三路兜底。
        if len(results) < 5:
            await merge_fallback("bilibili")
        if not results:
            await merge_fallback("bing")

    return {"items": results[:config.HISTORY_MAX_RESULTS], "errors": errors, "fetched_at": now_iso()}


def _platform_url(key: str, keyword: str) -> str:
    for platform in config.PLATFORMS:
        if platform["key"] == key:
            return platform["url"].format(kw=quote(keyword))
    return ""


def _sample_text(text: str, keyword: str) -> str:
    """截断过长的样例标题，优先保留实体名称所在片段。"""
    text = clean_text(text)
    if len(text) <= 120:
        return text
    index = text.find(keyword) if keyword else -1
    if index >= 100:
        start = max(0, index - 50)
        return "…" + text[start:start + 120] + "…"
    return text[:120] + "…"


def _probe(
    key: str,
    keyword: str,
    *,
    ok: bool = True,
    status: str = "UNVERIFIED",
    total: int = 0,
    matched: int = 0,
    samples: list[str] | None = None,
    note: str = "",
) -> dict[str, Any]:
    return {
        "ok": ok,
        "platform": key,
        "status": status,
        "total": int(total or 0),
        "matched": int(matched or 0),
        "samples": [_sample_text(x, keyword) for x in (samples or []) if clean_text(x)][:3],
        "note": note,
        "url": _platform_url(key, keyword),
    }


def _probe_error(key: str, keyword: str, exc: Exception) -> dict[str, Any]:
    return _probe(
        key, keyword, ok=False, status="UNVERIFIED",
        note=f"自动查询失败：{type(exc).__name__}: {str(exc)[:160]}",
    )


def _entity_terms(keyword: str, aliases: list[str] | None = None) -> list[str]:
    """返回用于判断结果与实体是否直接相关的名称集合（名称 + 别名）。"""
    terms: list[str] = []
    for value in [keyword, *(aliases or [])]:
        text = clean_text(value)
        if text and text not in terms:
            terms.append(text)
    return terms


def _matched_titles(titles: list[str], terms: list[str]) -> list[str]:
    return [title for title in titles if any(term in title for term in terms)]


async def platform_cctv_probe(keyword: str, aliases: list[str] | None = None) -> dict[str, Any]:
    """央视网：移动搜索接口 if3g_search.php，标题命中才算可确认。"""
    params = {
        "page": 1, "qtext": keyword, "type": "video", "sort": "SCORE",
        "pageSize": 20, "channel": "",
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": "https://search.cctv.com/m/search.php?qtext=" + quote(keyword) + "&type=video",
    }
    async with _client() as client:
        response = await _get(client, "https://search.cctv.com/m/if3g_search.php", params=params, headers=headers)
    data = response.json()
    items = data.get("list") or []
    total = int(data.get("total") or 0)
    titles = [
        clean_text(i.get("DRETITLE") or i.get("all_title") or i.get("title") or "")
        for i in items
    ]
    matched_titles = _matched_titles(titles, _entity_terms(keyword, aliases))
    matched = len(matched_titles)
    if matched:
        status = "VERIFIED_AVAILABLE"
    elif total:
        status = "RELATED_ONLY"
    else:
        status = "VERIFIED_NONE"
    return _probe(
        "cctv", keyword, status=status, total=total, matched=matched,
        samples=matched_titles,
        note=f"央视网检索到 {total} 条视频，标题命中 {matched} 条；标题命中才计为可确认在线。",
    )


async def platform_tencent_probe(keyword: str, aliases: list[str] | None = None) -> dict[str, Any]:
    """腾讯视频：公开搜索接口，dataType=2 视为长视频作品。"""
    endpoint = (
        "https://pbaccess.video.qq.com/trpc.videosearch.mobile_search."
        "MultiTerminalSearch/MbSearch?vversion_platform=2"
    )
    headers = {
        "Origin": "https://v.qq.com",
        "Referer": "https://v.qq.com/x/search/?q=" + quote(keyword),
        "Content-Type": "application/json",
    }
    async with _client() as client:
        response = await client.post(
            endpoint, json={"query": keyword, "pagenum": 0, "pagesize": 30}, headers=headers
        )
    if response.status_code >= 400:
        raise SourceError(f"HTTP {response.status_code}: tencent search")
    normal = (response.json().get("data") or {}).get("normalList") or {}
    total = int(normal.get("totalNum") or 0)
    items = normal.get("itemList") or []
    works: list[str] = []
    titles: list[str] = []
    for item in items:
        video = item.get("videoInfo") or {}
        title = clean_text(video.get("title") or "")
        if title:
            titles.append(title)
        if (item.get("doc") or {}).get("dataType") == 2 and title:
            works.append(title)
    terms = _entity_terms(keyword, aliases)
    matched_works = _matched_titles(works, terms)
    matched_titles = _matched_titles(titles, terms)
    matched = len(matched_titles)
    if matched_works:
        status = "VERIFIED_AVAILABLE"
    elif total or titles:
        status = "RELATED_ONLY"
    else:
        status = "VERIFIED_NONE"
    return _probe(
        "tencent", keyword, status=status, total=total, matched=matched,
        samples=list(dict.fromkeys(matched_works + matched_titles)),
        note=(
            f"腾讯视频检索到 {total} 条，长视频作品 {len(works)} 部，"
            f"其中标题命中 {len(matched_works)} 部；相关标题命中 {matched} 条。"
        ),
    )


async def platform_iqiyi_probe(keyword: str, aliases: list[str] | None = None) -> dict[str, Any]:
    """爱奇艺：公开搜索接口，template 101/102/103 为长视频专辑/作品。"""
    url = "https://mesh.if.iqiyi.com/portal/lw/search/homePageV3?key=" + quote(keyword)
    headers = {"Referer": "https://www.iqiyi.com/"}
    async with _client() as client:
        response = await _get(client, url, headers=headers)
    data = response.json().get("data") or {}
    templates = data.get("templates") or []
    total = int(data.get("resultNum") or 0)
    works: list[str] = []
    titles: list[str] = []
    for template in templates:
        album = template.get("albumInfo") or {}
        title = clean_text(album.get("title") or "")
        if title:
            titles.append(title)
        if template.get("template") in (101, 102, 103) and title:
            works.append(title)
    terms = _entity_terms(keyword, aliases)
    matched_works = _matched_titles(works, terms)
    matched_titles = _matched_titles(titles, terms)
    matched = len(matched_titles)
    if matched_works:
        status = "VERIFIED_AVAILABLE"
    elif templates:
        status = "RELATED_ONLY"
    else:
        status = "VERIFIED_NONE"
    return _probe(
        "iqiyi", keyword, status=status, total=total, matched=matched,
        samples=list(dict.fromkeys(matched_works + matched_titles)),
        note=(
            f"爱奇艺检索到 {total} 条，首屏长视频作品 {len(works)} 部，"
            f"其中标题命中 {len(matched_works)} 部；相关标题命中 {matched} 条。"
        ),
    )


async def platform_youku_probe(keyword: str, aliases: list[str] | None = None) -> dict[str, Any]:
    """优酷：解析搜索页 SSR 的完整结果数据，读取影视总条数与首屏结果。"""
    url = _platform_url("youku", keyword)
    async with _client() as client:
        response = await _get(client, url, headers={"Referer": "https://so.youku.com/"})
    titles: list[str] = []
    total = 0
    match = re.search(
        r"window\.__INITIAL_DATA__\s*=\s*(\{.*?\});\s*window\.", response.text, re.S
    )
    if match:
        try:
            payload = json.loads(match.group(1))
        except (TypeError, ValueError):
            payload = {}
        search_data = (payload.get("data") or {}).get("data") or {}
        for tab in ((search_data.get("filter") or {}).get("tab") or []):
            label = str(tab.get("title") or "")
            count_match = re.search(r"(?:影视|视频)\((\d+)\)", label)
            if count_match:
                total = int(count_match.group(1))
                break

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                title_dto = node.get("titleDTO")
                if node.get("videoId") and isinstance(title_dto, dict):
                    title = clean_text(title_dto.get("displayName") or "")
                    if title:
                        titles.append(title)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(payload)
    if not titles:
        soup = BeautifulSoup(response.text, "lxml")
        for anchor in soup.select('a[href*="v.youku.com/video?s="][title]'):
            title = clean_text(anchor.get("title") or anchor.get_text(" ", strip=True))
            if title:
                titles.append(title)
    titles = list(dict.fromkeys(titles))
    if not total:
        total = len(titles)
    matched_titles = _matched_titles(titles, _entity_terms(keyword, aliases))
    matched = len(matched_titles)
    if matched:
        status = "VERIFIED_AVAILABLE"
    elif titles:
        status = "RELATED_ONLY"
    else:
        status = "VERIFIED_NONE"
    return _probe(
        "youku", keyword, status=status, total=total, matched=matched,
        samples=matched_titles,
        note=(
            f"优酷站内视频搜索共 {total} 条，首屏返回 {len(titles)} 条，"
            f"标题命中 {matched} 条。"
        ),
    )


def _mgtv_signed_params(keyword: str) -> str:
    secret = "xHAa3YZflWLogZUOzl"
    params = {
        "q": keyword, "pn": 1, "pc": 20, "uid": "", "corr": 0,
        "src": "mgtv", "did": uuid.uuid4().hex,
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "signVersion": "1", "signNonce": uuid.uuid4().hex,
    }
    pairs = []
    for key in sorted(params):
        value = params[key]
        if isinstance(value, str) and not value.strip():
            continue
        pairs.append(f"{quote(str(key), safe='')}={quote(str(value), safe=':/')}")
    query = "&".join(pairs)
    signature = hashlib.md5((secret + query + secret).encode("utf-8")).hexdigest()
    return f"{query}&signature={signature}"


async def platform_mgtv_probe(keyword: str, aliases: list[str] | None = None) -> dict[str, Any]:
    """芒果TV：公开搜索接口，需按站点规则生成签名。"""
    url = "https://mobileso.bz.mgtv.com/pc/search/v2?" + _mgtv_signed_params(keyword)
    headers = {"Referer": "https://so.mgtv.com/", "Origin": "https://so.mgtv.com"}
    async with _client() as client:
        response = await _get(client, url, headers=headers)
    data = response.json().get("data") or {}
    total = int(data.get("totalHits") or 0)
    contents = data.get("contents") or []
    titles: list[str] = []
    for item in contents:
        body = item.get("data") or {}
        title = clean_text(body.get("hitTitle") or body.get("title") or body.get("name") or "")
        if title:
            titles.append(title)
    matched_titles = _matched_titles(titles, _entity_terms(keyword, aliases))
    matched = len(matched_titles)
    if matched:
        status = "VERIFIED_AVAILABLE"
    elif total:
        status = "RELATED_ONLY"
    else:
        status = "VERIFIED_NONE"
    return _probe(
        "mgtv", keyword, status=status, total=total, matched=matched,
        samples=matched_titles,
        note=f"芒果TV检索到 {total} 条，首屏内容 {len(contents)} 条，标题命中 {matched} 条。",
    )


async def platform_bilibili_probe(keyword: str, aliases: list[str] | None = None) -> dict[str, Any]:
    """B站：先取搜索页 Cookie，再调用站内搜索 API 获取真实结果与总数。"""
    search_url = _platform_url("bilibili", keyword)
    api_url = "https://api.bilibili.com/x/web-interface/search/type"
    async with _client() as client:
        await _get(client, search_url, headers={"Referer": "https://www.bilibili.com/"})
        response = await _get(
            client, api_url,
            params={"search_type": "video", "keyword": keyword, "page": 1},
            headers={"Referer": "https://search.bilibili.com/"},
        )
    payload = response.json()
    if payload.get("code") not in (0, None):
        raise SourceError(f"B站搜索接口返回 {payload.get('code')}: {payload.get('message')}")
    data = payload.get("data") or {}
    total = int(data.get("numResults") or 0)
    titles = [
        clean_text(item.get("title") or "")
        for item in (data.get("result") or [])
    ]
    matched_titles = _matched_titles(titles, _entity_terms(keyword, aliases))
    matched = len(matched_titles)
    if matched:
        status = "VERIFIED_AVAILABLE"
    elif titles:
        status = "RELATED_ONLY"
    else:
        status = "VERIFIED_NONE"
    return _probe(
        "bilibili", keyword, status=status, total=total, matched=matched,
        samples=matched_titles,
        note=(
            f"B站检索到 {total} 条（站方显示上限），首屏 {len(titles)} 条，"
            f"标题命中 {matched} 条；UGC 内容不等于版权作品在架。"
        ),
    )


PROBES = {
    "cctv": platform_cctv_probe,
    "tencent": platform_tencent_probe,
    "iqiyi": platform_iqiyi_probe,
    "youku": platform_youku_probe,
    "mgtv": platform_mgtv_probe,
    "bilibili": platform_bilibili_probe,
}


async def platform_probe(
    keyword: str, platform_key: str, aliases: list[str] | None = None
) -> dict[str, Any]:
    probe = PROBES.get(platform_key)
    if probe is None:
        return _probe_error(platform_key, keyword, ValueError("未知平台"))
    try:
        return await asyncio.wait_for(
            probe(keyword, aliases), timeout=config.SCRAPE_TIMEOUT + 8
        )
    except Exception as exc:  # noqa: BLE001
        return _probe_error(platform_key, keyword, exc)


async def platform_probe_all(
    keyword: str, aliases: list[str] | None = None
) -> dict[str, dict[str, Any]]:
    keys = [p["key"] for p in config.PLATFORMS]
    results = await asyncio.gather(
        *(platform_probe(keyword, key, aliases) for key in keys)
    )
    return dict(zip(keys, results))
