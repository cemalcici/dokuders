from fastapi.testclient import TestClient

from dokuders.api.main import app


def test_health_returns_503_when_postgres_is_unreachable(monkeypatch):
    monkeypatch.setenv("PG_DSN", "postgresql://postgres:postgres@192.0.2.1/dokuders")

    response = TestClient(app).get("/health")

    assert response.status_code == 503
    assert response.json()["status"] == "degraded"
