"""Kapsam kanıtlarını, müfredatı ve sözlüğü Radix bileşenleriyle gösterir."""

from dataclasses import dataclass
from urllib.parse import urlsplit

import reflex as rx

from dokuders.lessons.schemas import CoveredTopic, GlossaryEntry, MissingTopic
from dokuders.web.ui import alert, chip, section_title


@dataclass
class PageLink:
    """Belge bağlantısının ekranda kullanılan başlığını ve adresini taşır."""

    title: str
    url: str


@dataclass
class ModuleView:
    """Önerilen ve hazır modülleri tek görünümde birleştirir."""

    title: str
    summary: str
    lessons: list[str]
    pages: list[PageLink]
    ingested: bool


def document_url(value: str | None) -> str:
    """Belgeyi yalnız bir HTTP veya HTTPS bağlantısı olarak açar.

    dbt'nin llms.txt adresleri ham Markdown (`.md`) döndürür; öğrenciye aynı
    sayfanın HTML hali gösterilir. Saklanan adres değişmez, çünkü arama ve
    kaynak eşleştirmesi `.md` adresiyle çalışır.

    Args:
        value: Kayıtlı belge adresi.

    Returns:
        Tarayıcıda açılacak güvenli adres, uygun değilse boş metin.
    """
    try:
        parts = urlsplit(value) if value else None
    except ValueError:
        return ""
    if parts is None or parts.scheme not in {"http", "https"}:
        return ""
    # shortcut: Yalnız dbt'nin `.md` kuralı biliniyor, başka llms.txt kaynağı eklenirse eşlemeyi kaynağa taşı.
    if parts.hostname == "docs.getdbt.com" and parts.path.endswith(".md"):
        return parts._replace(path=parts.path.removesuffix(".md")).geturl()
    return value


def page_link(page) -> rx.Component:
    """Belge başlığıyla yeni sekmede açılan bir kaynak etiketi oluşturur."""
    return rx.cond(page.url != "", chip(page.title, icon="file-text", href=page.url))


def covered_topic(topic: rx.Var[CoveredTopic]) -> rx.Component:
    """Kapsanan bir konunun başlık kanıtlarını ve dayanak sayfalarını gösterir."""
    return rx.flex(
        rx.flex(
            rx.icon("circle-check", size=16, color="var(--green-11)", aria_hidden="true", flex_shrink="0"),
            rx.text(topic.topic, weight="bold", size="2"),
            spacing="2", align="center",
        ),
        rx.flex(
            rx.foreach(topic.evidence, lambda item: chip(item, icon="quote")),
            rx.foreach(topic.pages, page_link),
            spacing="2", wrap="wrap", padding_left="1.5rem",
        ),
        direction="column", spacing="2",
    )


def missing_topic(topic: rx.Var[MissingTopic]) -> rx.Component:
    """Dokümanda bulunamayan konuyu taranan yerlerle birlikte gösterir."""
    return rx.flex(
        rx.flex(
            rx.icon("circle-minus", size=16, color="var(--amber-11)", aria_hidden="true", flex_shrink="0"),
            rx.text(topic.topic, weight="bold", size="2"),
            spacing="2", align="center",
        ),
        rx.flex(
            rx.text("İncelenen yerler", size="1", color_scheme="gray"),
            rx.foreach(topic.checked, lambda item: chip(item, icon="search")),
            spacing="2", wrap="wrap", align="center", padding_left="1.5rem",
        ),
        direction="column", spacing="2",
    )


def coverage_column(title: str, icon: str, tone: str, items, render, empty: str) -> rx.Component:
    """Kapsam raporunun bir sütununu başlık, sayaç ve maddelerle çizer."""
    return rx.card(
        rx.flex(
            rx.flex(
                rx.icon(icon, size=18, color=f"var(--{tone}-11)", aria_hidden="true"),
                rx.heading(title, as_="h3", size="3"),
                rx.badge(items.length(), color_scheme=tone, radius="full"),
                spacing="2", align="center",
            ),
            rx.cond(
                items.length() > 0,
                rx.flex(rx.foreach(items, render), direction="column", spacing="4"),
                rx.text(empty, size="2", color_scheme="gray"),
            ),
            direction="column", spacing="4",
        ),
        size="2", border_top=f"3px solid var(--{tone}-9)",
    )


def coverage_report(covered, missing, notes) -> rx.Component:
    """Kapsanan ve dokümanda olmayan konuları yan yana, notu altta gösterir."""
    return rx.flex(
        section_title("Kapsam raporu", "file-search"),
        rx.grid(
            coverage_column("Kapsanan", "circle-check", "green", covered, covered_topic, "Kapsanan konu yok."),
            coverage_column("Dokümanda yok", "circle-minus", "amber", missing, missing_topic,
                            "Dokümanda eksik konu bulunmadı."),
            columns=rx.breakpoints(initial="1", md="2"), spacing="4",
        ),
        rx.cond(notes != "", alert(notes, tone="gray", icon="info", role="note")),
        direction="column", spacing="3",
    )


def module_card(module: rx.Var[ModuleView], index: rx.Var[int]) -> rx.Component:
    """Sıralı dersleri, belge bağlantılarını ve yükleme durumunu gösterir."""
    return rx.card(
        rx.flex(
            rx.center(index + 1, class_name="dd-step-dot", background="var(--accent-a3)", color="var(--accent-11)"),
            rx.flex(
                rx.flex(
                    rx.heading(module.title, as_="h3", size="4"),
                    rx.cond(module.ingested, rx.badge(rx.icon("check", size=12), "yüklendi", color_scheme="green",
                                                      radius="full")),
                    align="center", spacing="2", wrap="wrap",
                ),
                rx.text(module.summary, size="2", color_scheme="gray"),
                rx.el.ol(
                    rx.foreach(module.lessons, lambda lesson, number: rx.el.li(
                        rx.flex(
                            rx.text(number + 1, size="1", weight="bold", color="var(--gray-11)", min_width="1.25rem"),
                            rx.text(lesson, size="2"),
                            spacing="2",
                        ),
                    )),
                    style={"listStyle": "none", "margin": 0, "padding": 0, "display": "grid", "gap": "0.4rem"},
                ),
                rx.cond(module.pages.length() > 0,
                        rx.flex(rx.foreach(module.pages, page_link), spacing="2", wrap="wrap")),
                direction="column", spacing="3", flex="1", min_width="0",
            ),
            spacing="3",
        ),
        size="2", width="100%",
    )


def glossary_row(entry: rx.Var[GlossaryEntry]) -> rx.Component:
    """Sözlük tablosunun bir terimini, açıklamasını ve varsa kaynağını gösterir."""
    return rx.table.row(
        rx.table.row_header_cell(rx.code(entry.term, variant="ghost", weight="bold"), white_space="nowrap"),
        rx.table.cell(entry.explanation),
        rx.table.cell(rx.cond(
            entry.source_url,
            rx.link(rx.icon("external-link", size=14, aria_hidden="true"), "Belge",
                    href=entry.source_url.to(str), is_external=True, size="2"),
        )),
        align="center",
    )


def glossary_table(entries: rx.Var[list[GlossaryEntry]]) -> rx.Component:
    """Terim sözlüğünü kaynak sütunuyla birlikte gösterir."""
    return rx.cond(
        entries.length() > 0,
        rx.flex(
            section_title("Sözlük", "book-a", rx.badge(entries.length(), " terim", radius="full", color_scheme="gray")),
            rx.box(
                rx.table.root(
                    rx.table.header(rx.table.row(
                        rx.table.column_header_cell("Terim"),
                        rx.table.column_header_cell("Açıklama"),
                        rx.table.column_header_cell("Kaynak", width="6rem"),
                    )),
                    rx.table.body(rx.foreach(entries, glossary_row)),
                    variant="surface", width="100%", size="2",
                ),
                overflow_x="auto",
            ),
            direction="column", spacing="3", width="100%",
        ),
    )
