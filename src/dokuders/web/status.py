"""Durum sayfasında API, MCP ve Phoenix erişimini gösterir."""

import asyncio

import httpx
import reflex as rx

from dokuders import config
from dokuders.api.main import database_health
from dokuders.web.ui import page_container, page_header


async def probe(url: str) -> str:
    """Bir servis sağlık adresini kısa süre içinde denetler."""
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            response = await client.get(url)
        return "ok" if response.is_success else f"HTTP {response.status_code}"
    except (httpx.HTTPError, ValueError):
        return "erişilemiyor"


class StatusState(rx.State):
    """Servislerin son sağlık sorgusunun sonucunu taşır."""

    api: str = "Sorgulanıyor…"
    database: str = "Sorgulanıyor…"
    mcp: str = "Sorgulanıyor…"
    phoenix: str = "Sorgulanıyor…"

    @rx.event
    async def load(self):
        """API'nin veritabanı denetimini ve servis sağlık sorgularını çalıştırır."""
        database, self.mcp, self.phoenix = await asyncio.gather(
            asyncio.to_thread(database_health),
            probe(str(httpx.URL(config.MCP_URL).copy_with(path="/health", query=None))),
            probe(f"{config.PHOENIX_URL.rstrip('/')}/healthz"),
        )
        self.api = database["status"]
        self.database = database["db"]


def status_card(name: str, icon: str, description: str, value: rx.Var[str]) -> rx.Component:
    """Bir servisin adını, görevini ve son sağlık sonucunu gösterir."""
    ok = value == "ok"
    waiting = value == "Sorgulanıyor…"
    return rx.card(
        rx.flex(
            rx.center(rx.icon(icon, size=18, aria_hidden="true"), width="2.5rem", height="2.5rem", flex_shrink="0",
                      border_radius="var(--radius-3)", background="var(--accent-a3)", color="var(--accent-11)"),
            rx.flex(
                rx.text(name, weight="bold"),
                rx.text(description, size="1", color_scheme="gray"),
                direction="column", spacing="1", flex="1", min_width="0",
            ),
            rx.badge(
                rx.cond(waiting, rx.spinner(size="1"), rx.icon(rx.cond(ok, "circle-check", "circle-x"), size=12)),
                rx.cond(ok, "Hazır", value),
                color_scheme=rx.cond(ok, "green", rx.cond(waiting, "gray", "red")), radius="full", size="2",
            ),
            spacing="3", align="center",
        ),
        size="2",
    )


def page() -> rx.Component:
    """Durum başlığıyla dört sağlık sonucunu gösterir."""
    return page_container(
        page_header("Durum", "Uygulamanın bağlı olduğu servislerin anlık sağlık sonucu.", "Sistem", "activity"),
        rx.grid(
            status_card("API", "server", "FastAPI rotaları", StatusState.api),
            status_card("Veritabanı", "database", "PostgreSQL", StatusState.database),
            status_card("MCP", "plug", "Doküman araçları · get_toc, fetch_page", StatusState.mcp),
            status_card("Phoenix", "chart-line", "Trace ve değerlendirme", StatusState.phoenix),
            columns=rx.breakpoints(initial="1", sm="2"), spacing="3", width="100%",
        ),
        rx.flex(
            rx.button(rx.icon("refresh-cw", size=14), "Yeniden sorgula", variant="soft", on_click=StatusState.load),
        ),
    )
