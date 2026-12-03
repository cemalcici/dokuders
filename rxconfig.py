"""Reflex'in modülünü, yayın adresini ve URL öneklerini yapılandırır."""

import os

import reflex as rx

config = rx.Config(
    app_name="dokuders",
    app_module_import="dokuders.web.app",
    frontend_path=os.getenv("DOKUDERS_FRONTEND_PATH", ""),
    backend_path=os.getenv("DOKUDERS_BACKEND_PATH", ""),
    deploy_url=os.getenv("DOKUDERS_DEPLOY_URL") or None,
    telemetry_enabled=False,
    show_built_with_reflex=False,
    plugins=[rx.plugins.RadixThemesPlugin(theme=rx.theme(accent_color="teal", gray_color="slate", radius="medium"))],
    disable_plugins=[rx.plugins.SitemapPlugin],
    # Oturum bağlamı ve arka uca özel değerler diske yazılmaz.
    state_manager_mode=rx.constants.StateManagerMode.MEMORY,
    # Bellek yöneticisi de bu süreyi kullanır: 30 dk işlem olmayan sekmenin state'i (oturum ve BYOK
    # anahtarı dahil) bellekten bırakılır. Varsayılan 1 saattir; gizlilik metni bu değere dayanır.
    redis_token_expiration=30 * 60,
    **({"api_url": api_url} if (api_url := os.getenv("DOKUDERS_API_URL")) else {}),
)
