"""MCP keşif ve sayfa tool'larının adapter seçimlerini ve yanıt sözleşmelerini sınar."""

import asyncio
import zlib
from pathlib import Path

import httpx
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from dokuders.mcp_server import server

# Gerçek belge örnekleri, keşif ve dönüşüm sözleşmesini ağdan bağımsız tutar.
FIXTURES = Path(__file__).parent / "fixtures"
TOC_URL = "https://docs.getdbt.com/llms.txt"


@pytest.fixture
def dbt_toc(monkeypatch):
    """dbt için llms.txt indirmesi yerine yerel fixture içeriğini sağlar.

    F02 keşif testleri gerçek parser'ı ve filtreleri çalıştırır. İndirme
    yerelleştirilerek her çalıştırmada aynı bölüm ağacının kullanılması sağlanır.

    Args:
        monkeypatch: MCP sunucusunun metin indirme işlevini geçici olarak değiştirir.
    """
    def fetch_fixture(url):
        """Beklenen llms.txt adresine fixture yanıtı verir.

        Args:
            url: Adapter'ın indirmeye çalıştığı URL.

        Returns:
            Fixture metni ve düz metin Content-Type değeri.

        Raises:
            AssertionError: Adapter farklı bir kaynağa giderse.
        """
        assert url == TOC_URL
        return (FIXTURES / "dbt_llms_sample.txt").read_text(encoding="utf-8"), "text/plain"

    monkeypatch.setattr(server, "_TOC_CACHE", server._ParsedCache(8))
    monkeypatch.setattr(server, "fetch_text", fetch_fixture)


def test_get_toc_overview(dbt_toc):
    """Filtresiz çağrının belge başlığını, bölüm yollarını ve kayıt sayılarını verdiğini doğrular.

    F02'de ajan önce kapsam özeti alır. Tam sözlük karşılaştırması,
    sayfa kayıtlarının bu ilk yanıta eklenmediğini de denetler.

    Args:
        dbt_toc: Keşfin kullandığı sabit dbt dizinini kuran fixture.
    """
    # Dokümantasyonun kökünden llms.txt adresine gidilebilmeli.
    assert asyncio.run(server.get_toc("https://docs.getdbt.com")) == {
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
    """Bölüm filtresinin alt bölümleri kapsadığını ve limit'in sonuç listesini kısalttığını doğrular.

    F02'de toplam eşleşme sayısı limit'ten bağımsız kalır. Ajan böylece
    kısa listenin kapsamadığı sonuçlar olduğunu görebilir.

    Args:
        dbt_toc: İç içe dbt bölümlerini sağlayan fixture.
    """
    result = asyncio.run(server.get_toc(TOC_URL, section="Set up dbt", limit=4))

    # Limit yalnız listeyi kısaltır, bölümün toplam kapsamını değiştirmez.
    assert result["total_matches"] == 10
    assert len(result["entries"]) == 4
    assert result["entries"][-1]["section"] == "Set up dbt > dbt local installation"


def test_get_toc_combines_section_with_case_insensitive_summary_query(dbt_toc):
    """Bölüm filtresiyle birlikte özetin büyük-küçük harf ayrımı olmadan aranabildiğini doğrular.

    F02'de sorgu bir daraltma aracıdır. İki filtrenin kesişimi korunmalı ve
    anahtar kelimenin özette yer alması yeterli olmalıdır.

    Args:
        dbt_toc: Başlık ve özet alanları gerçek dbt örneğinden gelen fixture.
    """
    result = asyncio.run(server.get_toc(TOC_URL, section="Set up dbt", query="PROFILE CONFIGURATION"))

    # Büyük harfli özet sorgusu seçilen bölümün içinde tek kayda daralır.
    assert result["total_matches"] == 1
    assert result["entries"][0]["title"] == "Connect AlloyDB to dbt v1"


@pytest.mark.parametrize(
    "page_path, inventory_status, expected_format",
    [("index.html", 200, "sphinx"), ("", 404, "html"), ("index.html", None, "html")],
)
def test_get_toc_adapter_order(monkeypatch, page_path, inventory_status, expected_format):
    """llms.txt bulunmadığında Sphinx envanterinin HTML'den önce denendiğini doğrular.

    F04'te yayımlanmış dizin önceliklidir. Sphinx envanteri bulunamadığında
    veya HTTP 200 yanıtı HTML olduğunda keşif sayfanın bağlantılarına döner.

    Args:
        monkeypatch: Ağ isteklerinin sırasını yerel karşılıklarla izler.
        page_path: Kök adresi veya doğrudan HTML sayfasını seçen yol.
        inventory_status: Geçerli envanter, 404 veya HTML yanıt senaryosu.
        expected_format: Sonucu üretmesi gereken adapter biçimi.
    """
    monkeypatch.setattr(server, "_TOC_CACHE", server._ParsedCache(8))
    base = "https://spark.apache.org/docs/latest/"
    page_url = f"{base}{page_path}"
    inventory = f"{base}objects.inv"
    calls = []

    def fetch_text(url):
        """İstek sırasını kaydeder ve yalnız HTML fallback için sayfa döndürür.

        Args:
            url: Adapter'ın indirmeye çalıştığı metin kaynağı.

        Returns:
            Spark fixture metni ve HTML Content-Type değeri.

        Raises:
            httpx.HTTPStatusError: Sayfa dışındaki dizin isteği için HTTP 404.
        """
        calls.append(url)
        # llms.txt yokken sayfa yalnız son adapter için indirilir.
        if url == page_url:
            return (FIXTURES / "spark_index.html").read_text(encoding="utf-8"), "text/html"
        httpx.Response(404, request=httpx.Request("GET", url)).raise_for_status()

    def fetch_bytes(url):
        """Sphinx isteğinin sırasını kaydeder ve seçilen envanter senaryosunu üretir.

        Args:
            url: Adapter'ın indirmeye çalıştığı envanter adresi.

        Returns:
            Geçerli envanter veya HTML gövdesi ve ilgili Content-Type değeri.

        Raises:
            httpx.HTTPStatusError: Envanter için HTTP 404 senaryosu seçilmişse.
        """
        calls.append(url)
        if inventory_status == 404:
            httpx.Response(404, request=httpx.Request("GET", url)).raise_for_status()
        # HTTP 200, envanter imzası yoksa Sphinx seçmek için yeterli değildir.
        if inventory_status is None:
            return b"<html></html>", "text/html"
        return (FIXTURES / "airflow_objects.inv").read_bytes(), "application/octet-stream"

    monkeypatch.setattr(server, "fetch_text", fetch_text)
    monkeypatch.setattr(server, "fetch_bytes", fetch_bytes)

    result = asyncio.run(server.get_toc(page_url))

    assert result["format"] == expected_format
    # İlk iki isteğin sırası ve yalnız gerektiğinde sayfanın indirilmesi kontratı korur.
    assert calls[:2] == ["https://spark.apache.org/llms.txt", inventory]
    if expected_format == "sphinx":
        assert calls == calls[:2]
        assert result["source"] == inventory
        assert result["total_entries"] == 240
    else:
        assert calls[2] == page_url
        assert len(calls) > 3 and all(url.startswith(base) for url in calls[3:])
        assert result["source"] == page_url
        assert result["total_entries"] > 0


@pytest.mark.parametrize("failed_adapter", ["llms_txt", "sphinx"])
def test_get_toc_propagates_other_status(monkeypatch, failed_adapter):
    """HTTP 404 dışındaki hataların adapter değişimine yol açmadığını doğrular.

    F04'te fallback eksik kaynağı karşılar. Sunucu hatasının görünür
    kalması, geçici arızaların eksik dizin gibi yorumlanmasını önler.

    Args:
        monkeypatch: Gerçek isteğin yerine seçilen HTTP durumunu üretir.
        failed_adapter: HTTP 503 döndürecek adapter adı.
    """
    def fetch_text(url):
        """llms.txt isteğinde seçilen adapter'a göre 503 veya 404 üretir.

        Args:
            url: Beklenen llms.txt adresi.

        Raises:
            AssertionError: Dizin dışında bir metin adresine gidilirse.
            httpx.HTTPStatusError: llms.txt için 503, sonraki adapter denenmeliyse 404.
        """
        assert url == "https://example.com/llms.txt"
        status = 503 if failed_adapter == "llms_txt" else 404
        httpx.Response(status, request=httpx.Request("GET", url)).raise_for_status()

    def fetch_bytes(url):
        """Sphinx'e ancak llms.txt eksikse ulaşıldığını doğrulayıp 503 üretir.

        Args:
            url: Beklenen Sphinx envanteri adresi.

        Raises:
            AssertionError: Yanlış adapter'a veya yanlış envanter adresine gidilirse.
            httpx.HTTPStatusError: Sphinx envanteri için 503.
        """
        assert failed_adapter == "sphinx"
        assert url == "https://example.com/docs/objects.inv"
        httpx.Response(503, request=httpx.Request("GET", url)).raise_for_status()

    monkeypatch.setattr(server, "fetch_text", fetch_text)
    monkeypatch.setattr(server, "fetch_bytes", fetch_bytes)

    # Asıl HTTP durumu korunmalı ve fallback'e dönüşmemeli.
    with pytest.raises(httpx.HTTPStatusError) as error:
        asyncio.run(server.get_toc("https://example.com/docs/"))
    assert error.value.response.status_code == 503


@pytest.mark.parametrize(
    "content_type, expected_format", [("text/markdown; charset=utf-8", "markdown"), ("text/plain", "text")]
)
def test_fetch_page_format(monkeypatch, content_type, expected_format):
    """MCP tool yanıtının Markdown ve düz metin biçimlerini doğru bildirdiğini doğrular.

    F02'nin metin sözleşmesini Python fonksiyonu düzeyinde bırakmayıp gerçek
    MCP oturumu üzerinden denetler. Ağ yerine bellek içi taşıma kullanılır.

    Args:
        monkeypatch: HTTP indirmesini aynı fixture metniyle değiştirir.
        content_type: Charset içerebilen kaynak Content-Type değeri.
        expected_format: MCP yanıtında beklenen biçim etiketi.
    """
    text = (FIXTURES / "dbt_unit_tests_sample.md").read_text(encoding="utf-8")
    monkeypatch.setattr(server, "fetch_text", lambda url: (text, content_type))
    url = "https://docs.getdbt.com/docs/build/unit-tests.md"

    # Tool sonucunu istemci gözünden kontrol etmek için protokol katmanını çalıştır.
    async def fetch():
        """Tool'u bellek içi MCP oturumundan çağırıp serileştirilmiş sonucu alır.

        Returns:
            MCP istemcisinin aldığı tool çağrısı sonucu.
        """
        async with create_connected_server_and_client_session(server.mcp) as session:
            return await session.call_tool("fetch_page", {"url": url})

    result = asyncio.run(fetch())
    assert not result.isError
    # Charset korunurken biçim etiketi MIME türüne göre belirlenir.
    assert result.structuredContent == {
        "url": url,
        "content_type": content_type,
        "format": expected_format,
        "text": text,
    }


@pytest.mark.parametrize("text, expected", [
    ("---\nagent:\n  documentation: x\n---\n\n# Başlık\n\n---\n\nSon", "\n# Başlık\n\n---\n\nSon"),
    ("---\r\ntitle: A\r\n---\r\n# Başlık", "# Başlık"),
    ("---\n\nnot: metin\n\n---\n# Başlık", None),
    ("---\nhttps://example.com\n---\n# Başlık", None),
    ("---\ntitle: kapanmayan blok\n# Başlık", None),
])
def test_fetch_page_drops_only_leading_frontmatter(monkeypatch, text, expected):
    """Baştaki YAML bloğu atılır, anahtarsız çizgi ve kapanmayan blok korunur."""
    monkeypatch.setattr(server, "fetch_text", lambda url: (text, "text/markdown"))
    page = asyncio.run(server.fetch_page("https://docs.example.com/a.md"))
    assert page["text"] == (text if expected is None else expected)


def test_fetch_page_html(monkeypatch):
    """HTML sayfasının MCP yanıtında F03 için Markdown olarak sunulduğunu doğrular.

    F04'te kaynak Content-Type değeri korunur, fakat chunking'in aldığı metin
    Markdown'a dönüşür. Küçük bir sayfa bu iki alanın farkını gösterir.

    Args:
        monkeypatch: Ağ isteğinin yerine kısa bir HTML belgesi döndürür.
    """
    monkeypatch.setattr(
        server, "fetch_text",
        lambda url: ("<html><body><h1>Testing</h1></body></html>", "text/html; charset=utf-8"),
    )
    url = "https://example.com/"

    # Yanıtta özgün Content-Type ile dönüştürülmüş metnin biçimini ayrı ayrı denetle.
    assert asyncio.run(server.fetch_page(url)) == {
        "url": url,
        "content_type": "text/html; charset=utf-8",
        "format": "markdown",
        "text": "# Testing",
    }


def test_html_toc_expands_once_and_retries_failed_download(monkeypatch):
    """HTML dizini bir düzey genişler ve eksik sonuç altmış saniye saklanır."""
    now = 1000
    monkeypatch.setattr(server, "monotonic", lambda: now)
    monkeypatch.setattr(server, "_TOC_CACHE", server._ParsedCache(8))
    root = "https://example.org/docs/"
    pages = {
        root: """
            <div class="dropdown"><span class="dropdown-toggle">Guide</span>
            <a href="parent.html">Parent</a><a href="failed.html">Unavailable</a></div>
        """,
        root + "parent.html": """
            <a href="child.html">Child</a><a href="failed.html">Duplicate</a>
            <a href="../outside.html">Outside</a>
        """,
        root + "child.html": '<a href="grandchild.html">Grandchild</a>',
    }
    calls = []

    def fetch(url):
        """Başarısız sayfayı ilk okumada 404 olarak döndürür."""
        calls.append(url)
        if url not in pages:
            httpx.Response(404, request=httpx.Request("GET", url)).raise_for_status()
        return pages[url], "text/html"

    monkeypatch.setattr(server, "fetch_text", fetch)
    monkeypatch.setattr(server, "fetch_bytes", fetch)
    first = asyncio.run(server.get_toc(root, query=""))
    assert [entry["title"] for entry in first["entries"]] == ["Parent", "Unavailable", "Child"]
    pages[root + "failed.html"] = '<a href="recovered.html">Recovered</a>'
    previous_calls = calls.copy()
    now += 59
    assert asyncio.run(server.get_toc(root, query="")) == first
    assert calls == previous_calls
    now += 1
    second = asyncio.run(server.get_toc(root, section="Guide"))
    assert [entry["section"] for entry in second["entries"]] == [
        "Guide", "Guide", "Guide > Parent", "Guide > Unavailable",
    ]
    assert root + "child.html" not in calls and calls.count(root + "failed.html") == 2
    previous_calls = calls.copy()
    assert asyncio.run(server.get_toc(root, query="Child"))["entries"] == [second["entries"][2]]
    assert calls == previous_calls


def test_page_outline_caches_parsed_headings_after_success(monkeypatch):
    """Başlık indirme hatası tekrar denenir ve yalnız başarılı sonuç saklanır."""
    calls = []
    now = 1000
    monkeypatch.setattr(server, "monotonic", lambda: now)

    async def fetch(url):
        """İlk çağrıda hata, sonraki çağrıda başlıklı Markdown döndürür."""
        calls.append(url)
        if len(calls) == 1:
            raise TimeoutError
        return {"text": "# Create a fixture\n\nGövde metni."}

    monkeypatch.setattr(server, "fetch_page", fetch)
    url = "https://example.org/docs/outline-cache.html"
    with pytest.raises(TimeoutError):
        asyncio.run(server.page_outline(url))
    expected = {"headings": [{"level": 1, "text": "Create a fixture"}]}
    assert asyncio.run(server.page_outline(url)) == expected
    assert asyncio.run(server.page_outline(url)) == expected
    assert calls == [url, url]
    now += 600
    assert asyncio.run(server.page_outline(url)) == expected
    assert calls == [url, url, url]


def _toc_urls(monkeypatch, url, pages, inventory=b"", error=None):
    """Sahte sayfalarla keşif yapar, biçimi ve bulunan adresleri döndürür."""
    def fetch(target):
        """Tanımlı sayfayı verir, tanımsız adreste 404 üretir."""
        if target.endswith("/llms.txt") and error is not None:
            raise error
        if target not in pages:
            request = httpx.Request("GET", target)
            raise httpx.HTTPStatusError("404", request=request, response=httpx.Response(404, request=request))
        return pages[target]

    monkeypatch.setattr(server, "_TOC_CACHE", server._ParsedCache(8))
    monkeypatch.setattr(server, "fetch_text", fetch)
    monkeypatch.setattr(server, "fetch_bytes", lambda target: (inventory, ""))
    result = asyncio.run(server.get_toc(url, query=""))
    return result["format"], [entry["url"] for entry in result["entries"]]


def test_root_llms_txt_is_scoped_to_docs_path(monkeypatch):
    """Ortak dizin ürün yoluna iner, alt dizini açar ve eşleşme yoksa bütün kayıtları verir."""
    host = "https://docs.example.com"
    flat = f"- [A]({host}/lang.md)\n- [B]({host}/lang/b)\n- [C]({host}/langgraph/c)\n- [D](https://other.com/lang/d)"
    pages = {f"{host}/llms.txt": (flat, "text/plain")}
    assert _toc_urls(monkeypatch, f"{host}/lang/", pages)[1] == [f"{host}/lang.md", f"{host}/lang/b"]
    assert len(_toc_urls(monkeypatch, f"{host}/none", pages)[1]) == 4

    pages = {
        f"{host}/llms.txt": (f"- [I]({host}/i.txt)\n- [J]({host}/j.txt)\n- [K](https://other.com/k.txt)", "text/plain"),
        f"{host}/i.txt": (flat, "text/plain"), f"{host}/j.txt": (flat, "text/plain"),
    }
    assert _toc_urls(monkeypatch, f"{host}/langgraph", pages) == ("llms_txt", [f"{host}/langgraph/c"])


@pytest.mark.parametrize("error", [None, httpx.TooManyRedirects("loop")])
def test_empty_indexes_fall_back_to_extensionless_html(monkeypatch, error):
    """Kayıtsız dizinler atlanır, dil seçicisi ve varlıklar uzantısız sayfalara karışmaz."""
    root = "https://docs.example.com/"
    html = '<a href="/de/" hreflang="">de</a><a href="/a/">A</a><a href="/b">B</a><a href="/x.zip">X</a>'
    pages = {f"{root}llms.txt": ("* [A](/a/)", "text/plain"), root: (html, "text/html")}
    inventory = b"# Sphinx inventory version 2\n# Project: X\n# Version: 1\n# zlib\n" + zlib.compress(b"")
    assert _toc_urls(monkeypatch, root, pages, inventory, error) == ("html", [f"{root}a/", f"{root}b"])


def test_html_site_ignores_extensionless_child_links(monkeypatch):
    """Kökü .html kullanan sitenin kapsamı uzantısız alt bağlantılarla genişlemez."""
    root = "https://docs.example.com/"
    pages = {root: ('<a href="a.html">A</a>', "text/html"), f"{root}a.html": ('<a href="/b/">B</a>', "text/html")}
    assert _toc_urls(monkeypatch, root, pages) == ("html", [f"{root}a.html"])
