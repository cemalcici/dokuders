"""Sayfalara ve API yanıtlarına tarayıcı güvenlik başlıklarını ekler."""

import os
import re
from base64 import b64encode
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from reflex.constants import Dirs
from reflex.utils.prerequisites import get_web_dir
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_INLINE_SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script>", re.S)


def inline_script_hashes(static: Path) -> list[str]:
    """Derlenmiş sayfalardaki satır içi betiklerin CSP özetlerini çıkarır.

    Reflex sayfayı başlatan betikleri HTML'e gömer ve derlemeden sonra değiştirmez.
    Özet listesi bu betiklere izin verir, sonradan eklenen betikleri engeller.
    """
    scripts = {
        script for page in static.rglob("*.html")
        for script in _INLINE_SCRIPT.findall(page.read_text(encoding="utf-8")) if script
    }
    return sorted(f"'sha256-{b64encode(sha256(script.encode()).digest()).decode()}'" for script in scripts)


def content_security_policy(static: Path, api_url: str) -> str:
    """Yalnız kendi kaynağına ve arayüzün bağlandığı API adresine izin veren politikayı kurar.

    Emotion ve Radix stilleri çalışırken eklediği için satır içi stile izin verilir.
    KaTeX yazı tiplerinin bir bölümü `data:` adresiyle gelir.
    """
    url = urlsplit(api_url)
    connect = ["'self'"]
    if url.scheme in {"http", "https"}:
        connect += [f"{url.scheme}://{url.netloc}", f"{url.scheme.replace('http', 'ws')}://{url.netloc}"]
    return "; ".join([
        "default-src 'self'",
        " ".join(["script-src 'self'", *inline_script_hashes(static)]),
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self' data:",
        f"connect-src {' '.join(connect)}",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])


class SecurityHeaders:
    """API ve arayüz yanıtlarına aynı güvenlik başlıklarını yazar."""

    def __init__(self, app: ASGIApp, *, docs_paths: frozenset[str] = frozenset()):
        """Başlıkları bir kez kurar.

        Args:
            app: Sıradaki ASGI uygulaması.
            docs_paths: Betiklerini CDN'den yükleyen, yalnız geliştirmede açık sayfalar. CSP almazlar.
        """
        self.app = app
        self.docs_paths = docs_paths
        api_url = os.getenv("DOKUDERS_API_URL", "")
        self.csp = content_security_policy(get_web_dir() / Dirs.STATIC, api_url)
        self.headers = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"}
        # TLS ters vekilde bittiği için isteğin şeması değil, kurulumun açık adresi belirler.
        if api_url.startswith("https://"):
            self.headers["Strict-Transport-Security"] = "max-age=31536000"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """HTTP yanıtı başlarken başlıkları ekler, diğer bağlantıları olduğu gibi geçirir."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            """Yanıtın gövdesine dokunmadan başlıklarını tamamlar."""
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.update(self.headers)
                if scope["path"] not in self.docs_paths:
                    headers["Content-Security-Policy"] = self.csp
            await send(message)

        await self.app(scope, receive, send_with_headers)
