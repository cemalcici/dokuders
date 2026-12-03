"""API'nin veritabanı hatasındaki başlangıç ve readiness davranışını sınar."""

import psycopg
import pytest
from fastapi.testclient import TestClient

from dokuders.api.main import app


@pytest.mark.parametrize("error_type", [psycopg.OperationalError, psycopg.ProgrammingError])
def test_health_returns_503_on_database_error(monkeypatch, caplog, error_type, owner_key):
    """Veritabanı hatasında başlangıç uyarısının kayda geçtiğini ve healthcheck'in 503 verdiğini doğrular.

    F02 lifespan'ı şema hatasında API'yi ayakta tutar. F01 readiness kontrolü
    ise veritabanına erişemeyen API'yi hazır göstermemelidir.

    Args:
        monkeypatch: DSN ve PostgreSQL bağlantısı için yerel test değerlerini kurar.
        caplog: Başlangıç uyarılarını yakalar.
        error_type: Bağlantıda üretilecek psycopg hata sınıfı.
        owner_key: API başlangıcında kullanılan test parolası.
    """
    def unavailable(*args, **kwargs):
        """Başlangıç ve healthcheck için seçilen PostgreSQL hatasını üretir."""
        raise error_type("Database error")

    # Bağlantının kendisini bozarak eksik yapılandırma yolundan geçilmesini önle.
    def skip_tracing():
        """Healthcheck testinde ağa iz gönderilmesini önler."""

    monkeypatch.setattr("dokuders.api.main.setup_tracing", skip_tracing)
    monkeypatch.setenv("PG_DSN", "postgresql://postgres/dokuders")
    monkeypatch.setattr(psycopg, "connect", unavailable)

    # TestClient bağlamı, HTTP isteğinden önce gerçek lifespan'ı çalıştırır.
    with TestClient(app) as client:
        response = client.get("/health")

    # Süreç ayakta kalırken readiness ve başlangıç uyarısı ayrı ayrı görünmeli.
    assert response.status_code == 503
    assert response.json()["status"] == "degraded"
    assert "Could not apply database schema" in caplog.text
