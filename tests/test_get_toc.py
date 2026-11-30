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


@pytest.mark.parametrize(
    "page_path, inventory_status, expected_format",
    [("index.html", 200, "sphinx"), ("", 404, "html"), ("index.html", None, "html")],
)
def test_get_toc_adapter_order(monkeypatch, page_path, inventory_status, expected_format):
    """llms.txt bulunmadığında Sphinx envanterinin HTML'den önce denendiğini doğrular."""
    base = "https://spark.apache.org/docs/latest/"
    page_url = f"{base}{page_path}"
    inventory = f"{base}objects.inv"
    calls = []

    def fetch_text(url):
        calls.append(url)
        if url == page_url:
            return (FIXTURES / "spark_index.html").read_text(encoding="utf-8"), "text/html"
        httpx.Response(404, request=httpx.Request("GET", url)).raise_for_status()

    def fetch_bytes(url):
        calls.append(url)
        if inventory_status == 404:
            httpx.Response(404, request=httpx.Request("GET", url)).raise_for_status()
        if inventory_status is None:
            return b"<html></html>", "text/html"
        return (FIXTURES / "airflow_objects.inv").read_bytes(), "application/octet-stream"

    monkeypatch.setattr(server, "fetch_text", fetch_text)
    monkeypatch.setattr(server, "fetch_bytes", fetch_bytes)

    result = asyncio.run(server.get_toc(page_url))

    assert result["format"] == expected_format
    assert calls[:2] == ["https://spark.apache.org/llms.txt", inventory]
    if expected_format == "sphinx":
        assert calls == calls[:2]
        assert result["source"] == inventory
        assert result["total_entries"] == 240
    else:
        assert calls[2:] == [page_url]
        assert result["source"] == page_url
        assert result["total_entries"] > 0


@pytest.mark.parametrize("failed_adapter", ["llms_txt", "sphinx"])
def test_get_toc_propagates_other_status(monkeypatch, failed_adapter):
    """HTTP 404 dışındaki hataların adapter değişimine yol açmadığını doğrular."""
    def fetch_text(url):
        assert url == "https://example.com/llms.txt"
        status = 503 if failed_adapter == "llms_txt" else 404
        httpx.Response(status, request=httpx.Request("GET", url)).raise_for_status()

    def fetch_bytes(url):
        assert failed_adapter == "sphinx"
        assert url == "https://example.com/docs/objects.inv"
        httpx.Response(503, request=httpx.Request("GET", url)).raise_for_status()

    monkeypatch.setattr(server, "fetch_text", fetch_text)
    monkeypatch.setattr(server, "fetch_bytes", fetch_bytes)

    with pytest.raises(httpx.HTTPStatusError) as error:
        asyncio.run(server.get_toc("https://example.com/docs/"))
    assert error.value.response.status_code == 503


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
    """HTML sayfasının MCP yanıtında F03 için Markdown olarak sunulduğunu doğrular."""
    monkeypatch.setattr(
        server, "fetch_text",
        lambda url: ("<html><body><h1>Testing</h1></body></html>", "text/html; charset=utf-8"),
    )
    url = "https://example.com/"

    assert asyncio.run(server.fetch_page(url)) == {
        "url": url,
        "content_type": "text/html; charset=utf-8",
        "format": "markdown",
        "text": "# Testing",
    }
