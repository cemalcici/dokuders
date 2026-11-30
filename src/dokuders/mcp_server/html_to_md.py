"""HTML belgelerini ders kaynakları ve Markdown chunking için hazırlar."""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
from markdownify import markdownify

_CONTENT_SELECTORS = ("article.bd-article", "[role=main]", "div#content", "main", "article", "body")
_NOISE = (
    "script, style, nav, header, footer, aside, form, button, a.headerlink, .copybtn, "
    ".breadcrumb, .search-modal, [role=search], .nbinput .prompt, .nboutput .prompt"
)


def _code_language(pre: Tag) -> str:
    """Örneklerin dilini, kod bloğuna en yakın HTML sınıfından taşır."""
    for tag in (pre, *pre.find_all("code", recursive=False), *pre.parents):
        for class_name in tag.get("class", []):
            if class_name.startswith(("highlight-", "language-")):
                language = class_name.split("-", 1)[1]
                if language in {"ipython", "ipython3"}:
                    return "python"
                return "" if language == "none" else language
    return ""


def html_to_markdown(html: str, page_url: str) -> str:
    """Gezinme öğelerini ayıklar, kaynak bağlantılarını ve kod bloklarını dersler için korur."""
    soup = BeautifulSoup(html, "html.parser")
    content = next((match for selector in _CONTENT_SELECTORS if (match := soup.select_one(selector))), soup)

    for tag in content.select(_NOISE):
        tag.decompose()
    for tag in content.select("[href], [src]"):
        for attr in ("href", "src"):
            if tag.has_attr(attr):
                tag[attr] = urljoin(page_url, tag[attr])

    markdown = markdownify(str(content), heading_style="ATX", code_language_callback=_code_language)
    return re.sub(r"\n(?:[ \t]*\n){3,}", "\n\n\n", markdown).strip()
