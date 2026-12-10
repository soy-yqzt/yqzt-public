"""风险画像来源与结论优先级回归。"""
from app import services


def test_search_redirect_url_is_not_usable():
    assert not services._usable_url("https://www.so.com/link?m=abc")
    assert not services._usable_url("https://www.sogou.com/link?url=abc")
    assert services._usable_url("https://www.chinatax.gov.cn/xxgk/notice.html")


def test_official_basis_wins_over_media_conclusion():
    entity = {"name": "测试人物", "overall_level": "red"}
    event = {
        "level": "red",
        "red_flag": "R2",
        "evidence_at": "2026-01-01",
        "facts": {
            "A": [{"code": "A2", "desc": "行政/地区司法处罚", "score": 30}],
            "B": [],
            "C": [],
            "D": [],
            "risk_signals": {"tax_confirmed": True},
            "cleared": False,
        },
        "level_basis": [
            {
                "type": "official_statement",
                "title": "税务部门通报测试人物偷逃税案件",
                "source": "国家税务总局",
                "url": "https://www.chinatax.gov.cn/xxgk/notice.html",
                "date": "2026-01-01",
            }
        ],
        "documents": [
            {
                "title": "媒体转述测试人物被处罚",
                "source": "今日头条",
                "url": "https://www.so.com/link?m=abc",
                "snippet": "媒体转述：测试人物被追缴税款并处罚款。",
                "is_primary": False,
            }
        ],
    }

    profile = services._build_risk_profile(entity, [event])

    assert profile["officialConclusion"]
    assert profile["sourceOrg"] == "国家税务总局"
    assert profile["sourceUrl"] == "https://www.chinatax.gov.cn/xxgk/notice.html"
