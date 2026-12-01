"""Kapsam kanıtlarını, müfredatı ve sözlüğü Radix bileşenleriyle gösterir."""

from dataclasses import dataclass
from urllib.parse import urlsplit

import reflex as rx

from dokuders.lessons.schemas import CoveredTopic, GlossaryEntry, MissingTopic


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
    """Belgeyi yalnız bir HTTP veya HTTPS bağlantısı olarak açar."""
    try:
        return value if value and urlsplit(value).scheme in {"http", "https"} else ""
    except ValueError:
        return ""


def page_link(page) -> rx.Component:
    """Belge başlığıyla yeni sekmede açılan bir bağlantı oluşturur."""
    return rx.cond(page.url != "", rx.link(page.title, href=page.url, is_external=True))


def covered_topic(topic: rx.Var[CoveredTopic]) -> rx.Component:
    """Kapsanan bir konunun başlık kanıtlarını ve dayanak sayfalarını gösterir."""
    return rx.vstack(
        rx.text(topic.topic, weight="bold"),
        rx.text(topic.evidence.join(" · "), size="2", color_scheme="gray"),
        rx.flex(rx.foreach(topic.pages, page_link), gap="3", wrap="wrap"),
        spacing="1",
    )


def missing_topic(topic: rx.Var[MissingTopic]) -> rx.Component:
    """Dokümanda bulunamayan konuyu taranan yerlerle birlikte gösterir."""
    return rx.vstack(
        rx.text(topic.topic, weight="bold"),
        rx.text("İncelenen yerler · ", topic.checked.join(" · "), size="2", color_scheme="gray"),
        spacing="1",
    )


def module_card(module: rx.Var[ModuleView]) -> rx.Component:
    """Sıralı dersleri, belge bağlantılarını ve yükleme durumunu gösterir."""
    return rx.card(
        rx.vstack(
            rx.flex(
                rx.heading(module.title, size="4"),
                rx.cond(module.ingested, rx.badge("yüklendi", color_scheme="green")),
                align="center", gap="3", wrap="wrap",
            ),
            rx.text(module.summary),
            rx.box(
                rx.foreach(module.lessons, lambda lesson: rx.el.li(lesson)),
                as_="ol", margin="0", padding_left="1.4rem",
            ),
            rx.flex(rx.foreach(module.pages, page_link), gap="3", wrap="wrap"),
            align="stretch", spacing="3",
        ),
        width="100%",
    )


def glossary_row(entry: rx.Var[GlossaryEntry]) -> rx.Component:
    """Sözlük tablosunun bir terimini, açıklamasını ve varsa kaynağını gösterir."""
    return rx.table.row(
        rx.table.row_header_cell(entry.term),
        rx.table.cell(entry.explanation),
        rx.table.cell(rx.cond(entry.source_url, rx.link("Belge", href=entry.source_url.to(str), is_external=True))),
    )


def glossary_table(entries: rx.Var[list[GlossaryEntry]]) -> rx.Component:
    """Terim sözlüğünü kaynak sütunuyla birlikte gösterir."""
    return rx.cond(
        entries.length() > 0,
        rx.vstack(
            rx.heading("Sözlük", size="5"),
            rx.table.root(
                rx.table.header(rx.table.row(
                    rx.table.column_header_cell("Terim"),
                    rx.table.column_header_cell("Açıklama"),
                    rx.table.column_header_cell("Kaynak"),
                )),
                rx.table.body(rx.foreach(entries, glossary_row)),
                variant="surface", width="100%",
            ),
            align="stretch", width="100%",
        ),
    )
