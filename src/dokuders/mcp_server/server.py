from collections import Counter
from urllib.parse import urlsplit, urlunsplit

import anyio.to_thread
import httpx
from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from dokuders.mcp_server.fetch import fetch_text
from dokuders.mcp_server.llms_txt import parse_llms_txt

mcp = FastMCP("dokuders-docs", host="0.0.0.0", port=8001)


@mcp.tool()
async def get_toc(url: str, section: str | None = None, query: str | None = None, limit: int = 50) -> dict:
    """Discover documentation from a docs root or an llms.txt URL.

    Call without filters first to see section names and entry counts. Then filter
    by a section path (including its subsections), a case-insensitive title or
    summary substring, or both. Use limit to control how many matches are returned.
    Section paths are heading names joined with " > " and should be copied exactly
    from the overview's `sections` list.
    """
    parts = urlsplit(url)
    source = url if parts.path.endswith("llms.txt") else urlunsplit((parts.scheme, parts.netloc, "/llms.txt", "", ""))
    try:
        text, _ = await anyio.to_thread.run_sync(fetch_text, source)
    except httpx.HTTPStatusError as error:
        if error.response.status_code == 404:
            raise ValueError("no llms.txt; HTML adapter comes in F04") from error
        raise

    toc = parse_llms_txt(text, source)
    entries = toc["entries"]
    result = {"source": source, "format": "llms_txt"}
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
    """Fetch a Markdown or plain-text documentation page, such as a URL returned by get_toc."""
    text, content_type = await anyio.to_thread.run_sync(fetch_text, url)
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type in {"text/html", "application/xhtml+xml"}:
        raise ValueError("HTML adapter comes in F04")
    if media_type not in {"text/markdown", "text/plain"}:
        raise ValueError("fetch_page only supports Markdown and plain text")
    return {
        "url": url,
        "content_type": content_type,
        "format": "markdown" if media_type == "text/markdown" else "text",
        "text": text,
    }


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
