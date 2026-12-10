import unittest
from unittest import mock

from app import scrapers


class _FakeResponse:
    status_code = 200

    def json(self):
        return {
            "total": 7321,
            "list": [
                {"DRETITLE": '美联社：<font color="red">梅西</font>确认首发'},
            ],
        }


class _FakeClient:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None


class _FakeIqiyiResponse:
    def json(self):
        return {
            "data": {
                "resultNum": 16471,
                "templates": [
                    {"template": 101, "albumInfo": {"title": "球王梅西"}},
                    {"template": 108, "albumInfo": {"title": "梅西采访回应续约"}},
                ],
            }
        }


class _FakeYoukuResponse:
    text = (
        "<html><script>window.__INITIAL_DATA__ = "
        '{"data":{"data":{"filter":{"tab":[{"title":"影视(22)"}]}}},'
        '"nodes":[{"videoId":"x","titleDTO":{"displayName":"梅西进球集锦"}}]};'
        " window.foo = 1;</script></html>"
    )


class PlatformProbeTest(unittest.IsolatedAsyncioTestCase):
    def test_alias_matching(self):
        terms = scrapers._entity_terms("梅西", ["Messi", "Lionel Messi"])
        titles = ["Messi 2026 世界杯", "无关综艺"]
        self.assertEqual(scrapers._matched_titles(titles, terms), ["Messi 2026 世界杯"])

    def test_long_sample_keeps_entity_name(self):
        text = "前" * 150 + "梅西" + "后" * 20
        sample = scrapers._sample_text(text, "梅西")
        self.assertIn("梅西", sample)
        self.assertLessEqual(len(sample), 130)

    async def test_cctv_uses_mobile_api_and_parses_dretitle(self):
        with mock.patch.object(scrapers, "_client", return_value=_FakeClient()), \
             mock.patch.object(
                 scrapers, "_get", new=mock.AsyncMock(return_value=_FakeResponse())
             ) as get_mock:
            result = await scrapers.platform_cctv_probe("梅西")

        self.assertIn("/m/if3g_search.php", get_mock.await_args.args[1])
        self.assertEqual(result["status"], "VERIFIED_AVAILABLE")
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["samples"], ["美联社：梅西确认首发"])

    async def test_iqiyi_album_template_counts_as_work(self):
        with mock.patch.object(scrapers, "_client", return_value=_FakeClient()), \
             mock.patch.object(
                 scrapers, "_get", new=mock.AsyncMock(return_value=_FakeIqiyiResponse())
             ):
            result = await scrapers.platform_iqiyi_probe("梅西")

        self.assertEqual(result["status"], "VERIFIED_AVAILABLE")
        self.assertEqual(result["matched"], 2)
        self.assertIn("首屏长视频作品 1 部", result["note"])
        self.assertIn("球王梅西", result["samples"])

    async def test_youku_parses_total_and_titles_from_initial_data(self):
        with mock.patch.object(scrapers, "_client", return_value=_FakeClient()), \
             mock.patch.object(
                 scrapers, "_get", new=mock.AsyncMock(return_value=_FakeYoukuResponse())
             ):
            result = await scrapers.platform_youku_probe("梅西")

        self.assertEqual(result["status"], "VERIFIED_AVAILABLE")
        self.assertEqual(result["total"], 22)
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["samples"], ["梅西进球集锦"])


if __name__ == "__main__":
    unittest.main()
