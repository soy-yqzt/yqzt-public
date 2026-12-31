"""一次性热搜扫描（供 GitHub Actions 定时任务使用）。

直接连接外部 PostgreSQL（Neon）抓取热搜并写库，不依赖 Web 容器，
因此不会唤醒 SnapDeploy 上的免费容器、不消耗容器小时。

用法：
    python -m scripts.hot_scan_once
"""
from __future__ import annotations

import asyncio
import json
import sys

from app import ai_settings, config, rules, services
from app.db import init_db


async def _run() -> int:
    if not config.DATABASE_URL.lower().startswith(("postgres://", "postgresql://")):
        print(
            "[hot-scan] DATABASE_URL 未配置为 PostgreSQL，拒绝执行（避免写入临时 SQLite）",
            file=sys.stderr,
        )
        return 2

    init_db()
    rules.apply()
    # 读取数据库中的 AI 模式，确保热搜收录与后台所选模式一致
    # （队列模式生成 TRAE 待处理任务 / API 模式自动判定 / 规则模式兜底）。
    ai_settings.apply()
    settings = services.hot_scan_settings()
    if not settings["enabled"]:
        print("[hot-scan] 后台已关闭定时抓取，跳过本次执行")
        return 0
    result = await services.scan_hot(trigger="scheduled")

    pending = list(services._HOT_ALERT_TASKS)
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    summary = {
        "scanId": result.get("scanId"),
        "fetchedAt": result.get("fetchedAt"),
        "items": len(result.get("items") or []),
        "errors": len(result.get("errors") or []),
        "alerts": len(result.get("alerts") or []),
        "sources": [
            {
                "key": item.get("key"),
                "status": item.get("lastStatus"),
                "count": item.get("lastItemCount"),
            }
            for item in result.get("sources") or []
        ],
    }
    print("[hot-scan] " + json.dumps(summary, ensure_ascii=False))
    return 0 if summary["items"] > 0 else 1


def main() -> int:
    return asyncio.run(_run())


if __name__ == "__main__":
    raise SystemExit(main())
