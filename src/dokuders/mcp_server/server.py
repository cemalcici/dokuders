"""Doküman keşfi ve sayfa indirme için MCP tool'larını ve healthcheck'i sunar."""

from collections import Counter
from urllib.parse import urljoin, urlsplit

import anyio.to_thread
import httpx
from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from dokuders.mcp_server.fetch import fetch_bytes, fetch_text
from dokuders.mcp_server.html_links import parse_html_links
from dokuders.mcp_server.html_to_md import html_to_markdown
from dokuders.mcp_server.llms_txt import parse_llms_txt
from dokuders.mcp_server.sphinx_inv import parse_objects_inv

mcp = FastMCP("dokuders-docs", host="0.0.0.0", port=8001)
_HTML_TYPES = {"text/html", "application/xhtml+xml"}


def _load_toc(url: str) -> tuple[str, str, dict]:
    parts = urlsplit(url)
    source = url if parts.path.endswith("llms.txt") else parts._replace(path="/llms.txt", query="", fragment="").geturl()
    try:
        text, content_type = fetch_text(source)
    except httpx.HTTPStatusError as error:
        if error.response.status_code != 404:
            raise
    else:
        if content_type.split(";", 1)[0].strip().lower() not in _HTML_TYPES:
            return source, "llms_txt", parse_llms_txt(text, source)

    if parts.path.endswith(".html"):
        base = urljoin(url, ".")
    else:
        base = parts._replace(path=parts.path.rstrip("/") + "/", query="", fragment="").geturl()
    source = urljoin(base, "objects.inv")
    try:
        data, _ = fetch_bytes(source)
    except httpx.HTTPStatusError as error:
        if error.response.status_code != 404:
            raise
    else:
        if data.startswith(b"# Sphinx inventory"):
            return source, "sphinx", parse_objects_inv(data, base)

    html, _ = fetch_text(url)
    return url, "html", parse_html_links(html, url)


@mcp.tool()
async def get_toc(url: str, section: str | None = None, query: str | None = None, limit: int = 50) -> dict:
    """Dokümantasyon kök URL'sinden veya llms.txt URL'sinden sayfaları keşfet.

    Bölüm adlarını ve kayıt sayılarını görmek için önce filtre vermeden çağır.
    Ardından `section` ile bir bölümü alt bölümleriyle birlikte seç, `query` ile
    başlıkta veya özette büyük-küçük harf ayrımı yapmadan metin ara ya da iki
    filtreyi birlikte kullan. `limit` (varsayılan 50) yalnız filtreli sonuçlara uygulanır.
    Bölüm yolları, başlık adlarının " > " ayıracıyla birleştirilmesinden oluşur.
    Yolu, filtresiz çağrının döndürdüğü `sections` listesinden aynen kopyala.
    Araç sırayla llms.txt, Sphinx envanteri ve verilen sayfadaki HTML
    bağlantılarını dener. HTML bağlantıları yalnız o sayfanın kapsamını gösterir.
    """
    source, toc_format, toc = await anyio.to_thread.run_sync(_load_toc, url)
    entries = toc["entries"]
    result = {"source": source, "format": toc_format}
    if section is None and query is None:
        counts = Counter(entry["section"] for entry in entries)
        return {
            **result,
            "title": toc["title"],
            "total_entries": len(entries),
            "sections": [{"section": path, "count": count} for path, count in counts.items()],
        }

    if section is not None:
        entries = [
            entry for entry in entries
            if entry["section"] == section or entry["section"].startswith(f"{section} > ")
        ]
    if query is not None:
        query = query.casefold()
        entries = [entry for entry in entries if query in f"{entry['title']} {entry['summary']}".casefold()]
    return {**result, "total_matches": len(entries), "entries": entries[:max(0, limit)]}


@mcp.tool()
async def fetch_page(url: str) -> dict[str, str]:
    """Derslerde kaynak olarak kullanılabilecek bir dokümantasyon sayfasını getir.

    Örneğin `get_toc` tarafından döndürülen bir URL'yi kullan. HTML sayfasının
    ana içeriği bağlantıları ve kod blokları korunarak Markdown'a dönüştürülür.
    Markdown ve düz metin sayfaları kendi biçimlerinde döner.
    """
    text, content_type = await anyio.to_thread.run_sync(fetch_text, url)
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type in _HTML_TYPES:
        text = await anyio.to_thread.run_sync(html_to_markdown, text, url)
    elif media_type not in {"text/markdown", "text/plain"}:
        raise ValueError("fetch_page only supports HTML, Markdown and plain text")
    return {
        "url": url,
        "content_type": content_type,
        "format": "text" if media_type == "text/plain" else "markdown",
        "text": text,
    }


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> PlainTextResponse:
    """MCP sunucusunun HTTP isteklerine yanıt verdiğini bildirir."""
    return PlainTextResponse("ok")


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
