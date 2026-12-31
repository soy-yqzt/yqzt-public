"""规则修订：高风险标记开关、实体档案标签规则与耽美标签回归。"""
from fastapi.testclient import TestClient

from app import grading, rules, services
from app.main import app


def test_tainted_rules_can_be_disabled():
    facts = grading._normalize_facts({"flags": {"hasDomesticCriminalJudgment": True}})
    assert grading.judge_tainted(None, facts) is True
    original = dict(grading.TAINTED_RULES)
    try:
        grading.TAINTED_RULES["domesticCriminalJudgment"] = False
        assert grading.judge_tainted(None, facts) is False
    finally:
        grading.TAINTED_RULES.clear()
        grading.TAINTED_RULES.update(original)


def test_tag_rules_merge_and_validate():
    merged = rules._merge({
        "tagRules": [
            {"key": "danmei", "label": "耽美", "keywords": ["耽美", "耽改"], "enabled": False},
        ],
    })
    danmei = next(item for item in merged["tagRules"] if item["key"] == "danmei")
    assert danmei["enabled"] is False
    assert danmei["keywords"] == ["耽美", "耽改"]

    duplicated = rules._merge({
        "tagRules": [
            {"key": "tax", "label": "私德"},
            {"key": "moral", "label": "私德"},
        ],
    })
    try:
        rules._validate(duplicated)
    except ValueError as exc:
        assert "重复" in str(exc)
    else:  # pragma: no cover - 标签重名必须被拦截
        raise AssertionError("标签重名未拦截")


def test_danmei_is_collectable():
    assert services._negative_relevance("某演员主演耽美剧引发争议")
    assert services._negative_relevance("耽改剧下架")


def test_danmei_tag_appears_in_risk_categories():
    entity = {"name": "测试演员", "overall_level": "yellow"}
    event = {
        "level": "yellow",
        "title": "测试演员主演耽美剧《某某》官宣",
        "evidence_at": "2026-06-01",
        "tags": ["耽美"],
        "facts": {"A": [], "B": [], "C": [], "D": [], "risk_signals": {}},
        "level_basis": [],
        "documents": [],
    }
    profile = services._build_risk_profile(entity, [event])
    labels = [item["label"] for item in profile.get("categories") or []]
    assert "耽美" in labels


def test_entity_archive_page_route():
    client = TestClient(app)
    response = client.get("/entity/1")
    assert response.status_code == 200
    # 档案页复用前台同一套详情面板，保证按键与标签完整
    assert "app.js" in response.text
