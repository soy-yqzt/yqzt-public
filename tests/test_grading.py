"""V3 定级引擎回归测试。

运行：cd /workspace/yqzt && python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import unittest
from datetime import date

from app import grading, textutil


def basis(
    type_: str = "penalty",
    *,
    id_: str = "b1",
    title: str = "税务部门通报",
    source: str = "国家税务总局",
    url: str = "https://example.com/b1",
    date: str = "2026-01-01",
) -> dict:
    return {
        "id": id_,
        "type": type_,
        "title": title,
        "source": source,
        "url": url,
        "date": date,
        "verified": True,
    }


def facts(**kwargs) -> dict:
    base = {
        "A": [],
        "B": [],
        "C": [],
        "D": [],
        "flags": {},
        "level_basis": [],
        "red_flags": [],
    }
    base.update(kwargs)
    return base


class SubjectRoleTest(unittest.TestCase):
    def test_related_party(self) -> None:
        role, _ = textutil.entity_subject_role(
            "林更新前女友王柳雯吸毒被抓，警方公示拘留十日", "林更新"
        )
        self.assertEqual(role, "related")

    def test_entity_response_is_not_related_party(self) -> None:
        role, _ = textutil.entity_subject_role(
            "林更新回应前女友吸毒被抓：已分手多年", "林更新"
        )
        self.assertEqual(role, "self")

    def test_infringement_victim(self) -> None:
        role, _ = textutil.entity_subject_role(
            "侵权王鹤棣品牌一审被判赔7000元", "王鹤棣"
        )
        self.assertEqual(role, "victim")

    def test_own_studio_is_self_but_family_company_is_related(self) -> None:
        self.assertEqual(
            textutil.entity_subject_role("王鹤棣工作室偷税被罚", "王鹤棣")[0], "self"
        )
        self.assertEqual(
            textutil.entity_subject_role("周震南父亲公司未履行行政处罚被强执", "周震南")[0],
            "related",
        )

    def test_multi_entity_title_shift(self) -> None:
        role, _ = textutil.entity_subject_role(
            "白敬亭偷税?吴磊恋情?丁程鑫合作 这段视频真正夸的是丁程鑫，其他人是剪辑拼接",
            "白敬亭",
        )
        self.assertEqual(role, "third_party")

    def test_civil_judgment_is_not_conviction(self) -> None:
        self.assertFalse(textutil._has_conviction("侵权案一审被判赔7000元并道歉"))
        self.assertTrue(textutil._has_conviction("因故意伤害罪被判处有期徒刑三年"))


class ThresholdTest(unittest.TestCase):
    def test_red_threshold(self) -> None:
        result = grading.evaluate_level(
            {}, facts(A=[{"code": "A2", "score": 30}], B=[{"code": "B2", "score": 27}],
                      C=[{"code": "C1", "score": 17}])
        )
        self.assertEqual(result["level"], "red")
        self.assertGreaterEqual(result["levelScore"], 70)

    def test_orange_threshold(self) -> None:
        result = grading.evaluate_level(
            {}, facts(A=[{"code": "A2", "score": 30}], B=[{"code": "B3", "score": 12}],
                      C=[{"code": "C4", "score": 2}])
        )
        self.assertEqual(result["level"], "orange")

    def test_yellow_threshold(self) -> None:
        result = grading.evaluate_level(
            {}, facts(A=[{"code": "A5", "score": 9}], B=[{"code": "B4", "score": 8}],
                      C=[{"code": "C3", "score": 7}])
        )
        self.assertEqual(result["level"], "yellow")

    def test_blue_threshold(self) -> None:
        result = grading.evaluate_level({}, facts(A=[{"code": "A6", "score": 2}]))
        self.assertEqual(result["level"], "blue")


class RedFlagTest(unittest.TestCase):
    def test_administrative_penalty_maps_to_orange(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                A=[{"code": "A2", "score": 30}],
                flags={"hasDomesticAdministrativePenalty": True},
                level_basis=[basis("penalty")],
                red_flags=[{"code": "R2", "evidence_ids": ["b1"]}],
            ),
        )
        self.assertEqual(result["level"], "orange")
        self.assertEqual(result["levelScore"], 42)
        self.assertIsNone(result["redFlag"])
        self.assertFalse(result["tainted"])

    def test_drug_case_remains_red(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                A=[{"code": "A1", "score": 30}],
                flags={"hasDomesticAdministrativePenalty": True},
                level_basis=[basis("penalty")],
                red_flags=[{"code": "R2", "evidence_ids": ["b1"]}],
                risk_signals={"drug_confirmed": True},
            ),
        )
        self.assertEqual(result["level"], "red")
        self.assertEqual(result["levelScore"], 100)
        self.assertTrue(result["tainted"])

    def test_red_flag_without_evidence_dropped(self) -> None:
        result = grading.evaluate_level(
            {}, facts(red_flags=[{"code": "R2", "evidence_ids": []}])
        )
        self.assertEqual(result["level"], "blue")
        self.assertIsNone(result["redFlag"])

    def test_red_flag_with_evidence_but_no_basis_pending(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                red_flags=[{"code": "R1", "evidence_ids": ["b1"]}],
                flags={"hasDomesticCriminalJudgment": True},
                risk_signals={"conviction": True},
            ),
        )
        self.assertEqual(result["level"], "red")
        self.assertEqual(result["evalStatus"], "pending_review")

    def test_civil_judgment_never_r1(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                red_flags=[{"code": "R1", "evidence_ids": ["b1"]}],
                level_basis=[basis("judgment", title="侵权案一审判决赔偿7000元")],
            ),
        )
        self.assertNotEqual(result["level"], "red")
        self.assertIsNone(result["redFlag"])

    def test_related_party_penalty_not_entity_taint(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                A=[{"code": "A2", "score": 30}],
                red_flags=[{"code": "R2", "evidence_ids": ["b1"], "reason": "吸毒行政拘留"}],
                flags={"hasDomesticAdministrativePenalty": True},
                level_basis=[basis("penalty", title="林更新前女友吸毒被行政拘留")],
                risk_signals={"drug_confirmed": True},
                subject_role="related",
            ),
        )
        self.assertNotEqual(result["level"], "red")
        self.assertFalse(result["tainted"])

    def test_plaintiff_cannot_be_red(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                A=[{"code": "A2", "score": 30}],
                red_flags=[{"code": "R1", "evidence_ids": ["b1"]}],
                level_basis=[basis("judgment", title="侵权王鹤棣品牌一审被判赔7000元")],
                subject_role="victim",
            ),
        )
        self.assertNotEqual(result["level"], "red")
        self.assertFalse(result["tainted"])


class FloorTest(unittest.TestCase):
    def test_serious_allegation_floor(self) -> None:
        result = grading.evaluate_level(
            {}, facts(A=[{"code": "A6", "score": 2}], flags={"seriousAllegation": True})
        )
        self.assertEqual(result["levelScore"], 42)
        self.assertEqual(result["level"], "orange")

    def test_cleared_skips_floor(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                A=[{"code": "A7", "score": 0}],
                D=[{"code": "cleared", "score": -10}],
                flags={"officialAction": True, "seriousAllegation": True},
                cleared=True,
                cleared_basis=[basis("court_win", title="法院判决胜诉")],
            ),
        )
        self.assertTrue(result["cleared"])
        self.assertEqual(result["level"], "blue")


class TaintedTest(unittest.TestCase):
    def test_tainted_independent_of_level(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                A=[{"code": "A6", "score": 2}],
                flags={"hasDomesticAdministrativePenalty": True},
            ),
        )
        self.assertEqual(result["level"], "blue")
        self.assertTrue(result["tainted"])

    def test_global_scope_has_no_overseas_discount(self) -> None:
        result = grading.evaluate_level(
            {"market_scope": "global"},
            facts(
                A=[{"code": "A2", "score": 25}],
                B=[{"code": "B2", "score": 17}],
                market_scope="global",
            ),
        )
        d_codes = [x["code"] for x in result["scoreBreakdown"]["D"]]
        self.assertNotIn("overseas", d_codes)

    def test_overseas_penalty_not_red_or_tainted(self) -> None:
        from app.textutil import build_heuristic_facts

        docs = [{
            "title": "巴西法院判处内马尔罚款",
            "snippet": "巴西法院作出判决并处罚金。",
            "url": "https://www.espn.com/example",
            "source": "ESPN",
            "published_at": "2026-01-01",
        }]
        result = build_heuristic_facts({"name": "内马尔", "market_scope": "global"}, docs)
        codes = [x["code"] for x in result["red_flags"]]
        self.assertNotIn("R1", codes)
        self.assertNotIn("R2", codes)
        self.assertFalse(result["flags"]["hasDomesticCriminalJudgment"])
        self.assertFalse(result["flags"]["hasDomesticAdministrativePenalty"])
        self.assertFalse(result["tainted_candidate"])

    def test_domestic_portal_reporting_foreign_court_is_not_domestic_red(self) -> None:
        from app.textutil import build_heuristic_facts

        docs = [{
            "title": "巴西法院判处内马尔罚款",
            "snippet": "巴西法院作出判决并处罚金。",
            "url": "https://news.sina.com.cn/sports/example",
            "source": "新浪",
            "published_at": "2026-01-01",
        }]
        result = build_heuristic_facts({"name": "内马尔", "market_scope": "global"}, docs)
        codes = [x["code"] for x in result["red_flags"]]
        self.assertNotIn("R1", codes)
        self.assertNotIn("R2", codes)
        self.assertFalse(result["tainted_candidate"])

    def test_cleared_not_tainted(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                A=[{"code": "A7", "score": 0}],
                flags={"hasDomesticAdministrativePenalty": True},
                cleared=True,
                cleared_basis=[basis("court_win", title="不予立案")],
            ),
        )
        self.assertFalse(result["tainted"])


class VetoPolicyTest(unittest.TestCase):
    """嫖娼/税务/政治价值观/辱华保留一票否决。"""

    def test_confirmed_tax_is_veto_red(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                A=[{"code": "A2", "score": 30}],
                level_basis=[basis("penalty", title="税务部门通报偷逃税并处罚款")],
                flags={"hasDomesticAdministrativePenalty": True},
                risk_signals={"tax": True, "tax_confirmed": True},
            ),
        )
        self.assertEqual(result["level"], "red")
        self.assertEqual(result["redFlag"], "R2")
        self.assertTrue(result["tainted"])

    def test_overseas_tax_is_not_veto_red(self) -> None:
        result = grading.evaluate_level(
            {"market_scope": "global"},
            facts(
                A=[{"code": "A2", "desc": "西班牙偷税案被判21个月（境外司法，非境内处罚）", "score": 20}],
                level_basis=[basis("media", title="梅西偷税案被判21个月监禁")],
                risk_signals={"tax": True, "tax_confirmed": True},
            ),
        )
        self.assertEqual(result["level"], "orange")
        self.assertIsNone(result["redFlag"])
        self.assertFalse(result["tainted"])

    def test_confirmed_prostitution_is_veto_red(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                A=[{"code": "A2", "score": 30}],
                level_basis=[basis("penalty", title="警方通报嫖娼并行政拘留")],
                risk_signals={"prostitution": True, "prostitution_confirmed": True},
            ),
        )
        self.assertEqual(result["level"], "red")
        self.assertEqual(result["redFlag"], "R2")
        self.assertTrue(result["tainted"])

    def test_confirmed_political_is_veto_red(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                A=[{"code": "A0", "score": 38}],
                level_basis=[basis("official_statement", title="官媒点名靖国神社不当行为")],
                risk_signals={"political": True, "political_confirmed": True},
            ),
        )
        self.assertEqual(result["level"], "red")
        self.assertEqual(result["redFlag"], "R3")
        self.assertTrue(result["tainted"])

    def test_unconfirmed_tax_allegation_stays_orange(self) -> None:
        result = grading.evaluate_level(
            {},
            facts(
                A=[{"code": "A2", "score": 30}],
                level_basis=[basis("penalty", title="网传某艺人涉嫌偷税")],
                flags={"hasDomesticAdministrativePenalty": True},
                risk_signals={"tax": True, "tax_confirmed": False},
            ),
        )
        self.assertEqual(result["level"], "orange")
        self.assertFalse(result["tainted"])


class AggregateTest(unittest.TestCase):
    def test_entity_takes_highest_event(self) -> None:
        events = [
            {"level": "blue", "level_score": 0, "eval_status": "effective"},
            {
                "level": "red",
                "level_score": 100,
                "red_flag": "R2",
                "tainted": True,
                "tainted_basis": "税务处罚",
                "eval_status": "effective",
                "level_basis": [basis()],
                "evidence_at": "2026-01-01",
            },
            {"level": "orange", "level_score": 42, "eval_status": "effective"},
        ]
        result = grading.aggregate_entity(events)
        self.assertEqual(result["level"], "red")
        self.assertEqual(result["levelScore"], 100)
        self.assertEqual(result["redFlag"], "R2")
        self.assertTrue(result["tainted"])
        self.assertEqual(len(result["levelBasis"]), 1)

    def test_pending_propagates(self) -> None:
        events = [
            {"level": "orange", "level_score": 42, "eval_status": "pending_review"},
        ]
        result = grading.aggregate_entity(events)
        self.assertEqual(result["evalStatus"], "pending_review")


class RuleExtractionTest(unittest.TestCase):
    def test_r2_tax_penalty(self) -> None:
        from app.textutil import build_heuristic_facts

        docs = [{
            "title": "税务部门依法查处范冰冰偷逃税问题",
            "snippet": "国家税务总局依法作出行政处罚，追缴税款并处罚款。",
            "url": "https://www.chinatax.gov.cn/example.html",
            "source": "国家税务总局",
            "published_at": "2018-10-03",
        }]
        result = build_heuristic_facts({"name": "范冰冰", "market_scope": "domestic"}, docs)
        codes = [x["code"] for x in result["red_flags"]]
        self.assertIn("R2", codes)

    def test_r1_not_triggered_by_legal_phrase(self) -> None:
        from app.textutil import build_heuristic_facts

        docs = [{
            "title": "范冰冰案罪刑法定原则解读",
            "snippet": "法院在判决书中阐述了罪刑法定原则，未认定新的罪名。",
            "url": "https://example.com/legal.html",
            "source": "法治日报",
            "published_at": "2026-01-01",
        }]
        result = build_heuristic_facts({"name": "范冰冰", "market_scope": "domestic"}, docs)
        codes = [x["code"] for x in result["red_flags"]]
        self.assertNotIn("R1", codes)

    def test_court_win_with_judgment_word_is_cleared(self) -> None:
        from app.textutil import build_heuristic_facts

        docs = [{
            "title": "王力宏胜诉了！法院判决还他清白|谣言|造谣",
            "snippet": "法院认定相关指控系捏造，王力宏名誉权案胜诉。",
            "url": "https://example.com/win.html",
            "source": "新浪新闻",
            "published_at": "2026-01-01",
        }]
        result = build_heuristic_facts({"name": "王力宏", "market_scope": "domestic"}, docs)
        a_codes = [x["code"] for x in result["A"]]
        self.assertIn("A7", a_codes)
        self.assertNotIn("A2", a_codes)

    def test_penalty_title_still_penalized(self) -> None:
        from app.textutil import build_heuristic_facts

        docs = [{
            "title": "范冰冰偷逃税被处罚，税务部门追缴税款",
            "snippet": "税务部门依法作出行政处罚并处罚款。",
            "url": "https://example.com/penalty.html",
            "source": "国家税务总局",
            "published_at": "2018-10-03",
        }]
        result = build_heuristic_facts({"name": "范冰冰", "market_scope": "domestic"}, docs)
        a_codes = [x["code"] for x in result["A"]]
        self.assertIn("A2", a_codes)


    def test_unrelated_snippet_does_not_trigger_red_flag(self) -> None:
        from app.textutil import build_heuristic_facts

        docs = [{
            "title": "国家体育总局仅暂停5个月，孙颖莎发“四不”断应援财路",
            "snippet": "10月10日，石景山警方通报：三人行政拘留，其余17人批评教育。",
            "url": "https://yule.sohu.com/example.html",
            "source": "搜狗",
            "published_at": "2026-10-21",
        }]
        result = build_heuristic_facts({"name": "孙颖莎", "market_scope": "domestic"}, docs)
        self.assertEqual(result["red_flags"], [])
        a_codes = [x["code"] for x in result["A"]]
        self.assertNotIn("A2", a_codes)


class CooperationPolicyRegressionTest(unittest.TestCase):
    """核查表口径下的误判回归：体育判罚、胜诉、未结案、翻案、第三人处罚。"""

    @staticmethod
    def _level(name: str, docs: list[dict]) -> tuple[dict, dict]:
        from app.textutil import build_heuristic_facts

        result = build_heuristic_facts({"name": name, "market_scope": "domestic"}, docs)
        return result, grading.evaluate_level({"name": name, "market_scope": "domestic"}, result)

    def test_sports_yellow_card_is_not_criminal(self) -> None:
        facts_, result = self._level("孙颖莎", [{
            "title": "孙颖莎被判罚黄牌 判罚争议再起",
            "snippet": "裁判判罚缺乏依据，孙颖莎并未明显拖延行为。",
            "url": "https://sports.example.com/1",
            "source": "中华网",
            "published_at": "2026-02-25",
        }])
        self.assertNotEqual(result["level"], "red")
        self.assertNotIn("R1", [x["code"] for x in facts_["red_flags"]])

    def test_sexual_harassment_victory_is_blue(self) -> None:
        _, result = self._level("泰勒·斯威夫特", [{
            "title": "泰勒·斯威夫特性骚扰案判定胜诉获1美元赔偿",
            "snippet": "陪审团裁定泰勒胜诉，获象征性赔偿。",
            "url": "https://ent.example.com/2",
            "source": "界面新闻",
            "published_at": "2026-11-09",
        }])
        self.assertEqual(result["level"], "blue")

    def test_drug_investigation_is_yellow_not_red(self) -> None:
        _, result = self._level("权志龙", [{
            "title": "权志龙涉嫌吸毒，被韩国警方立案调查",
            "snippet": "警方以违反毒品类管理相关法律的嫌疑进行不拘留立案。",
            "url": "https://news.example.com/3",
            "source": "腾讯新闻",
            "published_at": "2023-10-26",
        }])
        self.assertEqual(result["level"], "yellow")

    def test_overturned_conviction_is_blue(self) -> None:
        _, result = self._level("Bill Cosby", [{
            "title": "性侵定罪被撤销，宾州最高法院推翻定罪并释放",
            "snippet": "宾州最高法院推翻原判，当事人获释。",
            "url": "https://court.example.com/4",
            "source": "公开报道",
            "published_at": "2021-06-30",
        }])
        self.assertEqual(result["level"], "blue")

    def test_third_party_penalty_not_upgraded(self) -> None:
        _, result = self._level("谷爱凌", [{
            "title": "3人高价倒卖冰墩墩被北京警方处罚",
            "snippet": "冬奥期间三人因倒卖吉祥物被警方依法处罚。",
            "url": "https://news.example.com/5",
            "source": "凤凰网",
            "published_at": "2022-02-08",
        }])
        self.assertNotIn(result["level"], {"red", "orange"})


class PlatformRuleTest(unittest.TestCase):
    """平台在线情况对实体定级的调整。"""

    @staticmethod
    def platform(key: str, status: str, matched: int = 0) -> dict:
        return {"platform": key, "status": status, "matched_count": matched}

    def test_cctv_anomaly_raises_to_orange(self) -> None:
        rows = [
            self.platform("cctv", "VERIFIED_NONE", 0),
            self.platform("bilibili", "VERIFIED_AVAILABLE", 45),
            self.platform("iqiyi", "RELATED_ONLY", 17),
            self.platform("mgtv", "VERIFIED_AVAILABLE", 21),
        ]
        result = grading.aggregate_entity([], platform_rows=rows)
        self.assertEqual(result["level"], "orange")
        self.assertEqual(result["levelScore"], grading.THRESHOLDS["orange"])
        self.assertEqual(result["platformAdjustment"], "cctv_anomaly")

    def test_old_news_with_normal_platforms_downgrades_to_yellow(self) -> None:
        events = [{
            "level": "orange",
            "level_score": 52,
            "eval_status": "effective",
            "occurred_at": "2020-01-01",
            "facts": {"flags": {}, "A": [{"code": "A3", "score": 20}]},
        }]
        rows = [
            self.platform("cctv", "VERIFIED_AVAILABLE", 4),
            self.platform("bilibili", "VERIFIED_AVAILABLE", 39),
            self.platform("iqiyi", "RELATED_ONLY", 19),
            self.platform("mgtv", "VERIFIED_AVAILABLE", 18),
            self.platform("tencent", "RELATED_ONLY", 30),
        ]
        result = grading.aggregate_entity(events, platform_rows=rows)
        self.assertEqual(result["level"], "yellow")
        self.assertLess(result["levelScore"], grading.THRESHOLDS["orange"])
        self.assertEqual(result["platformAdjustment"], "old_news_platform_normal")

    def test_recent_news_keeps_orange(self) -> None:
        events = [{
            "level": "orange",
            "level_score": 52,
            "eval_status": "effective",
            "occurred_at": date.today().isoformat(),
            "facts": {"flags": {}, "A": [{"code": "A3", "score": 20}]},
        }]
        rows = [
            self.platform("cctv", "VERIFIED_AVAILABLE", 4),
            self.platform("bilibili", "VERIFIED_AVAILABLE", 39),
            self.platform("iqiyi", "RELATED_ONLY", 19),
            self.platform("mgtv", "VERIFIED_AVAILABLE", 18),
        ]
        result = grading.aggregate_entity(events, platform_rows=rows)
        self.assertEqual(result["level"], "orange")
        self.assertNotIn("platformAdjustment", result)


class NoNegativeFactsTest(unittest.TestCase):
    """AI 判定无负面事实时，不得由文本信号/热度/保底推出橙色。"""

    def test_no_facts_with_tax_basis_does_not_floor(self) -> None:
        result = grading.evaluate_level(
            {"name": "肖战", "market_scope": "domestic"},
            facts(
                A=[],
                B=[],
                C=[],
                level_basis=[basis(title="肖战被实名举报税务问题")],
                flags={"nationalHeat": True, "seriousAllegation": True},
            ),
        )
        self.assertEqual(result["level"], "blue")
        self.assertEqual(result["levelScore"], 0)
        self.assertTrue(result["scoreBreakdown"].get("noNegativeFacts"))
        self.assertEqual(result["scoreBreakdown"]["floors"], [])
        self.assertEqual(result["scoreBreakdown"]["rawTotal"], 0)

    def test_a7_only_is_not_negative(self) -> None:
        result = grading.evaluate_level(
            {"name": "张三"},
            facts(
                A=[{"code": "A7", "desc": "指控已证伪", "score": 0, "evidence": ["b1"]}],
                flags={"nationalHeat": True, "unclarifiedRumor": True},
                level_basis=[basis(title="澄清说明", type_="official_clear")],
            ),
        )
        self.assertEqual(result["level"], "blue")
        self.assertEqual(result["levelScore"], 0)

    def test_floor_still_applies_to_negative_facts(self) -> None:
        result = grading.evaluate_level(
            {"name": "李四"},
            facts(
                A=[{"code": "A6", "desc": "一般争议", "score": 2, "evidence": ["b1"]}],
                flags={"seriousAllegation": True},
                level_basis=[basis(title="媒体质疑", type_="media")],
            ),
        )
        self.assertEqual(result["levelScore"], 42)
        self.assertEqual(result["scoreBreakdown"]["floors"], ["seriousAllegation"])

    def test_unconfirmed_allegation_policy_is_explained(self) -> None:
        result = grading.evaluate_level(
            {"name": "肖战"},
            facts(
                A=[{"code": "A4", "desc": "网传被举报偷税", "score": 12, "evidence": ["b1"]}],
                flags={"seriousAllegation": True, "unclarifiedRumor": True},
                level_basis=[basis(title="肖战被实名举报税务问题", type_="media")],
            ),
        )
        self.assertEqual(result["level"], "orange")
        self.assertEqual(result["levelScore"], 42)
        breakdown = result["scoreBreakdown"]
        self.assertEqual(breakdown["policyOrigin"], "COOPERATION_TABLE")
        self.assertIn("tax", breakdown["policySignals"])
        # 政策层抬到 42 时必须展示保底来源，避免“无保底项却 42 分”。
        self.assertEqual(breakdown["floors"], ["policy:COOPERATION_TABLE"])
        self.assertEqual(breakdown["rawTotal"], 12)
        self.assertEqual(breakdown["subScores"]["A"], 12)

    def test_policy_result_exposes_raw_scores_and_signals(self) -> None:
        result = grading.evaluate_level(
            {"name": "王五"},
            facts(
                A=[{"code": "A4", "desc": "虚假宣传", "score": 12, "evidence": ["b1"]}],
                level_basis=[basis(title="王五虚假宣传被行政处罚")],
            ),
        )
        self.assertEqual(result["level"], "orange")
        breakdown = result["scoreBreakdown"]
        self.assertEqual(breakdown["policyOrigin"], "COOPERATION_TABLE")
        self.assertIn("business", breakdown["policySignals"])
        self.assertEqual(breakdown["subScores"]["A"], 12)
        self.assertEqual(breakdown["rawTotal"], 12)
        self.assertEqual(breakdown["finalScore"], grading.THRESHOLDS["orange"])


if __name__ == "__main__":
    unittest.main()
