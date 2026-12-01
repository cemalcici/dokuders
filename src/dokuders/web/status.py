"""Durum sayfasında API, MCP ve Phoenix erişimini gösterir."""

import asyncio

import httpx
import reflex as rx

from dokuders import config
from dokuders.api.main import database_health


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


def status_card(name: str, value: rx.Var[str]) -> rx.Component:
    """Bir servisin adını ve son sağlık sonucunu gösterir."""
    return rx.card(
        rx.vstack(
            rx.text(name, weight="bold"),
            rx.badge(
                rx.cond(value == "ok", "Hazır", value),
                color_scheme=rx.cond(value == "ok", "green", "gray"),
            ),
            spacing="2", align="start",
        ),
    )


def page() -> rx.Component:
    """Durum başlığıyla dört sağlık sonucunu gösterir."""
    return rx.vstack(
        rx.heading("Durum", size="8", as_="h1"),
        rx.grid(
            status_card("API", StatusState.api),
            status_card("Veritabanı", StatusState.database),
            status_card("MCP", StatusState.mcp),
            status_card("Phoenix", StatusState.phoenix),
            columns=rx.breakpoints(initial="1", xs="2"), gap="3", width="100%",
        ),
        align="stretch", spacing="5", width="100%",
    )
