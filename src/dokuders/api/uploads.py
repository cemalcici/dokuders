"""Gelen isteklerde istemci adresini ayıklar ve Reflex yüklemelerini sınırlar."""

from starlette.formparsers import MultiPartParser
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from dokuders.api.background import MAX_MULTIPART_BYTES, RequestTooLarge, limited_body


_CLIENT_ADDRESS_HEADERS = {b"forwarded", b"x-forwarded-for", b"x-real-ip", b"cf-connecting-ip", b"true-client-ip"}


class PublicRequests:
    """İstemci adresini Reflex State'ine geçirmez ve yükleme gövdesini sınırlar.

    Gövdeyi önce doğrulamak, parçalı yüklemenin sınırı aştığını fark etmeden
    Reflex'in olay işleyicisini başlatmasını önler. HTTP dışındaki bağlantılar
    ve diğer rotalar gövde okunmadan geçirilir.
    """

    def __init__(self, app: ASGIApp, *, path: str):
        """Hedef rotayı kaydeder ve kabul edilen dosyaların bellekte kalmasını sağlar."""
        self.app = app
        self.path = path
        # Reflex'in standart Starlette ayrıştırıcısı varsayılan 1 MB'tan sonra diske taşır.
        MultiPartParser.spool_max_size = max(MultiPartParser.spool_max_size, MAX_MULTIPART_BYTES)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Yalnız yükleme isteğini okuyup boyutu aşıldığında Türkçe 413 verir."""
        if scope["type"] in {"http", "websocket"}:
            scope = {
                **scope,
                "headers": [(name, value) for name, value in scope["headers"] if name not in _CLIENT_ADDRESS_HEADERS],
            }
            scope.pop("client", None)
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"].rstrip("/") != self.path:
            await self.app(scope, receive, send)
            return

        body = bytearray()
        try:
            async for chunk in limited_body(Request(scope, receive), MAX_MULTIPART_BYTES):
                body.extend(chunk)
        except ClientDisconnect:
            return
        except RequestTooLarge as error:
            await JSONResponse({"detail": str(error)}, status_code=413)(scope, receive, send)
            return

        async def replay():
            """Doğrulanmış gövdeyi bir kez iletir, sonraki okumaları bağlantıya bırakır."""
            nonlocal body
            if body is None:
                return await receive()
            data = bytes(body)
            body = None
            return {"type": "http.request", "body": data, "more_body": False}

        await self.app(scope, replay, send)
