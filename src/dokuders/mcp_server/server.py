"""Doküman keşfi ve sayfa indirme için MCP tool'larını ve healthcheck'i sunar."""

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from urllib.parse import urldefrag, urljoin, urlsplit

import anyio.to_thread
import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from dokuders.mcp_server.fetch import fetch_bytes, fetch_text
from dokuders.mcp_server.html_links import parse_html_links
from dokuders.mcp_server.html_to_md import html_to_markdown
from dokuders.mcp_server.llms_txt import parse_llms_txt
from dokuders.mcp_server.sphinx_inv import parse_objects_inv
from dokuders.rag.chunking import page_headings

mcp = FastMCP("dokuders-docs", host="0.0.0.0", port=8001, log_level="WARNING")
# HTML sayfalarını ve XHTML belgelerini aynı adapter ile işlemek için ortak tür kümesi.
_HTML_TYPES = {"text/html", "application/xhtml+xml"}
# Anahtar satırı zorunludur, yoksa baştaki yatay çizgi de ön bilgi sanılırdı.
_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n[\w-]+:(?=\s).*?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_HTML_WORKERS = ThreadPoolExecutor(max_workers=8)


class _ParsedCache:
    """MCP araçlarının ayrıştırılmış sonuçlarını süre ve kapasite sınırıyla saklar."""

    def __init__(self, capacity: int):
        """Boş önbelleği ve kayıt sınırını kurar."""
        self.capacity = capacity
        self.entries = {}

    def get(self, url: str):
        """Süresi dolan kaydı çıkarır ve yalnız geçerli sonucu döndürür."""
        expires, value = self.entries.get(url, (0, None))
        if expires > monotonic():
            return value
        self.entries.pop(url, None)
        return None

    def put(self, url: str, value, ttl: int = 600) -> None:
        """Sonucu belirtilen süreyle saklar ve kapasite dolarsa en eski kaydı çıkarır."""
        self.entries.pop(url, None)
        if len(self.entries) == self.capacity:
            self.entries.pop(next(iter(self.entries)))
        self.entries[url] = (monotonic() + ttl, value)


_TOC_CACHE = _ParsedCache(8)
_OUTLINE_CACHE = _ParsedCache(128)


def _html_child_links(parent: dict) -> list[dict] | None:
    """Bağlantıyı güvenli yoldan indirir ve kendi dizinindeki alt bağlantıları çıkarır."""
    try:
        html, content_type = fetch_text(parent["url"])
        if content_type.split(";", 1)[0].strip().lower() not in _HTML_TYPES:
            return None
        return parse_html_links(html, parent["url"])["entries"]
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, TimeoutError):
        return None


def _llms_index(url: str) -> list[dict] | None:
    """Kök dizinin bağlantı verdiği bir alt llms.txt dizininin kayıtlarını okur."""
    try:
        return parse_llms_txt(fetch_text(url)[0], url)["entries"]
    except (httpx.HTTPError, ValueError):
        return None


def _scope_llms(url: str, entries: list[dict]) -> tuple[list[dict], bool]:
    """Kök llms.txt kayıtlarını docs_url yolunun altındaki sayfalara indirger.

    Aynı sitede birden çok ürün yayımlanabilir. Kök dizin sayfa yerine alt
    dizinleri listeliyorsa aynı host'taki `.txt` dizinleri bir düzey açılır.

    Args:
        url: Kaynağın docs_url değeri.
        entries: Kök llms.txt kayıtları.

    Returns:
        Yol altındaki kayıtlar, eşleşme yoksa bütün kayıtlar ve indirmelerin tamamlanma durumu.
    """
    parts = urlsplit(url)
    scope = parts.path.rstrip("/") + "/"
    if scope == "/":
        return entries, True

    def under(entry: dict) -> bool:
        """Kaydın aynı host'ta ve yol parçası sınırıyla docs_url altında olduğunu denetler."""
        target = urlsplit(entry["url"])
        return target.hostname == parts.hostname and f"{target.path.removesuffix('.md')}/".startswith(scope)

    if scoped := [entry for entry in entries if under(entry)]:
        return scoped, True
    targets = ((entry["url"], urlsplit(entry["url"])) for entry in entries)
    indexes = dict.fromkeys(
        link for link, target in targets if target.hostname == parts.hostname and target.path.endswith(".txt")
    )
    pages = list(_HTML_WORKERS.map(_llms_index, indexes))
    nested = {entry["url"]: entry for page in pages for entry in page or [] if under(entry)}
    return list(nested.values()) or entries, None not in pages


def _load_toc(url: str) -> tuple[str, str, dict, bool]:
    """İçindekileri en yapılandırılmış kaynaktan başlayarak keşfeder.

    F02'nin llms.txt desteği F04'te Sphinx ve HTML adapter'larıyla genişledi.
    Yayımlanmış dizinler tek istekle daha geniş kapsam sağlar. Üç adapter da
    aynı kayıt yapısını döndürür, böylece get_toc filtreleri ortak kalır.

    Args:
        url: Dokümantasyon kökü, HTML sayfası veya doğrudan llms.txt URL'si.

    Returns:
        Kaynak URL'si, adapter biçimi, ayrıştırılmış dizin ve indirmelerin tamamlanma durumu.

    Raises:
        httpx.HTTPError: İndirme başarısızsa ve hata fallback ile karşılanmıyorsa.
        ValueError: İndirme doğrulaması başarısızsa veya envanter ayrıştırılamazsa.
        IndexError: Sphinx envanterinin proje veya sürüm satırında alan ayıracı yoksa.
        zlib.error: Sphinx envanterinin sıkıştırılmış gövdesi bozuksa.
    """
    # F02: Açık bir llms.txt adresi verilmediyse yayımlanmış dizini site kökünde ara.
    parts = urlsplit(url)
    source = url if parts.path.endswith("llms.txt") else parts._replace(path="/llms.txt", query="", fragment="").geturl()
    try:
        text, content_type = fetch_text(source)
    except httpx.TooManyRedirects:
        # Read the Docs, olmayan kök dosyayı sürüm yolları arasında sonsuz yönlendirebilir.
        pass
    except httpx.HTTPStatusError as error:
        # Yalnız 404 dosyanın bulunmadığını gösterir. Diğer HTTP hatalarını çağırana ilet.
        if error.response.status_code != 404:
            raise
    else:
        # Bazı siteler eksik dosya için 200 ile HTML döner. Bu yanıtı dizin sayma.
        if content_type.split(";", 1)[0].strip().lower() not in _HTML_TYPES:
            toc = parse_llms_txt(text, source)
            complete = True
            if source != url:
                toc["entries"], complete = _scope_llms(url, toc["entries"])
            # Tanınan kaydı olmayan dizin kapsam vermez, sonraki adapter'ı dene.
            if toc["entries"]:
                return source, "llms_txt", toc, complete

    # F04: Sphinx envanterini verilen dokümantasyon dizininde ara.
    if parts.path.endswith(".html"):
        base = urljoin(url, ".")
    else:
        base = parts._replace(path=parts.path.rstrip("/") + "/", query="", fragment="").geturl()
    source = urljoin(base, "objects.inv")
    try:
        data, _ = fetch_bytes(source)
    except httpx.HTTPStatusError as error:
        # Sunucu veya yetki hatasını gizlemek yerine yalnız eksik envanterde devam et.
        if error.response.status_code != 404:
            raise
    else:
        # 200 dönen HTML hata sayfasını ikili envanter sanmamak için imzayı denetle.
        if data.startswith(b"# Sphinx inventory"):
            toc = parse_objects_inv(data, base)
            # mkdocstrings envanteri yalnız API nesnelerini taşır, sayfa yoksa HTML'e geç.
            if toc["entries"]:
                return source, "sphinx", toc, True

    # shortcut: HTML keşfi ilk 60 bağlantıyı bir düzey açar, derin siteler için yayımlanmış dizin gerekir.
    html, _ = fetch_text(url)
    toc = parse_html_links(html, url)
    parents = toc["entries"][:60]
    # Kökü .html kullanan sitede alt sayfaların uzantısız bağlantıları kapsamı genişletmesin.
    html_site = any(urlsplit(entry["url"]).path.endswith(".html") for entry in toc["entries"])
    seen = {urldefrag(url)[0], *(entry["url"] for entry in toc["entries"])}
    complete = True
    for parent, children in zip(parents, _HTML_WORKERS.map(_html_child_links, parents), strict=True):
        if children is None:
            complete = False
            continue
        section = " > ".join(filter(None, (parent["section"], parent["title"])))
        for child in children:
            if child["url"] not in seen and urlsplit(child["url"]).path.endswith(".html") == html_site:
                seen.add(child["url"])
                toc["entries"].append(child | {"section": section})
    return url, "html", toc, complete


@mcp.tool()
async def get_toc(url: str, section: str | None = None, query: str | None = None, limit: int = 50) -> dict:
    """Dokümantasyon kök URL'sinden veya llms.txt URL'sinden sayfaları keşfet.

    Bölüm adlarını ve kayıt sayılarını görmek için önce filtre vermeden çağır.
    Ardından `section` ile bir bölümü alt bölümleriyle birlikte seç, `query` ile
    başlıkta veya özette büyük-küçük harf ayrımı yapmadan metin ara ya da iki
    filtreyi birlikte kullan. `limit` (varsayılan 50) yalnız filtreli sonuçlara uygulanır.
    Bölüm yolları, başlık adlarının " > " ayıracıyla birleştirilmesinden oluşur.
    Yolu, filtresiz çağrının döndürdüğü `sections` listesinden aynen kopyala.
    Araç sırayla llms.txt, Sphinx envanteri ve HTML bağlantılarını dener.
    HTML keşfi verilen sayfayı ve ilk 60 belge bağlantısını bir düzey açar.
    Tam dizinler on dakika, eksik HTML dizinleri altmış saniye bellekte saklanır.
    """
    # Senkron indirme ve ayrıştırma diğer MCP isteklerinin event loop'unu bekletmesin.
    cached = _TOC_CACHE.get(url)
    if cached is None:
        source, toc_format, toc, complete = await anyio.to_thread.run_sync(_load_toc, url)
        _TOC_CACHE.put(url, (source, toc_format, toc), ttl=600 if complete else 60)
    else:
        source, toc_format, toc = cached
    entries = toc["entries"]
    result = {"source": source, "format": toc_format}
    # Önce kapsamı küçük bir özetle göster, böylece ajanın bağlamı bağlantılarla dolmaz.
    if section is None and query is None:
        counts = Counter(entry["section"] for entry in entries)
        return {
            **result,
            "title": toc["title"],
            "total_entries": len(entries),
            "sections": [{"section": path, "count": count} for path, count in counts.items()],
        }

    # Ayıracı da eşleştirerek benzer ad taşıyan kardeş bölümleri dışarıda tut.
    if section is not None:
        entries = [
            entry for entry in entries
            if entry["section"] == section or entry["section"].startswith(f"{section} > ")
        ]
    # Başlık ve özet araması, bölüm filtresi varsa onun daralttığı kümede çalışır.
    if query is not None:
        query = query.casefold()
        entries = [entry for entry in entries if query in f"{entry['title']} {entry['summary']}".casefold()]
    # Ajan, limit nedeniyle listelenmeyen eşleşmelerin sayısını da görebilsin.
    return {**result, "total_matches": len(entries), "entries": entries[:max(0, limit)]}


@mcp.tool()
async def fetch_page(url: str) -> dict[str, str]:
    """Derslerde kaynak olarak kullanılabilecek bir dokümantasyon sayfasını getir.

    Örneğin `get_toc` tarafından döndürülen bir URL'yi kullan. HTML sayfasının
    ana içeriği bağlantıları ve kod blokları korunarak Markdown'a dönüştürülür.
    Markdown ve düz metin sayfaları kendi biçimlerinde döner, Markdown'ın
    başındaki YAML ön bilgisi atılır.
    """
    # Senkron HTTP indirmesini event loop dışına al ve türü charset bilgisinden ayır.
    text, content_type = await anyio.to_thread.run_sync(fetch_text, url)
    media_type = content_type.split(";", 1)[0].strip().lower()
    # F04: HTML sayfalarını F03 chunking hattının anlayacağı Markdown biçimine getir.
    if media_type in _HTML_TYPES:
        text = await anyio.to_thread.run_sync(html_to_markdown, text, url)
    # Ön bilgi sahte başlık üretir ve belge yerine araçlara seslenen metin taşıyabilir.
    elif media_type == "text/markdown":
        text = _FRONTMATTER.sub("", text)
    # Metin sözleşmesini korumak için diğer medya türlerini reddet.
    elif media_type != "text/plain":
        raise ValueError("fetch_page only supports HTML, Markdown and plain text")
    # İstemci kaynak türünü ve dönen metnin biçimini ayrı ayrı okuyabilsin.
    return {
        "url": url,
        "content_type": content_type,
        "format": "text" if media_type == "text/plain" else "markdown",
        "text": text,
    }


@mcp.tool()
async def page_outline(url: str) -> dict:
    """Keşif sırasında belge gövdesini taşımadan yalnız başlıkları döndürür."""
    headings = _OUTLINE_CACHE.get(url)
    if headings is None:
        # shortcut: Ayrı başlık dizini yoksa sayfanın gövdesi indirilir, yalnız başlıklar saklanır.
        page = await fetch_page(url)
        headings = page_headings(page["text"])
        _OUTLINE_CACHE.put(url, headings)
    return {"headings": headings}


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> PlainTextResponse:
    """MCP sunucusunun HTTP isteklerine yanıt verdiğini bildirir."""
    return PlainTextResponse("ok")


if __name__ == "__main__":
    # FastMCP'nin başlatıcısı erişim kaydını açar, IP ve istek yolu yazılmasın.
    uvicorn.run(
        mcp.streamable_http_app(), host=mcp.settings.host, port=mcp.settings.port,
        access_log=False, log_level="warning",
    )
