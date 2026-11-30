"""HTML belgelerini ders kaynakları ve Markdown chunking için hazırlar."""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
from markdownify import markdownify

# Sphinx temasına özgü içerikten genel HTML kapsayıcılarına doğru ilerle.
_CONTENT_SELECTORS = ("article.bd-article", "[role=main]", "div#content", "main", "article", "body")
# Tema kontrolleri ve notebook hücre numaraları metne veya sahte kod bloklarına dönüşmesin.
_NOISE = (
    "script, style, nav, header, footer, aside, form, button, a.headerlink, .copybtn, "
    ".breadcrumb, .search-modal, [role=search], .nbinput .prompt, .nboutput .prompt"
)


def _code_language(pre: Tag) -> str:
    """Örneklerin dilini, kod bloğuna en yakın HTML sınıfından taşır.

    F04'te farklı temaların dil etiketlerini korumak için sınıfı pre, doğrudan
    code ve üst öğelerde arar. Notebook örneklerini Python olarak etiketler.

    Args:
        pre: markdownify tarafından verilen HTML kod bloğu.

    Returns:
        Markdown fence dil etiketi veya etiket bulunamazsa boş metin.
    """
    # Bloğa özgü sınıflar, dış kapsayıcının genel sınıflarından önce gelsin.
    for tag in (pre, *pre.find_all("code", recursive=False), *pre.parents):
        for class_name in tag.get("class", []):
            if class_name.startswith(("highlight-", "language-")):
                language = class_name.split("-", 1)[1]
                # IPython örnekleri Python etiketiyle kullanılabilir, none ise etiketsizdir.
                if language in {"ipython", "ipython3"}:
                    return "python"
                return "" if language == "none" else language
    return ""


def html_to_markdown(html: str, page_url: str) -> str:
    """Gezinme öğelerini ayıklar, kaynak bağlantılarını ve kod bloklarını dersler için korur.

    F04, HTML kaynaklarını F03'ün Markdown chunking hattına bağlar. ATX
    başlıkları bölüm yolunu, dil etiketli fence'ler kod örneklerini taşır.

    Args:
        html: İndirilen HTML belgesi.
        page_url: Göreli bağlantıların çözüleceği belge adresi.

    Returns:
        Başlıkları, örnekleri ve mutlak bağlantıları içeren Markdown metni.

    Raises:
        ValueError: Bir bağlantı URL olarak ayrıştırılamazsa.
    """
    # Önce ana içeriği seçerek sayfanın dış menülerini ve tema iskeletini kapsamdan çıkar.
    soup = BeautifulSoup(html, "html.parser")
    content = next((match for selector in _CONTENT_SELECTORS if (match := soup.select_one(selector))), soup)

    # Ana kapsayıcı içinde kalabilen kontrollerin chunk'lara karışmasını önle.
    for tag in content.select(_NOISE):
        tag.decompose()
    # Bağlantı ve görseller, belge kendi sitesinden ayrıldıktan sonra da çözülebilsin.
    for tag in content.select("[href], [src]"):
        for attr in ("href", "src"):
            if tag.has_attr(attr):
                tag[attr] = urljoin(page_url, tag[attr])

    # ATX başlıkları ve fence dilini koruyarak mevcut Markdown splitter'ını kullan.
    markdown = markdownify(str(content), heading_style="ATX", code_language_callback=_code_language)
    # Dönüştürmenin ürettiği uzun boşluk dizilerini kısalt ve paragraf ayrımını koru.
    return re.sub(r"\n(?:[ \t]*\n){3,}", "\n\n\n", markdown).strip()
