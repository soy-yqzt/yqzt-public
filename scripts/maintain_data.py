#!/usr/bin/env python3
"""数据维护：规则版本审计、未定级事件补算。

用法：
  python3 scripts/maintain_data.py audit
  python3 scripts/maintain_data.py grade-missing --apply

说明：
- audit 只读，不修改数据库；它会报告规则版本分布、未定级事件，
  以及“用现有 facts 重新定级”会变化的数量，供人工判断是否需要重新抽取事实。
- grade-missing 只处理 level 为空的事件：用现有文档重建规则事实并定级。
  默认不写入；加 --apply 才写库，写入前自动备份 SQLite。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config, grading, services  # noqa: E402
from app.db import db  # noqa: E402
from app.textutil import build_heuristic_facts, entity_subject_role  # noqa: E402


def _backup() -> Path | None:
    if config.DATABASE_URL:
        print("PostgreSQL 模式：备份由托管数据库负责，跳过本地 SQLite 备份")
        return None
    target = config.DB_PATH.with_name(
        f"{config.DB_PATH.name}.bak-{datetime.now():%Y%m%d-%H%M%S}"
    )
    src = sqlite3.connect(config.DB_PATH)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target


def cmd_audit(_: argparse.Namespace) -> None:
    with db() as conn:
        counts = {
            table: conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
            for table in ("entities", "events", "documents", "platform_status")
        }
        versions = [
            (row["rule_version"], row["c"])
            for row in conn.execute(
                "SELECT rule_version, COUNT(*) AS c FROM events GROUP BY rule_version ORDER BY rule_version"
            ).fetchall()
        ]
        ungraded = conn.execute(
            "SELECT id, entity_id, title, ai_status FROM events WHERE level IS NULL ORDER BY id"
        ).fetchall()
        entities = {
            row["id"]: dict(row) for row in conn.execute("SELECT * FROM entities")
        }
        changes: Counter[tuple[str, str]] = Counter()
        changed_events: list[tuple[int, str, str, str, str]] = []
        for row in conn.execute("SELECT * FROM events ORDER BY id"):
            event = services._event_dict(row)
            facts = event.get("facts") or {}
            if not facts.get("A") and not facts.get("B"):
                continue
            entity = entities.get(event["entity_id"])
            if not entity:
                continue
            old = event.get("level") or "None"
            new = grading.evaluate_level(entity, facts)["level"]
            if old != new:
                changes[(old, new)] += 1
                changed_events.append(
                    (event["id"], entity.get("name") or "", event.get("title") or "", old, new)
                )

    print("数据量：", counts)
    print("规则版本：", versions)
    print(f"未定级事件：{len(ungraded)}")
    for row in ungraded[:20]:
        print(f"  #{row['id']} entity={row['entity_id']} ai={row['ai_status']} {row['title'][:60]}")
    print(f"用现有 facts 直接重算会变化：{sum(changes.values())} 条")
    for (old, new), count in changes.most_common():
        print(f"  {old} -> {new}: {count}")
    for item in changed_events[:20]:
        print(f"  #{item[0]} {item[1]} [{item[3]} -> {item[4]}] {item[2][:60]}")
    if changes:
        print(
            "\n注意：旧 facts 可能来自旧规则或旧 AI 输出，直接重算会把部分事件改错。"
            "\n正确做法是先对相关事件重新抽取事实（reanalyze），再重算。"
        )


def cmd_grade_missing(args: argparse.Namespace) -> None:
    if args.apply:
        backup = _backup()
        if backup:
            print("备份：", backup)
    results: list[tuple[int, str, str, str, str]] = []
    entity_ids: set[int] = set()
    with db() as conn:
        rows = conn.execute("SELECT * FROM events WHERE level IS NULL ORDER BY id").fetchall()
        for row in rows:
            event = services._event_dict(row)
            entity = services._entity_dict(
                conn.execute("SELECT * FROM entities WHERE id=?", (event["entity_id"],)).fetchone()
            )
            docs = services._event_documents(conn, event["id"])
            if not entity or not docs:
                results.append((event["id"], event.get("title") or "", "跳过：无实体或无文档", "", ""))
                continue
            facts = build_heuristic_facts(entity, docs)
            result = grading.evaluate_level(entity, facts)
            results.append(
                (
                    event["id"],
                    event.get("title") or "",
                    "未定级",
                    f"{result['level']} {result['levelScore']} {result['redFlag'] or ''}".strip(),
                    result["evalStatus"],
                )
            )
            if args.apply:
                services._apply_event_result(
                    conn, entity, event["id"], facts, {"status": "rule_fallback"}
                )
                entity_ids.add(event["entity_id"])

        for entity_id in sorted(entity_ids):
            services.recalc_entity(conn, entity_id)

    for event_id, title, old, new, status in results:
        print(f"#{event_id} {old} -> {new} ({status}) {title[:70]}")
    print(("已写入 " if args.apply else "试运行，未写入 ") + f"{len(results)} 条；实体 {len(entity_ids)} 个")


def cmd_rejudge(args: argparse.Namespace) -> None:
    """按当前规则重判历史事件（不重新调用 AI）。

    - 规则兜底/待处理事件：用现有文档重建新规则事实；
    - AI 事件：保留原有 facts，但套用新的主体归属与民事/刑事守卫；
    - 已归档（人工判定）事件不动；
    - 写入后合并同事件并重算实体等级。
    """
    if args.apply:
        backup = _backup()
        if backup:
            print("备份：", backup)
    stats: Counter[str] = Counter()
    roles: Counter[str] = Counter()
    changes: list[tuple[int, str, str, str, int, int]] = []
    entity_ids: set[int] = set()
    scanned = 0
    with db() as conn:
        if args.entity:
            target = str(args.entity).strip()
            rows = conn.execute(
                "SELECT id FROM entities WHERE CAST(id AS TEXT)=? OR name=? ORDER BY id",
                (target, target),
            ).fetchall()
            all_entity_ids = [int(row["id"]) for row in rows]
        else:
            all_entity_ids = [
                int(row["id"]) for row in conn.execute("SELECT id FROM entities ORDER BY id").fetchall()
            ]
    if args.limit:
        all_entity_ids = all_entity_ids[: int(args.limit)]
    # 按实体分批提交，避免单个长事务锁库，也避免超时后整体回滚。
    for index, entity_id in enumerate(all_entity_ids, 1):
        with db() as conn:
            entity_row = conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
            if not entity_row:
                continue
            entity = services._entity_dict(entity_row)
            archived_filter = "" if args.include_archived else " AND COALESCE(archived_at,'')=''"
            event_rows = conn.execute(
                f"SELECT * FROM events WHERE entity_id=?{archived_filter} ORDER BY id",
                (entity_id,),
            ).fetchall()
            for row in event_rows:
                scanned += 1
                event = services._event_dict(row)
                docs = services._event_documents(conn, event["id"])
                facts = event.get("facts") if isinstance(event.get("facts"), dict) else {}
                if event.get("ai_status") != "ai" or not facts:
                    if not docs:
                        stats["无文档"] += 1
                        continue
                    facts = build_heuristic_facts(entity, docs)
                    stats["重建规则事实"] += 1
                if not facts:
                    stats["无事实"] += 1
                    continue
                text = " ".join([
                    event.get("title") or "",
                    event.get("summary") or "",
                    *[
                        f"{doc.get('title') or ''} {doc.get('snippet') or ''}"
                        for doc in docs
                    ],
                ])
                role, note = entity_subject_role(
                    text, entity.get("name") or "", entity.get("aliases") or []
                )
                roles[role] += 1
                existing = str(facts.get("subject_role") or "unknown")
                if role in {"related", "third_party", "plaintiff", "victim"} and existing not in {
                    "related", "third_party", "plaintiff", "victim",
                }:
                    facts = {**facts, "subject_role": role, "subject_note": note}
                elif role == "self" and existing == "unknown":
                    facts = {**facts, "subject_role": "self", "subject_note": note}
                result = grading.evaluate_level(entity, facts)
                if event.get("archived_at"):
                    # 已归档事件只纠正“主体归属错误”导致的降级，保留人工定级。
                    if role not in {"related", "third_party", "plaintiff", "victim"}:
                        stats["归档保留"] += 1
                        continue
                    if grading.level_index(result["level"]) >= grading.level_index(event.get("level") or "blue"):
                        stats["归档保留"] += 1
                        continue
                changed = (
                    event.get("level") != result["level"]
                    or int(event.get("level_score") or 0) != result["levelScore"]
                    or bool(event.get("tainted")) != result["tainted"]
                )
                if changed:
                    stats["等级变化"] += 1
                    entity_ids.add(int(entity["id"]))
                    changes.append((
                        int(event["id"]), entity.get("name") or "", event.get("title") or "",
                        event.get("level") or "None", int(event.get("level_score") or 0),
                        result["levelScore"],
                    ))
                else:
                    stats["未变化"] += 1
                if args.apply:
                    services._apply_event_result(
                        conn, entity, int(event["id"]), facts, {"status": "rejudge"}
                    )
            if args.apply:
                services._merge_same_events(conn, entity_id)
                services.recalc_entity(conn, entity_id)
        if index % 10 == 0:
            print(
                f"进度：{index}/{len(all_entity_ids)} 个实体，{scanned} 条事件，"
                f"变化 {stats['等级变化']} 条",
                flush=True,
            )

    print("扫描事件：", scanned)
    print("统计：", dict(stats))
    print("主体归属：", dict(roles))
    for item in changes[:30]:
        print(f"  #{item[0]} {item[1]} [{item[3]} {item[4]} -> {item[5]}] {item[2][:60]}")
    if len(changes) > 30:
        print(f"  ... 其余 {len(changes) - 30} 条")
    print(("已写入并重算实体 " if args.apply else "试运行，未写入；涉及实体 ") + f"{len(entity_ids)} 个")


def main() -> None:
    parser = argparse.ArgumentParser(description="舆情侦探数据维护")
    sub = parser.add_subparsers(dest="command", required=True)

    audit = sub.add_parser("audit", help="只读审计规则版本与未定级事件")
    audit.set_defaults(func=cmd_audit)

    grade = sub.add_parser("grade-missing", help="为 level 为空的事件补算规则事实")
    grade.add_argument("--apply", action="store_true", help="写入数据库（默认只试运行）")
    grade.set_defaults(func=cmd_grade_missing)

    rejudge = sub.add_parser("rejudge", help="按当前规则重判历史事件（不重新调用 AI）")
    rejudge.add_argument("--apply", action="store_true", help="写入数据库（默认只试运行）")
    rejudge.add_argument("--limit", type=int, default=0, help="只处理前 N 个实体，便于分批验证")
    rejudge.add_argument("--entity", default="", help="只处理指定实体（ID 或名称）")
    rejudge.add_argument(
        "--include-archived", action="store_true",
        help="同时纠正已归档事件中因关联人员/第三方/原告导致的误判",
    )
    rejudge.set_defaults(func=cmd_rejudge)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
