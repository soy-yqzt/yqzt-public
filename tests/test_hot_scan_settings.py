"""抓取监测全局开关：数据库持久化、校验与调度跳过。"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import config, services
from app import db as db_module
from app.db import init_db


class HotScanSettingsTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(
            db_module, "DB_PATH", Path(self.temp_dir.name) / "test.db"
        )
        self.patch.start()
        init_db()

    def tearDown(self):
        self.patch.stop()
        self.temp_dir.cleanup()

    def test_defaults_are_enabled(self):
        settings = services.hot_scan_settings()
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["source"], "default")
        self.assertGreaterEqual(settings["autoArchiveLimit"], 1)

    def test_save_and_reload_settings(self):
        saved = services.save_hot_scan_settings(
            {"enabled": False, "autoArchive": False, "autoArchiveLimit": 3}
        )
        self.assertFalse(saved["enabled"])
        self.assertFalse(saved["autoArchive"])
        self.assertEqual(saved["autoArchiveLimit"], 3)
        self.assertEqual(saved["source"], "database")

        reloaded = services.hot_scan_settings()
        self.assertFalse(reloaded["enabled"])
        self.assertEqual(reloaded["autoArchiveLimit"], 3)

    def test_rejects_out_of_range_limit(self):
        with self.assertRaises(ValueError):
            services.save_hot_scan_settings({"autoArchiveLimit": 0})
        with self.assertRaises(ValueError):
            services.save_hot_scan_settings({"autoArchiveLimit": 21})

    def test_scheduled_scan_is_skipped_when_disabled(self):
        services.save_hot_scan_settings({"enabled": False})
        result = asyncio.run(services.run_due_hot_scans())
        self.assertEqual(result, {"triggered": [], "disabled": True})

    def test_scheduler_status_reports_source(self):
        with mock.patch.object(config, "HOT_SCHEDULER_ENABLED", False):
            status = services.hot_scheduler_status()
            self.assertEqual(status["scheduleSource"], "external")
            self.assertTrue(status["settings"]["enabled"])

        services.save_hot_scan_settings({"enabled": False})
        status = services.hot_scheduler_status()
        self.assertEqual(status["scheduleSource"], "disabled")
