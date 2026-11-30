"""Üretim RAG yapılandırmasının varsayılanlarını sınar."""

from runpy import run_path

from dokuders import config


def test_rag_config_defaults(monkeypatch):
    """Ortam ayarı yokken F05'te seçilen model, başlık kipi ve mesafe eşiği kullanılır."""
    monkeypatch.delenv("EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("DISTANCE_THRESHOLD", raising=False)

    settings = run_path(config.__file__)

    assert settings["EMBEDDING_MODEL"] == "qwen/qwen3-embedding-8b"
    assert settings["HEADING_PREFIX"] is True
    assert settings["DISTANCE_THRESHOLD"] == 0.30
