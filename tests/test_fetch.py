import socket
from contextlib import nullcontext

import httpx
import pytest

from dokuders.mcp_server import fetch


@pytest.fixture(autouse=True)
def offline_transport(monkeypatch):
    """DNS ve HTTP işlemlerini ağ erişimi olmadan sınamak için yerel karşılıklarını kurar."""
    getaddrinfo = socket.getaddrinfo

    def resolve(host, port, **kwargs):
        address = "127.0.0.1" if host == "localhost" else host
        return getaddrinfo(address, port, flags=socket.AI_NUMERICHOST, **kwargs)

    def unexpected_request(*args, **kwargs):
        pytest.fail("An HTTP request was attempted")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpx, "stream", unexpected_request)


@pytest.mark.parametrize(
    "url, message",
    [
        ("file:///etc/passwd", "http"),
        ("http://127.0.0.1/", "127.0.0.1"),
        ("http://169.254.169.254/", "169.254.169.254"),
        ("http://localhost/", "127.0.0.1"),
    ],
)
def test_fetch_rejects_unsafe_urls(url, message):
    """Desteklenmeyen şemaların ve izin verilmeyen adreslerin istekten önce reddedildiğini doğrular."""
    with pytest.raises(ValueError, match=message):
        fetch.fetch_text(url)


def test_fetch_rejects_large_body_without_content_length(monkeypatch):
    """Content-Length yokken bile 5 MB'ı aşan yanıt gövdesinin reddedildiğini doğrular."""
    class LargeBody(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(6):
                yield b"x" * (1024 * 1024)

    response = httpx.Response(200, request=httpx.Request("GET", "https://8.8.8.8"), stream=LargeBody())
    monkeypatch.setattr(httpx, "stream", lambda *args, **kwargs: nullcontext(response))

    with pytest.raises(ValueError, match="5 MB"):
        fetch.fetch_text("https://8.8.8.8")


def test_fetch_bytes_rejects_metadata_address():
    """İkili indirmelerin de yerel metadata adresini engellediğini doğrular."""
    with pytest.raises(ValueError, match="169.254.169.254"):
        fetch.fetch_bytes("http://169.254.169.254/")
