"""Sayfa dizini yayımlamayan sitelerde belge bağlantılarıyla kapsam keşfi sağlar."""

from posixpath import normpath
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup


def parse_html_links(html: str, page_url: str) -> dict:
    """Sayfa bağlantılarını menü başlıklarıyla etiketler, böylece bölüm filtresi HTML'de de çalışır."""
    soup = BeautifulSoup(html, "html.parser")
    page_url, _ = urldefrag(page_url)
    directory = urlsplit(urljoin(page_url, "."))
    directory_path = normpath(unquote(directory.path)).rstrip("/") + "/"
    entries = {}
    # shortcut: yalnız verilen sayfanın bağlantıları; Jekyll sitesinin tamamı taranmıyor
    for link in soup.select("a[href]"):
        href = link["href"].strip()
        title = link.get_text(" ", strip=True)
        if not href or href.startswith("#") or not title:
            continue
        try:
            url, _ = urldefrag(urljoin(page_url, href))
            target = urlsplit(url)
        except ValueError:
            continue
        if (
            target.scheme not in {"http", "https"}
            or target.hostname != directory.hostname
            or not normpath(unquote(target.path)).startswith(directory_path)
            or not target.path.endswith(".html")
            or url == page_url
            or url in entries
        ):
            continue
        dropdown = link.find_parent(class_="dropdown")
        toggle = dropdown.select_one(".dropdown-toggle") if dropdown else None
        entries[url] = {
            "section": toggle.get_text(" ", strip=True) if toggle else "",
            "title": title,
            "url": url,
            "summary": "",
        }

    return {"title": soup.title.get_text(strip=True) if soup.title else "", "entries": list(entries.values())}
