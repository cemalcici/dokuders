"""Üretim doküman yüklemesinin başlık bağlamını koruduğunu sınar."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from dokuders.rag import ingest


def test_ingest_prefixes_headings_by_default(monkeypatch):
    """Üretim yüklemesinde embedding'e gönderilen metin başlık yoluyla başlar."""
    embed_documents = MagicMock(return_value=[[0.1]])
    store = SimpleNamespace(embeddings=SimpleNamespace(embed_documents=embed_documents))
    connect = MagicMock()
    cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = ("collection-id",)
    monkeypatch.setenv("PG_DSN", "postgresql://offline/test")
    monkeypatch.setattr(ingest.psycopg, "connect", connect)
    monkeypatch.setattr(ingest, "get_vectorstore", lambda *_, **kw: store)

    assert ingest.ingest_markdown("# Guide\n\nUse a model.", "page", "dbt") == 1

    embed_documents.assert_called_once_with(["Guide\n\n# Guide\n\nUse a model."])
