"""MkDocs navigasyonundan dil başına bir dizin ve ham Markdown sayfaları yayımlar."""

import re
from html import unescape
from pathlib import Path
from urllib.parse import quote

from mkdocs.plugins import event_priority
from mkdocs.structure.nav import Navigation

navigation: Navigation


@event_priority(-101)
def on_nav(nav, **kwargs):
    """i18n bölüm adlarını çevirdikten sonra etkin dilin navigasyonunu saklar."""
    global navigation
    navigation = nav


def _summary(html: str) -> str:
    """Dil geçişi atlandıktan sonra ilk paragrafın kısa düz metnini alır."""
    for paragraph in re.findall(r"<p>(.*?)</p>", html, flags=re.DOTALL):
        text = " ".join(unescape(re.sub(r"<[^>]+>", "", paragraph)).split())
        if text and text not in {"🇹🇷 Türkçe", "🇬🇧 English"}:
            return text if len(text) <= 200 else text[:199].rsplit(" ", 1)[0] + "…"
    return ""


def on_post_build(*, config):
    """i18n sonraki dile geçmeden etkin dilin kaynak dosyalarını yazar."""
    i18n = config.plugins["i18n"]
    destination = Path(config.site_dir)
    if not i18n.is_default_language_build:
        destination /= i18n.current_language

    lines = [f"# {config.site_name}", "", f"> {config.site_description}"]
    for section in navigation.items:
        lines.extend(["", f"## {section.title}", ""])
        for page in section.children:
            relative_path = page.file.norm_src_uri
            output = destination / relative_path
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(page.file.content_bytes)
            lines.append(f"- [{page.title}]({quote(relative_path)}): {_summary(page.content)}")

    (destination / "llms.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
