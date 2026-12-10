"""把本地 SQLite 快照导入 PostgreSQL。

用法：
    DATABASE_URL=postgresql://... .venv/bin/python scripts/migrate_to_postgres.py \
        --source data/yqzt.db --clear
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.db import db, import_sqlite_to_pg, init_db  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="导入 SQLite 数据到 PostgreSQL")
    parser.add_argument("--source", default=str(config.DB_PATH), help="SQLite 源文件")
    parser.add_argument("--clear", action="store_true", help="导入前清空目标库")
    args = parser.parse_args()

    if not config.DATABASE_URL:
        print("错误：请先设置 DATABASE_URL 环境变量", file=sys.stderr)
        return 2
    source = Path(args.source)
    if not source.exists():
        print(f"错误：源数据库不存在：{source}", file=sys.stderr)
        return 2

    init_db()
    with db() as conn:
        counts = import_sqlite_to_pg(conn, source, clear=args.clear)
    total = sum(counts.values())
    print(f"导入完成：{total} 行")
    for table, count in counts.items():
        print(f"  {table}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
