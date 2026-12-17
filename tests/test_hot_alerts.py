import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import db as db_module
from app import services
from app.db import db, init_db, now_iso


class HotSourceOrderTest(unittest.TestCase):
    def test_weibo_entertainment_is_second(self):
        self.assertEqual(services.HOT_SOURCE_ORDER[:2], ["微博热搜", "微博文娱榜"])


class HotNegativeDetectionTest(unittest.TestCase):
    def test_detects_named_celebrity_negative_item(self):
        items = [
            {
                "title": "张昊唯被曝出轨，工作室回应",
                "source": "微博热搜",
                "source_key": "weibo",
                "url": "https://example.com/1",
                "rank": 3,
                "hot_score": "982341",
            },
            {"title": "某综艺官宣定档", "source": "微博热搜"},
            {"title": "李某某涉嫌偷税被立案", "source": "微博热搜"},
            {"title": "警方通报某地治安事件", "source": "微博热搜"},
        ]
        alerts = services.detect_hot_negative_items(items)
        self.assertEqual(len(alerts), 1)
        alert = alerts[0]
        self.assertEqual(alert["entity_name"], "张昊唯")
        self.assertEqual(alert["level"], "orange")
        self.assertIn("出轨", alert["matched_terms"])
        self.assertEqual(alert["category"], "celebrity")

    def test_positive_or_unnamed_items_are_ignored(self):
        items = [
            {"title": "张昊唯官宣新剧定档"},
            {"title": "曝某顶流塌房"},
            {"title": "网友热议暑期档电影"},
            {"title": "同事回应表白被拒后霸凌女子5年"},
            {"title": "女童抑郁住院期间遭患者家属猥亵"},
            {"title": "女童住院遭猥亵母亲将追究医院责任"},
            {"title": "警方通报老人遭男子殴打求饶系摆拍"},
            {"title": "独生女转走母亲57万遗产遭外婆起诉"},
            {"title": "奥迪中国被曝裁员，涉及研发、销售多个部门"},
        ]
        self.assertEqual(services.detect_hot_negative_items(items), [])

    def test_quoted_long_ip_is_allowed(self):
        items = [{"title": "《乘风破浪的姐姐》被曝恶意剪辑，节目组道歉"}]
        alerts = services.detect_hot_negative_items(items)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["entity_name"], "乘风破浪的姐姐")

    def test_entity_suing_others_is_not_orange(self):
        items = [{"title": "田曦薇起诉黑粉要求露脸道歉", "source": "微博热搜"}]
        alerts = services.detect_hot_negative_items(items)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["entity_name"], "田曦薇")
        self.assertEqual(alerts[0]["level"], "yellow")
        self.assertNotIn("起诉", alerts[0]["matched_terms"])

    def test_entity_being_sued_stays_orange(self):
        self.assertEqual(
            services._hot_alert_level(["起诉"], title="田曦薇被起诉", entity_name="田曦薇"),
            "orange",
        )

    def test_archived_level_overrides_keyword_estimate(self):
        self.assertEqual(services._resolved_hot_alert_level("orange", "yellow", "yellow"), "yellow")
        self.assertEqual(services._resolved_hot_alert_level("orange", None, "yellow"), "yellow")
        self.assertEqual(services._resolved_hot_alert_level("orange", None, None), "orange")
        # 队列待处理期间不采用规则预判等级，避免提示卡片提前消失。
        self.assertEqual(
            services._resolved_hot_alert_level("orange", "blue", "blue", event_pending=True),
            "orange",
        )
        self.assertEqual(services._resolved_hot_alert_level("orange", "blue", "blue"), "blue")

    def test_batch_entry_supports_aliases(self):
        name, aliases = services._parse_batch_entry("张昊唯 | 本名,Zhang Haowei")
        self.assertEqual(name, "张昊唯")
        self.assertEqual(aliases, ["本名", "Zhang Haowei"])


class HotRecognitionTest(unittest.TestCase):
    def test_recognizes_entity_for_hot_collect_button(self):
        items = [
            {"title": "孙颖莎回应夺冠争议", "source": "微博热搜", "url": "https://example.com/a"},
            {"title": "女童住院遭猥亵母亲将追究医院责任", "source": "微博热搜"},
        ]
        items_out = services.recognize_hot_entities(items)
        self.assertEqual(len(items_out), 1)
        self.assertEqual(items_out[0]["entity"], "孙颖莎")
        self.assertEqual(items_out[0]["title"], "孙颖莎回应夺冠争议")

    def test_rejects_title_fragments_for_hot_collect(self):
        items = [
            {"title": "“六张网”蓝图变为实景图"},
            {"title": "多家车企宣布智驾要收费"},
            {"title": "外交部回应中国公民在纽约遇袭身亡"},
            {"title": "女童住院遭猥亵母亲将追究医院责任"},
        ]
        self.assertEqual(services.recognize_hot_entities(items), [])

    def test_recognizes_foreign_sports_name(self):
        items = [{"title": "内马尔被曝再次受伤"}]
        items_out = services.recognize_hot_entities(items)
        self.assertEqual(len(items_out), 1)
        self.assertEqual(items_out[0]["entity"], "内马尔")

    def test_extracts_person_from_descriptive_title(self):
        result = services.extract_entity_from_title("短剧顶流刘念事件")
        self.assertEqual(result["entity"], "刘念")
        items = [{"title": "短剧顶流刘念事件"}]
        items_out = services.recognize_hot_entities(items)
        self.assertEqual(items_out[0]["entity"], "刘念")

    def test_rejects_place_like_entity(self):
        items = [{"title": "央视曝光小区暗藏41家“幽灵药房”"}]
        self.assertEqual(services.recognize_hot_entities(items), [])
        self.assertEqual(services.detect_hot_negative_items(
            [{"title": "幽灵药房被曝卖假药"}]
        ), [])


class HotAlertArchiveTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.patch = mock.patch.object(db_module, "DB_PATH", self.db_path)
        self.patch.start()
        init_db()

    def tearDown(self):
        self.patch.stop()
        self.temp_dir.cleanup()

    def _insert_alert(self):
        with db() as conn:
            cur = conn.execute(
                """INSERT INTO hot_alerts
                (scan_id, source, source_key, title, url, entity_name, category,
                 level, matched_terms, status, created_at, updated_at)
                VALUES ('scan-1','微博热搜','weibo','张昊唯被曝出轨，工作室回应',
                'https://example.com/1','张昊唯','celebrity','orange','[]','pending',?,?)""",
                (now_iso(), now_iso()),
            )
            return int(cur.lastrowid)

    async def test_archive_creates_entity_and_matches_event(self):
        alert_id = self._insert_alert()

        async def fake_collect(**kwargs):
            entity = services.get_entity_by_name(kwargs["name"])
            return {
                "id": entity["id"],
                "events": [
                    {
                        "id": 77,
                        "title": "张昊唯被曝出轨，工作室回应",
                        "documents": [{"title": "张昊唯被曝出轨"}],
                    }
                ],
            }

        with mock.patch.object(services, "collect_entity", side_effect=fake_collect):
            result = await services.archive_hot_alert(alert_id)

        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "archived")
        self.assertEqual(result["eventId"], 77)
        entity = services.get_entity_by_name("张昊唯")
        self.assertIsNotNone(entity)
        items = services.list_hot_alerts(10)
        self.assertEqual(items[0]["status"], "archived")
        self.assertEqual(items[0]["entityId"], entity["id"])
        self.assertEqual(items[0]["eventId"], 77)

    async def test_archive_keeps_alert_when_collection_fails(self):
        alert_id = self._insert_alert()

        async def boom(**kwargs):
            raise RuntimeError("network down")

        with mock.patch.object(services, "collect_entity", side_effect=boom):
            result = await services.archive_hot_alert(alert_id)

        self.assertIsNone(result)
        item = services.list_hot_alerts(10)[0]
        self.assertEqual(item["status"], "failed")
        self.assertIn("network down", item["error"])

    async def test_archive_creates_event_when_history_not_matched(self):
        alert_id = self._insert_alert()

        async def fake_collect(**kwargs):
            entity = services.get_entity_by_name(kwargs["name"])
            return {
                "id": entity["id"],
                "events": [{"id": 88, "title": "完全无关的旧事件", "documents": []}],
            }

        with mock.patch.object(services, "collect_entity", side_effect=fake_collect):
            result = await services.archive_hot_alert(alert_id)

        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "archived")
        self.assertIsNotNone(result["eventId"])
        item = services.list_hot_alerts(10)[0]
        self.assertEqual(item["status"], "archived")
        detail = services.get_entity_detail(item["entityId"])
        matched = next(e for e in detail["events"] if e["id"] == item["eventId"])
        self.assertIn("张昊唯", matched["title"])

    async def test_scan_hot_records_negative_alert(self):
        fake_result = {
            "fetched_at": now_iso(),
            "items": [{
                "source": "微博热搜", "source_key": "weibo", "board": "热搜",
                "rank": 1, "title": "张昊唯被曝出轨，工作室回应",
                "url": "https://example.com/1", "hot_score": "100000",
            }],
            "errors": [],
        }
        with mock.patch.object(services.scrapers, "scan_hot_boards", new=mock.AsyncMock(return_value=fake_result)), \
             mock.patch.object(services.config, "HOT_ALERT_AUTO_COLLECT", False):
            result = await services.scan_hot(source_keys=["weibo"], trigger="manual")
        alerts = services.list_hot_alerts(10)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["entityName"], "张昊唯")
        self.assertEqual(alerts[0]["status"], "pending")
        self.assertTrue(result["alerts"])

    async def test_scan_hot_uses_ai_entity_validation(self):
        fake_result = {
            "fetched_at": now_iso(),
            "items": [
                {
                    "source": "微博热搜", "source_key": "weibo", "board": "热搜",
                    "rank": 1, "title": "张昊唯被曝出轨，工作室回应",
                    "url": "https://example.com/1", "hot_score": "100000",
                },
                {
                    "source": "微博热搜", "source_key": "weibo", "board": "热搜",
                    "rank": 2, "title": "李华被曝住院治疗",
                    "url": "https://example.com/2", "hot_score": "90000",
                },
            ],
            "errors": [],
        }
        ai_result = {
            "status": "ok",
            "items": [
                {"entity": "张昊唯", "valid": True, "reason": "艺人"},
                {"entity": "李华", "valid": False, "reason": "新闻当事人泛称"},
            ],
        }
        with mock.patch.object(
                services.scrapers, "scan_hot_boards",
                new=mock.AsyncMock(return_value=fake_result)), \
             mock.patch.object(
                services.ai, "validate_hot_entities",
                new=mock.AsyncMock(return_value=ai_result)), \
             mock.patch.object(services.config, "AI_MODE", "api"), \
             mock.patch.object(services.config, "AI_ENABLED", True), \
             mock.patch.object(services.config, "HOT_ALERT_AUTO_COLLECT", False):
            result = await services.scan_hot(source_keys=["weibo"], trigger="manual")
        alerts = services.list_hot_alerts(10)
        self.assertEqual([a["entityName"] for a in alerts], ["张昊唯"])
        self.assertEqual(result["alerts"][0]["entityName"], "张昊唯")


    def test_delete_event_removes_it_from_entity_archive(self):
        now = now_iso()
        with db() as conn:
            entity_id = int(conn.execute(
                """INSERT INTO entities(name, category, status, overall_level,
                created_at, updated_at) VALUES ('孙颖莎','celebrity','active','yellow',?,?)""",
                (now, now),
            ).lastrowid)
            event_id = int(conn.execute(
                """INSERT INTO events(entity_id, fingerprint, title, first_seen_at,
                last_seen_at, level, level_score, level_basis, eval_status,
                rule_version, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    entity_id, "fp-del", "孙颖莎争议判罚", now, now, "yellow", 39,
                    "[]", "effective", "3.0.0", now, now,
                ),
            ).lastrowid)
        detail = services.delete_event(event_id)
        self.assertEqual([e["id"] for e in detail["events"]], [])
        self.assertEqual(detail["event_count"], 0)
        with db() as conn:
            self.assertIsNone(conn.execute("SELECT id FROM events WHERE id=?", (event_id,)).fetchone())
            entity = conn.execute("SELECT event_count FROM entities WHERE id=?", (entity_id,)).fetchone()
        self.assertEqual(entity["event_count"], 0)


class HotAlertVisibilityTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.patch = mock.patch.object(db_module, "DB_PATH", self.db_path)
        self.patch.start()
        init_db()

    def tearDown(self):
        self.patch.stop()
        self.temp_dir.cleanup()

    def test_hides_blue_and_off_board_alerts(self):
        now = now_iso()
        with db() as conn:
            conn.execute(
                """INSERT INTO hot_items
                (scan_id, source, board, rank, title, url, hot_score, raw_json, fetched_at)
                VALUES ('s1','微博热搜','热搜',1,'张昊唯被曝出轨，工作室回应',
                'https://example.com/1','','{}',?)""",
                (now,),
            )
            conn.execute(
                """INSERT INTO hot_items
                (scan_id, source, board, rank, title, url, hot_score, raw_json, fetched_at)
                VALUES ('s1','微博热搜','热搜',2,'李某某被曝偷税',
                'https://example.com/2','','{}',?)""",
                (now,),
            )
            entity_id = int(conn.execute(
                """INSERT INTO entities(name, category, status, overall_level,
                created_at, updated_at) VALUES ('张昊唯','celebrity','active','blue',?,?)""",
                (now, now),
            ).lastrowid)
            conn.execute(
                """INSERT INTO hot_alerts
                (scan_id, source, source_key, title, url, entity_name, category,
                 level, matched_terms, status, entity_id, created_at, updated_at)
                VALUES ('s1','微博热搜','weibo','张昊唯被曝出轨，工作室回应',
                'https://example.com/1','张昊唯','celebrity','yellow','[]','archived',?,?,?)""",
                (entity_id, now, now),
            )
            conn.execute(
                """INSERT INTO hot_alerts
                (scan_id, source, source_key, title, url, entity_name, category,
                 level, matched_terms, status, created_at, updated_at)
                VALUES ('s1','微博热搜','weibo','李某某被曝偷税','https://example.com/2',
                '李某某','celebrity','orange','[]','pending',?,?)""",
                (now, now),
            )
            conn.execute(
                """INSERT INTO hot_alerts
                (scan_id, source, source_key, title, url, entity_name, category,
                 level, matched_terms, status, created_at, updated_at)
                VALUES ('s0','微博热搜','weibo','王某被曝出轨（已下榜）','https://example.com/3',
                '王某','celebrity','orange','[]','pending',?,?)""",
                (now, now),
            )
        visible = services.list_hot_alerts(20, visible_only=True)
        self.assertEqual(len(visible), 1)
        self.assertEqual(visible[0]["entityName"], "李某某")
        self.assertEqual(len(services.list_hot_alerts(20)), 3)


class AdjudicateArchiveTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.patch = mock.patch.object(db_module, "DB_PATH", self.db_path)
        self.patch.start()
        init_db()

    def tearDown(self):
        self.patch.stop()
        self.temp_dir.cleanup()

    def test_adjudicate_pending_event_sets_effective_and_archived_at(self):
        now = now_iso()
        with db() as conn:
            entity_id = int(conn.execute(
                """INSERT INTO entities(name, category, status, overall_level,
                created_at, updated_at) VALUES ('张昊唯','celebrity','active','orange',?,?)""",
                (now, now),
            ).lastrowid)
            event_id = int(conn.execute(
                """INSERT INTO events(entity_id, fingerprint, title, first_seen_at,
                last_seen_at, level, level_score, level_basis, eval_status,
                basis_due_at, rule_version, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    entity_id, "fp-1", "张昊唯被曝出轨", now, now, "orange", 55,
                    "[]", "pending_review", now, "3.0.0", now, now,
                ),
            ).lastrowid)
        detail = services.adjudicate_event(
            event_id,
            "orange",
            reason="已核实官方通报，确认橙色并归档",
            basis={
                "type": "official_statement",
                "title": "官方通报",
                "source": "官方",
                "url": "",
                "date": "",
                "verified": True,
            },
        )
        event = next(item for item in detail["events"] if item["id"] == event_id)
        self.assertEqual(event["eval_status"], "effective")
        self.assertTrue(event["archived_at"])
        self.assertEqual(len(event["level_basis"]), 1)
        self.assertEqual(event["level_basis"][0]["title"], "官方通报")


if __name__ == "__main__":
    unittest.main()
