import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import ai, config, services
from app import db as db_module
from app.db import db, init_db, now_iso


def _fact_payload(code: str = "A7", score: int = 0) -> dict:
    return {
        "facts": [{"code": code, "desc": "事实", "score": score, "evidence": ["b1"]}],
        "flags": [],
        "subject_role": "self",
    }


def _seed_entity(conn, name: str, count: int) -> tuple[int, list[int]]:
    now = now_iso()
    conn.execute(
        """INSERT INTO entities(name, category, aliases, market_scope, status,
        overall_level, eval_status, created_at, updated_at)
        VALUES (?,?, '[]', 'domestic', 'active', 'blue', 'effective', ?, ?)""",
        (name, "celebrity", now, now),
    )
    entity_id = int(conn.execute(
        "SELECT id FROM entities WHERE name=?", (name,)
    ).fetchone()["id"])
    event_ids: list[int] = []
    for index in range(count):
        event_id = int(conn.execute(
            """INSERT INTO events
            (entity_id, fingerprint, title, occurred_at, first_seen_at,
             last_seen_at, created_at, updated_at, ai_status)
            VALUES (?,?,?,?,?,?,?,?,'pending_agent')""",
            (entity_id, f"{name}-{index}", f"{name}事件{index}", "2024-01-01",
             now, now, now, now),
        ).lastrowid)
        event_ids.append(event_id)
        conn.execute(
            """INSERT INTO documents
            (event_id, entity_id, title, url, source, authority,
             published_at, fetched_at, snippet)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (event_id, entity_id, f"{name}事件{index}", f"https://e.com/{name}/{index}",
             "测试", 50, "2024-01-01", now, "snippet"),
        )
    return entity_id, event_ids


class AllTasksBundleTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.patch = mock.patch.object(db_module, "DB_PATH", self.db_path)
        self.patch.start()
        init_db()
        self.original_mode = config.AI_MODE
        config.AI_MODE = "trae_agent"

    def tearDown(self):
        config.AI_MODE = self.original_mode
        self.patch.stop()
        self.temp_dir.cleanup()

    def _seed(self) -> None:
        with db() as conn:
            self.entity_a, self.events_a = _seed_entity(conn, "实体甲", 2)
            self.entity_b, self.events_b = _seed_entity(conn, "实体乙", 3)
        # 先提交再取实体：get_entity 使用独立连接，未提交数据不可见。
        with db() as conn:
            for entity_id in (self.entity_a, self.entity_b):
                entity = services.get_entity(entity_id)
                services._consolidate_agent_tasks(conn, entity)

    def test_bundle_combines_entities(self):
        self._seed()
        bundle = services.build_all_tasks_bundle()
        self.assertEqual(bundle["task_count"], 2)
        self.assertEqual(bundle["event_count"], 5)
        self.assertEqual(sorted(bundle["event_ids"]), sorted(self.events_a + self.events_b))
        self.assertIn("实体甲", bundle["prompt"])
        self.assertIn("实体乙", bundle["prompt"])
        # 指令必须逐事件明确 event_id，避免 AI 混淆。
        for event_id in self.events_a + self.events_b:
            self.assertIn(f"event_id={event_id}", bundle["prompt"])
        self.assertEqual(bundle["remaining_tasks"], 0)

    def test_bundle_respects_event_cap(self):
        self._seed()
        with mock.patch.object(config, "AI_ALL_TASKS_MAX_EVENTS", 4):
            bundle = services.build_all_tasks_bundle()
        # 每个任务 2/3 条事件，任务为单位选取：第一个任务入选，第二个超限留在队列。
        self.assertEqual(bundle["task_count"], 1)
        self.assertEqual(bundle["event_count"], 2)
        self.assertEqual(bundle["remaining_tasks"], 1)

    def test_bundle_respects_prompt_budget(self):
        self._seed()
        with mock.patch.object(config, "AI_AGENT_PROMPT_BUDGET", 3000):
            bundle = services.build_all_tasks_bundle()
        # 字符预算不足时每个实体只保留 1 条事件，剩余任务留在队列。
        self.assertEqual(bundle["event_count"], 1)
        self.assertEqual(bundle["remaining_tasks"], 1)
        self.assertEqual(bundle["remaining_events"], 4)

    def test_submit_batch_applies_all_and_clears_queue(self):
        self._seed()
        bundle = services.build_all_tasks_bundle()
        payload = json.dumps(
            {str(event_id): _fact_payload() for event_id in bundle["event_ids"]},
            ensure_ascii=False,
        )
        result = services.submit_ai_tasks_batch(payload, bundle["event_ids"])
        self.assertEqual(len(result["applied_event_ids"]), 5)
        self.assertEqual(result["entity_count"], 2)
        self.assertEqual(result["remaining_events"], 0)
        with db() as conn:
            statuses = {
                row["id"]: row["ai_status"]
                for row in conn.execute(
                    "SELECT id, ai_status FROM events WHERE id IN "
                    f"({','.join('?' for _ in bundle['event_ids'])})",
                    bundle["event_ids"],
                ).fetchall()
            }
            tasks = conn.execute(
                "SELECT status FROM ai_tasks WHERE status='pending_agent'"
            ).fetchall()
        self.assertTrue(all(status == "ai" for status in statuses.values()))
        self.assertEqual(len(tasks), 0)

    def test_submit_batch_rejects_missing_event(self):
        self._seed()
        bundle = services.build_all_tasks_bundle()
        partial = {str(event_id): _fact_payload() for event_id in bundle["event_ids"][:-1]}
        with self.assertRaises(ValueError) as ctx:
            services.submit_ai_tasks_batch(json.dumps(partial), bundle["event_ids"])
        self.assertIn("已识别", str(ctx.exception))

    def test_submit_batch_rejects_processed_event(self):
        self._seed()
        bundle = services.build_all_tasks_bundle()
        payload = json.dumps(
            {str(event_id): _fact_payload() for event_id in bundle["event_ids"]},
            ensure_ascii=False,
        )
        services.submit_ai_tasks_batch(payload, bundle["event_ids"])
        with self.assertRaises(ValueError) as ctx:
            services.submit_ai_tasks_batch(payload, bundle["event_ids"])
        self.assertIn("已处理", str(ctx.exception))


class UnrelatedAndBatchReviewTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.patch = mock.patch.object(db_module, "DB_PATH", self.db_path)
        self.patch.start()
        init_db()

    def tearDown(self):
        self.patch.stop()
        self.temp_dir.cleanup()

    _seq = 0

    def _seed_event(
        self,
        level: str = "blue",
        eval_status: str = "effective",
        basis: str = "[]",
        flag: int = 0,
    ) -> tuple[int, int]:
        UnrelatedAndBatchReviewTest._seq += 1
        name = f"张三{UnrelatedAndBatchReviewTest._seq}"
        now = now_iso()
        with db() as conn:
            entity_id = int(conn.execute(
                """INSERT INTO entities(name, category, status, overall_level,
                created_at, updated_at) VALUES (?,'celebrity','active','blue',?,?)""",
                (name, now, now),
            ).lastrowid)
            event_id = int(conn.execute(
                """INSERT INTO events(entity_id, fingerprint, title, first_seen_at,
                last_seen_at, level, level_score, level_basis, eval_status,
                unrelated_flag, rule_version, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    entity_id, "fp-1", "张三旧闻被误抓", now, now, level, 30,
                    basis, eval_status, flag, "3.0.0", now, now,
                ),
            ).lastrowid)
        return entity_id, event_id

    def test_flag_unrelated_puts_event_into_review_queue(self):
        _, event_id = self._seed_event()
        services.flag_event_unrelated(event_id, reason="标题仅提及，负面主体另有其人")
        queue = services.review_queue()
        item = next((row for row in queue if row["id"] == event_id), None)
        self.assertIsNotNone(item)
        self.assertEqual(int(item["unrelated_flag"]), 1)
        self.assertEqual(item["eval_status"], "pending_review")
        self.assertTrue(item["basis_due_at"])

    def test_batch_review_archive_keeps_original_level(self):
        _, blue_id = self._seed_event(level="blue")
        _, yellow_id = self._seed_event(level="yellow")
        result = services.batch_review_archive([blue_id, yellow_id])
        self.assertEqual(sorted(result["archived"]), sorted([blue_id, yellow_id]))
        self.assertEqual(result["failed"], [])
        with db() as conn:
            rows = conn.execute(
                "SELECT level, eval_status, archived_at, unrelated_flag FROM events "
                f"WHERE id IN ({blue_id},{yellow_id})"
            ).fetchall()
        for row in rows:
            self.assertIn(row["level"], {"blue", "yellow"})
            self.assertEqual(row["eval_status"], "effective")
            self.assertTrue(row["archived_at"])
            self.assertEqual(int(row["unrelated_flag"]), 0)

    def test_batch_review_archive_rejects_orange_without_basis(self):
        _, orange_id = self._seed_event(level="orange", eval_status="pending_review")
        result = services.batch_review_archive([orange_id])
        self.assertEqual(result["archived"], [])
        self.assertEqual(len(result["failed"]), 1)
        self.assertIn("依据", result["failed"][0]["error"])

    def test_batch_review_archive_clears_unrelated_flag(self):
        _, event_id = self._seed_event(level="blue", eval_status="pending_review", flag=1)
        result = services.batch_review_archive([event_id])
        self.assertEqual(result["archived"], [event_id])
        with db() as conn:
            row = conn.execute(
                "SELECT eval_status, unrelated_flag FROM events WHERE id=?", (event_id,)
            ).fetchone()
        self.assertEqual(row["eval_status"], "effective")
        self.assertEqual(int(row["unrelated_flag"]), 0)

    def test_batch_review_delete_removes_events(self):
        entity_id, event_id = self._seed_event()
        with db() as conn:
            conn.execute(
                """INSERT INTO documents(event_id, entity_id, title, url, source,
                fetched_at) VALUES (?,?,?,?,?,?)""",
                (event_id, entity_id, "doc", "https://d.com/1", "来源", now_iso()),
            )
        result = services.batch_review_delete([event_id])
        self.assertEqual(result["deleted"], [event_id])
        self.assertEqual(result["failed"], [])
        with db() as conn:
            count = conn.execute(
                "SELECT COUNT(*) c FROM events WHERE id=?", (event_id,)
            ).fetchone()["c"]
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
