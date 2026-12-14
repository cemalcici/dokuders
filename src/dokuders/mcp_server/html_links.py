"""Sayfa dizini yayımlamayan sitelerde belge bağlantılarıyla kapsam keşfi sağlar."""

from posixpath import normpath
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup


def parse_html_links(html: str, page_url: str) -> dict:
    """Sayfa bağlantılarını menü başlıklarıyla etiketler, böylece bölüm filtresi HTML'de de çalışır.

    F04'teki HTML fallback, dizin yayımlamayan Jekyll sitelerinde verilen
    sayfanın menüsünden kapsam çıkarır. Sonuç aynı dokümantasyon diziniyle
    sınırlıdır ve menüdeki ilk karşılaşma sırasını korur. Uzantısız adresler
    yalnız sayfada hiç `.html` bağlantısı yoksa kullanılır.

    Args:
        html: Bağlantıları çıkarılacak HTML metni.
        page_url: Göreli URL'lerin ve dokümantasyon dizininin tabanı.

    Returns:
        Sayfa başlığı ile bölüm, başlık, URL ve boş özet taşıyan kayıtlar.

    Raises:
        ValueError: Başlangıç URL'si ayrıştırılamazsa.
    """
    # Kapsamı karşılaştırmadan önce sayfa içi hedefi ve dizin yolundaki kaçışları çöz.
    soup = BeautifulSoup(html, "html.parser")
    page_url, _ = urldefrag(page_url)
    directory = urlsplit(urljoin(page_url, "."))
    directory_path = normpath(unquote(directory.path)).rstrip("/") + "/"
    entries, extensionless = {}, {}
    # hreflang taşıyan bağlantılar dil seçicisidir, aynı belgelerin çevirilerine gider.
    for link in soup.select("a[href]:not([hreflang])"):
        # Başlıksız ve sayfa içi bağlantılar keşif listesinde ayrı bir belgeyi temsil etmez.
        href = link["href"].strip()
        title = link.get_text(" ", strip=True)
        if not href or href.startswith("#") or not title:
            continue
        # Fragment'ı atarak aynı sayfanın ayrı anchor'larını tek URL altında topla.
        try:
            url, _ = urldefrag(urljoin(page_url, href))
            target = urlsplit(url)
        except ValueError:
            continue
        # Harici, dizin dışı ve yinelenen bağlantıları eleyerek menü kapsamını koru.
        if (
            target.scheme not in {"http", "https"}
            or target.hostname != directory.hostname
            or not normpath(unquote(target.path)).startswith(directory_path)
            or url == page_url
        ):
            continue
        # Dosya uzantısı olan diğer hedefler (görsel, arşiv, betik) belge sayfası değildir.
        if target.path.endswith(".html"):
            pages = entries
        elif "." not in target.path.rsplit("/", 1)[-1]:
            pages = extensionless
        else:
            continue
        if url in pages:
            continue
        # Menü grubu varsa onu get_toc bölüm filtresine taşı.
        dropdown = link.find_parent(class_="dropdown")
        toggle = dropdown.select_one(".dropdown-toggle") if dropdown else None
        pages[url] = {
            "section": toggle.get_text(" ", strip=True) if toggle else "",
            "title": title,
            "url": url,
            "summary": "",
        }

    # HTML'de de diğer adapter'ların ortak başlık ve kayıt sözleşmesini kullan.
    return {
        "title": soup.title.get_text(strip=True) if soup.title else "",
        "entries": list((entries or extensionless).values()),
    }
