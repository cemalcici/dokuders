import psycopg
import pytest
from fastapi.testclient import TestClient

from dokuders.api.main import app


@pytest.mark.parametrize("error_type", [psycopg.OperationalError, psycopg.ProgrammingError])
def test_health_returns_503_on_database_error(monkeypatch, caplog, error_type):
    """Veritabanı hatasında başlangıç uyarısının kayda geçtiğini ve healthcheck'in 503 verdiğini doğrular."""
    def unavailable(*args, **kwargs):
        raise error_type("Database error")

    monkeypatch.setenv("PG_DSN", "postgresql://postgres/dokuders")
    monkeypatch.setattr(psycopg, "connect", unavailable)

    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["status"] == "degraded"
    assert "Could not apply database schema" in caplog.text
