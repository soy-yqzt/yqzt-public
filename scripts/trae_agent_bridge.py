#!/usr/bin/env python3
"""TRAE Agent 队列桥接 CLI。

网页端把事件排入 ai_tasks（status=pending_agent）。TRAE 客户端/Agent 用本脚本
取出任务、完成判断，再把 JSON 回填。

用法：
  python3 scripts/trae_agent_bridge.py list
  python3 scripts/trae_agent_bridge.py show 12
  python3 scripts/trae_agent_bridge.py submit 12 result.json
  python3 scripts/trae_agent_bridge.py skip 12

环境变量：
  YQZT_API      默认 http://127.0.0.1:8000
  ADMIN_TOKEN   与服务端 ADMIN_TOKEN 一致（服务端留空则可不填）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.getenv("YQZT_API", "http://127.0.0.1:8000").rstrip("/")
TOKEN = os.getenv("ADMIN_TOKEN", "").strip()


def request(method: str, path: str, payload: dict | None = None) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=body,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    if TOKEN:
        req.add_header("X-Admin-Token", TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "ignore")
        raise SystemExit(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"无法连接 {BASE}: {exc.reason}") from exc


def cmd_list(_: argparse.Namespace) -> None:
    tasks = request("GET", "/api/ai/tasks?status=pending_agent&limit=100").get("tasks", [])
    if not tasks:
        print("当前没有待处理任务。")
        return
    for task in tasks:
        print(f"#{task['id']}  {task.get('entity_name') or ''} · {task.get('event_title') or ''}")
        print(f"    状态={task.get('status')}  创建={task.get('created_at')}")


def cmd_show(args: argparse.Namespace) -> None:
    task = request("GET", f"/api/ai/tasks/{args.task_id}")
    meta = task.get("request_meta") or {}
    if meta.get("system") and meta.get("user"):
        prompt = f"{meta['system']}\n\n{meta['user']}"
    else:
        prompt = json.dumps(meta, ensure_ascii=False, indent=2)
    print(prompt)
    print(
        f"\n---\n任务 #{task['id']}：{task.get('entity_name')} · {task.get('event_title')}\n"
        f"完成后执行：python3 scripts/trae_agent_bridge.py submit {task['id']} result.json",
        file=sys.stderr,
    )


def cmd_submit(args: argparse.Namespace) -> None:
    with open(args.file, "r", encoding="utf-8") as fh:
        output = json.load(fh)
    detail = request("POST", f"/api/ai/tasks/{args.task_id}/submit", {"output": output})
    print(f"已回填 #{args.task_id}：{detail.get('name')} 当前等级 {detail.get('overall_level')} "
          f"{detail.get('overall_level_score')}，事件 {detail.get('event_count')} 个")


def cmd_skip(args: argparse.Namespace) -> None:
    request("POST", f"/api/ai/tasks/{args.task_id}/skip?reason=trae-agent-skip")
    print(f"已跳过 #{args.task_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description="TRAE Agent 舆情判断队列桥接")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出待处理任务").set_defaults(func=cmd_list)

    show = sub.add_parser("show", help="输出任务提示词")
    show.add_argument("task_id", type=int)
    show.set_defaults(func=cmd_show)

    submit = sub.add_parser("submit", help="提交 AI 结果 JSON")
    submit.add_argument("task_id", type=int)
    submit.add_argument("file")
    submit.set_defaults(func=cmd_submit)

    skip = sub.add_parser("skip", help="跳过任务")
    skip.add_argument("task_id", type=int)
    skip.set_defaults(func=cmd_skip)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
