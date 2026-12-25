"""管理后台 AI 接入配置回归。"""
import pytest
from fastapi.testclient import TestClient

from app import ai_settings, config, db
from app.main import app

HEADERS = {"X-Admin-Token": "test-token"}
AI_KEYS = (
    "AI_MODE",
    "AI_ENABLED",
    "AI_PROVIDER_NAME",
    "AI_BASE_URL",
    "AI_MODEL",
    "AI_API_KEY",
    "AI_TIMEOUT",
    "AI_MAX_EVENTS",
)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "ADMIN_TOKEN", "test-token")
    monkeypatch.setitem(ai_settings._ENV_DEFAULTS, "api_key", "")
    original = {key: getattr(config, key) for key in AI_KEYS}
    db.init_db()
    yield TestClient(app)
    for key, value in original.items():
        setattr(config, key, value)


def test_ai_settings_requires_admin(client):
    assert client.get("/api/admin/ai/settings").status_code == 401
    assert client.put("/api/admin/ai/settings", json={"mode": "rule"}).status_code == 401
    assert client.post("/api/admin/ai/test", json={}).status_code == 401


def test_save_settings_masks_key_and_applies(client):
    response = client.put(
        "/api/admin/ai/settings",
        headers=HEADERS,
        json={
            "mode": "api",
            "provider_name": "DeepSeek",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-test-secret-1234",
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["mode"] == "api"
    assert data["has_api_key"] is True
    assert "sk-test-secret" not in data["api_key_masked"]
    assert data["api_key_masked"].endswith("1234")
    assert config.AI_MODE == "api"
    assert config.AI_ENABLED is True

    current = client.get("/api/admin/ai/settings", headers=HEADERS).json()
    assert current["source"] == "database"

    # 留空 API Key 表示保留已保存的 Key
    response = client.put(
        "/api/admin/ai/settings",
        headers=HEADERS,
        json={
            "mode": "rule",
            "provider_name": "DeepSeek",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "",
            "timeout": 45,
            "max_events": 6,
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["has_api_key"] is True
    assert config.AI_MODE == "rule"
    assert config.AI_ENABLED is False


def test_save_settings_accepts_max_events_24(client):
    """管理后台保存 24 条上限时不能被 Pydantic 的 le=20 拦截成 422。"""
    response = client.put(
        "/api/admin/ai/settings",
        headers=HEADERS,
        json={
            "mode": "api",
            "provider_name": "DeepSeek",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-test",
            "timeout": 60,
            "max_events": 24,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["max_events"] == 24
    assert config.AI_MAX_EVENTS == 24

    response = client.put(
        "/api/admin/ai/settings",
        headers=HEADERS,
        json={"mode": "rule", "max_events": 25},
    )
    assert response.status_code == 422


def test_save_settings_reconsolidates_pending_tasks(client):
    """队列模式下保存单次上限后，已生成的待处理任务立即按新上限重排。"""
    from app import services
    from app.db import db, now_iso

    with db() as conn:
        now = now_iso()
        conn.execute(
            """INSERT INTO entities
            (name, category, aliases, market_scope, status, overall_level,
             eval_status, created_at, updated_at)
            VALUES ('重排实体','celebrity','[]','domestic','active','blue','effective',?,?)""",
            (now, now),
        )
        entity_id = conn.execute(
            "SELECT id FROM entities WHERE name='重排实体'"
        ).fetchone()["id"]
        for index in range(12):
            event_id = conn.execute(
                """INSERT INTO events
                (entity_id, fingerprint, title, occurred_at, first_seen_at,
                 last_seen_at, created_at, updated_at, ai_status)
                VALUES (?,?,?,?,?,?,?,?,'pending_agent')""",
                (entity_id, f"re-{index}", f"事件{index}", "2026-12-25",
                 now, now, now, now),
            ).lastrowid
            conn.execute(
                """INSERT INTO documents
                (event_id, entity_id, title, url, source, authority,
                 published_at, fetched_at, snippet)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (event_id, entity_id, f"事件{index}", f"https://e.com/{index}",
                 "测试", 50, "2026-12-25", now, "snippet"),
            )

    # 先生成 24 条上限的旧任务
    config.AI_MODE = "trae_agent"
    config.AI_MAX_EVENTS = 24
    assert services.consolidate_pending_agent_tasks() == 1
    tasks = services.list_ai_tasks("pending_agent")
    assert tasks[0]["event_count"] == 12

    response = client.put(
        "/api/admin/ai/settings",
        headers=HEADERS,
        json={"mode": "trae_agent", "max_events": 5, "timeout": 45},
    )
    assert response.status_code == 200, response.text
    assert response.json()["reconsolidated"] == 1
    tasks = services.list_ai_tasks("pending_agent")
    assert tasks[0]["event_count"] == 5
    assert tasks[0]["pending_events"] == 12


def test_api_mode_validates_required_fields(client):
    response = client.put(
        "/api/admin/ai/settings",
        headers=HEADERS,
        json={
            "mode": "api",
            "base_url": "https://api.example.com/v1",
            "model": "test-model",
            "api_key": "",
        },
    )
    assert response.status_code == 400
    assert "API Key" in response.json()["detail"]

    response = client.put(
        "/api/admin/ai/settings",
        headers=HEADERS,
        json={
            "mode": "api",
            "base_url": "not-a-url",
            "model": "test-model",
            "api_key": "sk-test",
        },
    )
    assert response.status_code == 400


def test_clear_api_key(client):
    client.put(
        "/api/admin/ai/settings",
        headers=HEADERS,
        json={
            "mode": "api",
            "base_url": "https://api.example.com/v1",
            "model": "test-model",
            "api_key": "sk-test",
        },
    )
    response = client.put(
        "/api/admin/ai/settings",
        headers=HEADERS,
        json={"mode": "rule", "clear_api_key": True},
    )
    assert response.status_code == 200
    assert response.json()["has_api_key"] is False
