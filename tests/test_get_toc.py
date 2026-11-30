import asyncio
from pathlib import Path

import httpx
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from dokuders.mcp_server import server

FIXTURES = Path(__file__).parent / "fixtures"
TOC_URL = "https://docs.getdbt.com/llms.txt"


@pytest.fixture
def dbt_toc(monkeypatch):
    """dbt için llms.txt indirmesi yerine yerel fixture içeriğini sağlar."""
    def fetch_fixture(url):
        assert url == TOC_URL
        return (FIXTURES / "dbt_llms_sample.txt").read_text(encoding="utf-8"), "text/plain"

    monkeypatch.setattr(server, "fetch_text", fetch_fixture)


def test_get_toc_overview(dbt_toc):
    """Filtresiz çağrının belge başlığını, bölüm yollarını ve kayıt sayılarını verdiğini doğrular."""
    assert asyncio.run(server.get_toc("https://docs.getdbt.com/docs/")) == {
        "source": TOC_URL,
        "format": "llms_txt",
        "title": "dbt Developer Hub",
        "total_entries": 16,
        "sections": [
            {"section": "", "count": 1},
            {"section": "API Reference", "count": 3},
            {"section": "Set up dbt", "count": 3},
            {"section": "Set up dbt > dbt local installation", "count": 2},
            {"section": "Set up dbt > dbt local installation > Connect data platform", "count": 2},
            {"section": "Set up dbt > dbt platform", "count": 3},
            {"section": "Optional", "count": 2},
        ],
    }


def test_get_toc_section_prefix_and_limit(dbt_toc):
    """Bölüm filtresinin alt bölümleri kapsadığını ve limit'in sonuç listesini kısalttığını doğrular."""
    result = asyncio.run(server.get_toc(TOC_URL, section="Set up dbt", limit=4))

    assert result["total_matches"] == 10
    assert len(result["entries"]) == 4
    assert result["entries"][-1]["section"] == "Set up dbt > dbt local installation"


def test_get_toc_combines_section_with_case_insensitive_summary_query(dbt_toc):
    """Bölüm filtresiyle birlikte özetin büyük-küçük harf ayrımı olmadan aranabildiğini doğrular."""
    result = asyncio.run(server.get_toc(TOC_URL, section="Set up dbt", query="PROFILE CONFIGURATION"))

    assert result["total_matches"] == 1
    assert result["entries"][0]["title"] == "Connect AlloyDB to dbt v1"


def test_get_toc_missing_file(monkeypatch):
    """llms.txt için gelen 404 hatasında HTML adapter ile ilgili F04 bilgisinin verildiğini doğrular."""
    def missing(url):
        request = httpx.Request("GET", url)
        httpx.Response(404, request=request).raise_for_status()

    monkeypatch.setattr(server, "fetch_text", missing)

    with pytest.raises(ValueError, match="no llms.txt; HTML adapter comes in F04"):
        asyncio.run(server.get_toc("https://example.com/docs/"))


@pytest.mark.parametrize(
    "content_type, expected_format", [("text/markdown; charset=utf-8", "markdown"), ("text/plain", "text")]
)
def test_fetch_page_format(monkeypatch, content_type, expected_format):
    """MCP tool yanıtının Markdown ve düz metin biçimlerini doğru bildirdiğini doğrular."""
    text = (FIXTURES / "dbt_unit_tests_sample.md").read_text(encoding="utf-8")
    monkeypatch.setattr(server, "fetch_text", lambda url: (text, content_type))
    url = "https://docs.getdbt.com/docs/build/unit-tests.md"

    async def fetch():
        async with create_connected_server_and_client_session(server.mcp) as session:
            return await session.call_tool("fetch_page", {"url": url})

    result = asyncio.run(fetch())
    assert not result.isError
    assert result.structuredContent == {
        "url": url,
        "content_type": content_type,
        "format": expected_format,
        "text": text,
    }


def test_fetch_page_html(monkeypatch):
    """HTML sayfası istendiğinde F04 bilgisini içeren hatanın verildiğini doğrular."""
    monkeypatch.setattr(server, "fetch_text", lambda url: ("<html></html>", "text/html"))

    with pytest.raises(ValueError, match="HTML adapter comes in F04"):
        asyncio.run(server.fetch_page("https://example.com/"))
