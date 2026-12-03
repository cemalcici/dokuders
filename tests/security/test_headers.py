"""API ve arayüz yanıtlarındaki güvenlik başlıklarını sınar."""

from base64 import b64encode
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from dokuders.api.main import create_api


@pytest.fixture
def pages(tmp_path, monkeypatch):
    """Satır içi ve dosyadan yüklenen betik içeren bir derleme çıktısı hazırlar."""
    page = tmp_path / "build/client/dokuders/index.html"
    page.parent.mkdir(parents=True)
    page.write_text('<script>başlat()</script><script src="/a.js"></script><script type="module">yükle()</script>', encoding="utf-8")
    monkeypatch.setenv("REFLEX_WEB_WORKDIR", str(tmp_path))


def test_every_response_has_security_headers(pages, monkeypatch):
    """Başarılı, girişsiz ve bulunamayan yanıtlar aynı politikayı taşır."""
    monkeypatch.setenv("DOKUDERS_API_URL", "https://ders.example.com")
    monkeypatch.setenv("DOKUDERS_SECURE_COOKIE", "1")
    client = TestClient(create_api())
    for path, status in (("/llms", 200), ("/courses", 401), ("/docs", 404)):
        response = client.get(path)
        assert response.status_code == status
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Referrer-Policy"] == "same-origin"
        assert response.headers["Strict-Transport-Security"] == "max-age=31536000"
        policy = dict(rule.split(" ", 1) for rule in response.headers["Content-Security-Policy"].split("; "))
        assert policy["frame-ancestors"] == "'none'"
        assert policy["connect-src"] == "'self' https://ders.example.com wss://ders.example.com"
        assert set(policy["script-src"].split()) == {"'self'"} | {
            f"'sha256-{b64encode(sha256(script.encode()).digest()).decode()}'" for script in ("başlat()", "yükle()")
        }


def test_plain_http_install_has_no_hsts_and_keeps_api_docs(pages, monkeypatch):
    """HTTP kurulumu HSTS almaz, CDN kullanan geliştirme belgeleri CSP'ye takılmaz."""
    monkeypatch.setenv("DOKUDERS_API_URL", "http://localhost:3000")
    monkeypatch.setenv("DOKUDERS_SECURE_COOKIE", "0")
    client = TestClient(create_api())
    assert "Strict-Transport-Security" not in client.get("/llms").headers
    assert "Content-Security-Policy" in client.get("/llms").headers
    assert "Content-Security-Policy" not in client.get("/docs").headers
