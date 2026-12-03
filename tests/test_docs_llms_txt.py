"""Yayımlanan iki dilin dokuders tarafından kaynak olarak okunabildiğini sınar."""

import asyncio
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from dokuders.mcp_server import server

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def docs_site(tmp_path_factory):
    """Gerçek siteyi bir kez, geçici bir dizinde derler."""
    pytest.importorskip("mkdocs", reason="Dokümantasyon testi docs bağımlılık grubunu gerektirir")
    site = tmp_path_factory.mktemp("docs-site")
    subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "--site-dir", str(site)],
        cwd=ROOT,
        check=True,
    )
    return site


@pytest.mark.parametrize(("locale", "prefix", "usage", "development", "title", "summary"), [
    ("en", "", "Usage", "Development", "Install locally", "Run dokuders on your own computer with Docker Compose."),
    ("tr", "tr/", "Kullanım", "Geliştirme", "Yerel kurulum", "dokuders'i Docker Compose ile kendi bilgisayarında çalıştır."),
])
def test_published_docs_source(docs_site, monkeypatch, locale, prefix, usage, development, title, summary):
    """MCP keşfinin yerelleştirilmiş dizini ve ham Markdown sayfasını okuyabildiğini doğrular."""
    base = f"https://example.com/latest/{prefix}"
    source = f"{base}llms.txt"

    def fetch_output(url):
        """Sürüm önekli URL'lerin gövdesini geçici site çıktısından okur."""
        path = docs_site / urlsplit(url).path.removeprefix("/latest/")
        media_type = "text/markdown" if path.suffix == ".md" else "text/plain"
        return path.read_text(encoding="utf-8"), media_type

    monkeypatch.setattr(server, "fetch_text", fetch_output)
    assert asyncio.run(server.get_toc(source)) == {
        "source": source,
        "format": "llms_txt",
        "title": "dokuders",
        "total_entries": 14,
        "sections": [{"section": usage, "count": 8}, {"section": development, "count": 6}],
    }
    entries = asyncio.run(server.get_toc(source, section=usage))["entries"]
    page_url = f"{base}usage/install-local.md"
    assert [entry["url"] for entry in entries] == [
        f"{base}{path}.md" for path in (
            "index", "usage/install-local", "usage/install-vds", "usage/secure-install", "usage/configuration",
            "usage/create-course", "usage/sources", "usage/showcase",
        )
    ]
    assert entries[1] == {"section": usage, "title": title, "url": page_url, "summary": summary}
    page = asyncio.run(server.fetch_page(page_url))
    assert page["text"] == (ROOT / "docs" / locale / "usage/install-local.md").read_text(encoding="utf-8")
