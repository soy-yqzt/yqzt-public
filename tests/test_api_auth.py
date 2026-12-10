"""写接口必须要求管理员令牌。"""
from fastapi.testclient import TestClient

from app import config
from app.main import app


def test_public_write_endpoints_require_admin(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "test-token")
    client = TestClient(app)

    requests = [
        ("/api/entities/collect", {"name": "某人姓名"}),
        ("/api/entities/1/update", None),
        ("/api/entities/1/platforms/probe", None),
        ("/api/entities/1/platforms/cctv/probe", None),
        ("/api/hot/scan", {}),
        ("/api/hot/extract", {"title": "某人姓名"}),
        ("/api/events/1/reanalyze", None),
    ]
    for path, payload in requests:
        response = client.post(path, json=payload)
        assert response.status_code == 401, (path, response.status_code, response.text)
