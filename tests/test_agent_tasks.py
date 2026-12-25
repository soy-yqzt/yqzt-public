import json
import tempfile
import unittest
from pathlib import Path

from app import ai, config, services
from app.db import db, init_db, now_iso
from app import db as db_module


DOCS = {
    716: [{"title": "t1", "source": "s", "url": "https://a", "published_at": "2024-01-01"}],
    717: [{"title": "t2", "source": "s", "url": "https://b", "published_at": "2024-01-02"}],
}


def _event(code: str, score: int) -> dict:
    return {
        "facts": [{"code": code, "desc": "d", "score": score, "evidence": ["b1"]}],
        "flags": [],
    }


class BatchParseTests(unittest.TestCase):
    def test_keyed_object(self):
        result = ai.parse_batch_output(
            {"716": _event("A2", 22), "717": _event("A7", 0)}, DOCS
        )
        self.assertEqual(sorted(result), [716, 717])

    def test_events_array_with_string_ids(self):
        result = ai.parse_batch_output(
            {"events": [
                {"event_id": "716", **_event("A2", 22)},
                {"eventId": 717, **_event("A7", 0)},
            ]},
            DOCS,
        )
        self.assertEqual(sorted(result), [716, 717])

    def test_list_without_ids_matches_order(self):
        result = ai.parse_batch_output([_event("A2", 22), _event("A7", 0)], DOCS)
        self.assertEqual(sorted(result), [716, 717])

    def test_missing_event_reports_count(self):
        with self.assertRaises(ValueError) as ctx:
            ai.parse_batch_output({"716": _event("A2", 22)}, DOCS)
        self.assertIn("已识别 1/2 个事件", str(ctx.exception))
        self.assertIn("717", str(ctx.exception))

    def test_skeleton_only_is_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            ai.parse_batch_output(
                {"716": {"facts": [], "flags": []}, "717": {"facts": [], "flags": []}},
                DOCS,
            )
        self.assertIn("所有事件的事实都为空", str(ctx.exception))

    def test_wrapped_string_payload(self):
        inner = json.dumps({"716": _event("A2", 22), "717": _event("A7", 0)})
        result = ai.parse_batch_output({"result": inner}, DOCS)
        self.assertEqual(sorted(result), [716, 717])

    def test_keyed_fact_list_and_missing_facts_entry(self):
        result = ai.parse_batch_output(
            {
                "716": [{"code": "A2", "desc": "d", "score": 22, "evidence": "b1"}],
                "717": {"flags": ["nationalHeat"]},
            },
            DOCS,
        )
        self.assertEqual(result[716][0]["A"][0]["evidence_ids"], ["b1"])
        self.assertEqual(result[717][0]["A"], [])
        self.assertTrue(result[717][0]["flags"]["nationalHeat"])

    def test_flags_list_and_evidence_alias(self):
        normalized, _ = ai.parse_output(
            {
                "facts": [
                    {"code": "A2", "desc": "d", "score": 22, "evidence": ["b1"]}
                ],
                "flags": ["nationalHeat", "hasOfficialMediaNaming"],
                "tainted": False,
                "cleared": False,
            },
            DOCS[716],
        )
        self.assertTrue(normalized["flags"]["nationalHeat"])
        self.assertTrue(normalized["flags"]["hasOfficialMediaNaming"])
        self.assertFalse(normalized["need_human"])


class ConsolidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_path = db_module.DB_PATH
        db_module.DB_PATH = Path(self.tmp.name) / "test.db"
        init_db()
        self.original_mode = config.AI_MODE
        self.original_max_events = config.AI_MAX_EVENTS
        self.original_budget = config.AI_AGENT_PROMPT_BUDGET
        config.AI_MODE = "trae_agent"
        config.AI_MAX_EVENTS = 8

    def tearDown(self):
        config.AI_MODE = self.original_mode
        config.AI_MAX_EVENTS = self.original_max_events
        config.AI_AGENT_PROMPT_BUDGET = self.original_budget
        db_module.DB_PATH = self.original_path
        self.tmp.cleanup()

    def _seed(self, count: int) -> int:
        with db() as conn:
            now = now_iso()
            conn.execute(
                """INSERT INTO entities
                (name, category, aliases, market_scope, status, overall_level,
                 eval_status, created_at, updated_at)
                VALUES ('测试实体','celebrity','[]','domestic','active','blue','effective',?,?)""",
                (now, now),
            )
            entity_id = conn.execute(
                "SELECT id FROM entities WHERE name='测试实体'"
            ).fetchone()["id"]
            for index in range(count):
                cur = conn.execute(
                    """INSERT INTO events
                    (entity_id, fingerprint, title, occurred_at, first_seen_at,
                     last_seen_at, created_at, updated_at, ai_status)
                    VALUES (?,?,?,?,?,?,?,?,'pending_agent')""",
                    (entity_id, f"f{index}", f"事件{index}", "2024-01-01",
                     now, now, now, now),
                )
                event_id = cur.lastrowid
                conn.execute(
                    """INSERT INTO documents
                    (event_id, entity_id, title, url, source, authority,
                     published_at, fetched_at, snippet)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                    (event_id, entity_id, f"事件{index}", f"https://e.com/{index}",
                     "测试", 50, "2024-01-01", now, "snippet"),
                )
        return entity_id

    def test_batch_is_capped_by_configured_max_events(self):
        config.AI_MAX_EVENTS = 24
        entity_id = self._seed(30)
        entity = services.get_entity(entity_id)
        with db() as conn:
            services._consolidate_agent_tasks(conn, entity)
            rows = conn.execute(
                "SELECT request_meta FROM ai_tasks WHERE status='pending_agent'"
            ).fetchall()
        self.assertEqual(len(rows), 1)
        meta = json.loads(rows[0]["request_meta"])
        self.assertEqual(len(meta["event_ids"]), 24)
        self.assertEqual(len(meta["event_ids"]), ai.agent_batch_limit())
        self.assertTrue(meta["batch"])

    def test_entity_batch_follows_admin_max_events(self):
        """后台“单次最多分析事件数”直接决定队列单任务事件数。"""
        config.AI_MAX_EVENTS = 6
        entity_id = self._seed(15)
        entity = services.get_entity(entity_id)
        with db() as conn:
            services._consolidate_agent_tasks(conn, entity)
            row = conn.execute(
                "SELECT request_meta FROM ai_tasks WHERE status='pending_agent'"
            ).fetchone()
        meta = json.loads(row["request_meta"])
        self.assertEqual(len(meta["event_ids"]), 6)
        self.assertIn("6 个事件", meta["user"])

    def test_existing_task_rebuilt_after_limit_lowered(self):
        """已生成的任务在保存新上限后立即按新上限重排。"""
        config.AI_MAX_EVENTS = 24
        entity_id = self._seed(30)
        entity = services.get_entity(entity_id)
        with db() as conn:
            services._consolidate_agent_tasks(conn, entity)
            before = conn.execute(
                "SELECT request_meta FROM ai_tasks WHERE status='pending_agent'"
            ).fetchone()
        self.assertEqual(len(json.loads(before["request_meta"])["event_ids"]), 24)
        config.AI_MAX_EVENTS = 8
        changed = services.consolidate_pending_agent_tasks()
        self.assertEqual(changed, 1)
        with db() as conn:
            after = conn.execute(
                "SELECT request_meta FROM ai_tasks WHERE status='pending_agent'"
            ).fetchall()
        self.assertEqual(len(after), 1)
        self.assertEqual(len(json.loads(after[0]["request_meta"])["event_ids"]), 8)

    def test_prompt_budget_reduces_events_per_task(self):
        """提示词超预算时自动减少本批事件数，避免 TRAE 输入超限。"""
        config.AI_MAX_EVENTS = 24
        config.AI_AGENT_PROMPT_BUDGET = 4000
        entity_id = self._seed(20)
        entity = services.get_entity(entity_id)
        with db() as conn:
            services._consolidate_agent_tasks(conn, entity)
            row = conn.execute(
                "SELECT request_meta FROM ai_tasks WHERE status='pending_agent'"
            ).fetchone()
        meta = json.loads(row["request_meta"])
        self.assertLess(len(meta["event_ids"]), 20)
        self.assertGreaterEqual(len(meta["event_ids"]), 1)
        self.assertLessEqual(len(meta["system"]) + len(meta["user"]), 4000)

    def test_single_event_tasks_are_merged_into_one_batch(self):
        entity_id = self._seed(8)
        entity = services.get_entity(entity_id)
        with db() as conn:
            # 模拟收录流程为每个事件写入的 pending 任务
            for row in conn.execute("SELECT id FROM events ORDER BY id").fetchall():
                conn.execute(
                    """INSERT INTO ai_tasks
                    (entity_id, event_id, capability, status, provider, model,
                     request_meta, response_json, error, latency_ms, created_at)
                    VALUES (?,?,'AI-06','pending_agent','TRAE','trae-client',?,'{}','',0,?)""",
                    (
                        entity_id,
                        row["id"],
                        json.dumps({"event_id": row["id"], "promptVersion": "3.2.6"}),
                        now_iso(),
                    ),
                )
            services._consolidate_agent_tasks(conn, entity)
            rows = conn.execute(
                "SELECT request_meta FROM ai_tasks WHERE status='pending_agent'"
            ).fetchall()
            # 再次整理应保留同一个批次，不重复创建
            services._consolidate_agent_tasks(conn, entity)
            again = conn.execute(
                "SELECT request_meta FROM ai_tasks WHERE status='pending_agent'"
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(again), 1)
        meta = json.loads(rows[0]["request_meta"])
        self.assertEqual(meta["event_ids"], list(range(1, 9)))
        self.assertEqual(meta["promptVersion"], ai.AGENT_PROMPT_VERSION)

    def test_same_day_same_topic_clusters_into_one_event(self):
        titles = [
            "20岁男星荣梓杉聚众淫乱被狗仔拍到视频并曝光,女友已报警 中华网",
            "荣梓杉的通报已出!不是聚众淫乱，可罪名比你想得还要严重 新浪财经",
            "20岁演员荣梓杉被警方通报被刑拘不到3小时，过往黑料被扒 网易订阅",
            "荣梓杉房塌,脚踏4条船还暴力打人,评论区已沦陷 网易订阅",
            "越扒越长大荣梓杉丑闻添猛料，如果女方不服从就 网易订阅",
        ]
        docs = [
            {
                "title": title,
                "snippet": "",
                "url": f"https://example.com/{index}",
                "source": "网易",
                "published_at": "2026-12-25",
            }
            for index, title in enumerate(titles)
        ]
        clusters = services._cluster_docs(docs, [])
        self.assertEqual(len(clusters), 1)
        self.assertEqual(len(clusters[0]["docs"]), len(titles))

    def test_same_day_different_topic_kept_separate(self):
        docs = [
            {
                "title": "荣梓杉偷税被税务部门罚款",
                "snippet": "",
                "url": "https://example.com/tax",
                "source": "网易",
                "published_at": "2026-12-25",
            },
            {
                "title": "荣梓杉聚众淫乱被警方通报",
                "snippet": "",
                "url": "https://example.com/moral",
                "source": "网易",
                "published_at": "2026-12-25",
            },
        ]
        clusters = services._cluster_docs(docs, [])
        self.assertEqual(len(clusters), 2)
        # 顺序反过来、私德来源权威度更高时，也不能吞并税务事件。
        docs[0]["authority"] = 95
        docs[1]["authority"] = 40
        clusters = services._cluster_docs(docs, [])
        self.assertEqual(len(clusters), 2)

    def test_incidental_strict_topic_in_body_does_not_block_same_day_merge(self):
        """评论稿正文顺带提到“阴阳合同”，不应被当成税务事件而拒绝与刑拘报道合并。"""
        entity_id = self._seed(0)
        with db() as conn:
            now = now_iso()
            spec = [
                (
                    "男星荣梓杉涉强奸案,被警方刑事拘留 澎湃新闻",
                    "澎湃新闻", 95, "一女子报警称被强奸，警方已将嫌疑人刑事拘留。",
                ),
                (
                    "观察|喂,荣梓杉们!学艺先学德,做戏先做人|刑事拘留|刑拘 新浪新闻",
                    "新浪", 60, "某人的代孕、弃养与阴阳合同，把艺人二字踩进泥里。",
                ),
            ]
            for index, (title, source, authority, snippet) in enumerate(spec):
                event_id = conn.execute(
                    """INSERT INTO events
                    (entity_id, fingerprint, title, occurred_at, first_seen_at,
                     last_seen_at, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (entity_id, f"body-strict-{index}", title, "2026-12-18",
                     now, now, now, now),
                ).lastrowid
                conn.execute(
                    """INSERT INTO documents
                    (event_id, entity_id, title, url, source, authority,
                     published_at, fetched_at, snippet)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                    (event_id, entity_id, title, f"https://example.com/body/{index}",
                     source, authority, "2026-12-18", now, snippet),
                )
            merged = services._merge_same_events(conn, entity_id)
            rows = conn.execute(
                "SELECT title, source_count FROM events WHERE entity_id=?", (entity_id,)
            ).fetchall()
        self.assertEqual(merged, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_count"], 2)
        self.assertEqual(rows[0]["title"], spec[0][0])

    def test_title_level_tax_topic_still_blocks_same_day_merge(self):
        tax = (
            "荣梓杉偷税被税务部门罚款",
            services._topic_sets("荣梓杉偷税被税务部门罚款", "补缴税款"),
        )
        moral = (
            "荣梓杉聚众淫乱被警方通报",
            services._topic_sets("荣梓杉聚众淫乱被警方通报", "警方通报"),
        )
        self.assertFalse(services._events_are_same(
            {"title": tax[0], "occurred_at": "2026-12-18", "fingerprint": "tax"},
            {"title": moral[0], "occurred_at": "2026-12-18", "fingerprint": "moral"},
            tax[1], moral[1],
        ))

    def test_merge_same_day_burst_events_and_keep_authoritative_title(self):
        entity_id = self._seed(0)
        titles = [
            "20岁男星荣梓杉聚众淫乱被狗仔拍到视频并曝光,女友已报警 中华网",
            "荣梓杉的通报已出!不是聚众淫乱，可罪名比你想得还要严重 新浪财经",
            "荣梓杉被警方通报被刑拘,过往黑料被扒 网易订阅",
            "荣梓杉房塌,脚踏4条船还暴力打人 网易订阅",
            "荣梓杉丑闻添猛料,女方被威胁 网易订阅",
        ]
        authorities = [60, 80, 70, 40, 40]
        with db() as conn:
            now = now_iso()
            for index, title in enumerate(titles):
                event_id = conn.execute(
                    """INSERT INTO events
                    (entity_id, fingerprint, title, occurred_at, first_seen_at,
                     last_seen_at, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (entity_id, f"burst-{index}", title, "2026-12-18", now, now, now, now),
                ).lastrowid
                conn.execute(
                    """INSERT INTO documents
                    (event_id, entity_id, title, url, source, authority, published_at, fetched_at)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (event_id, entity_id, title, f"https://example.com/burst/{index}",
                     "央视网" if index == 1 else "网易", authorities[index], "2026-12-18", now),
                )
            merged = services._merge_same_events(conn, entity_id)
            rows = conn.execute(
                "SELECT id, title, source_count FROM events WHERE entity_id=?", (entity_id,)
            ).fetchall()
            primaries = conn.execute(
                """SELECT d.title FROM documents d JOIN events e ON e.id=d.event_id
                WHERE e.entity_id=? AND d.is_primary=1""", (entity_id,),
            ).fetchall()
        self.assertEqual(merged, 4)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_count"], 5)
        self.assertEqual(len(primaries), 1)
        self.assertEqual(primaries[0]["title"], titles[1])

    def test_primary_source_prefers_higher_authority(self):
        entity_id = self._seed(0)
        with db() as conn:
            now = now_iso()
            event_id = conn.execute(
                """INSERT INTO events
                (entity_id, fingerprint, title, occurred_at, first_seen_at,
                 last_seen_at, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (entity_id, "primary-fp", "门户转载标题", "2026-12-25", now, now, now, now),
            ).lastrowid
            conn.execute(
                """INSERT INTO documents
                (event_id, entity_id, title, url, source, authority, published_at, fetched_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (event_id, entity_id, "门户转载标题", "https://example.com/low", "网易", 40,
                 "2026-12-25", now),
            )
            conn.execute(
                """INSERT INTO documents
                (event_id, entity_id, title, url, source, authority, published_at, fetched_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (event_id, entity_id, "央媒权威标题", "https://example.com/high", "央视网", 95,
                 "2026-12-25", now),
            )
            services._refresh_event_primary(conn, event_id)
            event = conn.execute("SELECT title FROM events WHERE id=?", (event_id,)).fetchone()
            primaries = conn.execute(
                "SELECT title FROM documents WHERE event_id=? AND is_primary=1", (event_id,)
            ).fetchall()
        self.assertEqual(event["title"], "央媒权威标题")
        self.assertEqual(len(primaries), 1)
        self.assertEqual(primaries[0]["title"], "央媒权威标题")

    def test_same_events_merge_after_ai(self):
        entity_id = self._seed(0)
        with db() as conn:
            now = now_iso()
            ids = []
            titles = ["某艺人被曝偷税并道歉", "某艺人被曝偷税后道歉"]
            for index, title in enumerate(titles):
                cur = conn.execute(
                    """INSERT INTO events
                    (entity_id, fingerprint, title, occurred_at, first_seen_at,
                     last_seen_at, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (entity_id, f"fp-{index}", title, "2024-01-01",
                     now, now, now, now),
                )
                event_id = cur.lastrowid
                ids.append(event_id)
                conn.execute(
                    """INSERT INTO documents
                    (event_id, entity_id, title, url, source, authority,
                     published_at, fetched_at, snippet)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                    (event_id, entity_id, title,
                     f"https://e.com/{index}", "测试", 50, "2024-01-01", now, "s"),
                )
            merged = services._merge_same_events(conn, entity_id)
            rows = conn.execute(
                "SELECT id, source_count FROM events WHERE entity_id=?", (entity_id,)
            ).fetchall()
        self.assertEqual(merged, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_count"], 2)

    def test_single_pending_event_creates_task(self):
        entity_id = self._seed(1)
        entity = services.get_entity(entity_id)
        with db() as conn:
            services._consolidate_agent_tasks(conn, entity)
            row = conn.execute(
                "SELECT event_id, request_meta FROM ai_tasks WHERE status='pending_agent'"
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["event_id"], 1)
        self.assertEqual(json.loads(row["request_meta"])["event_ids"], [1])

    def test_list_pending_tasks_reports_remaining_batches(self):
        entity_id = self._seed(30)
        entity = services.get_entity(entity_id)
        with db() as conn:
            services._consolidate_agent_tasks(conn, entity)
        tasks = services.list_ai_tasks("pending_agent")
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["event_count"], ai.agent_batch_limit())
        self.assertEqual(tasks[0]["pending_events"], 30)
        self.assertEqual(
            tasks[0]["remaining_events"], 30 - ai.agent_batch_limit()
        )


if __name__ == "__main__":
    unittest.main()
