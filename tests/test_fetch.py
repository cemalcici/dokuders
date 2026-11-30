"""MCP indirmesinin URL ve yanıt boyutu sınırlarını ağ erişimi olmadan sınar."""

import socket
from contextlib import nullcontext

import httpx
import pytest

from dokuders.mcp_server import fetch


@pytest.fixture(autouse=True)
def offline_transport(monkeypatch):
    """DNS ve HTTP işlemlerini ağ erişimi olmadan sınamak için yerel karşılıklarını kurar.

    F02'nin indirme kontrolleri gerçek DNS ve HTTP gerektirmez. Varsayılan
    transport, açıkça yanıt hazırlanmayan her HTTP isteğini test hatasına çevirir.

    Args:
        monkeypatch: DNS çözümleyicisini ve HTTP stream çağrısını geçici olarak değiştirir.
    """
    # Adres kayıtlarının biçimini korumak için gerçek çözümleyiciyi patch öncesinde sakla.
    getaddrinfo = socket.getaddrinfo

    def resolve(host, port, **kwargs):
        """DNS sorgusu yapmadan gerçek getaddrinfo biçiminde adres döndürür.

        Args:
            host: localhost veya sayısal IP adresi.
            port: getaddrinfo çağrısına iletilen port.
            **kwargs: Çağrının socket seçenekleri.

        Returns:
            Sayısal hedef için getaddrinfo adres kayıtları.

        Raises:
            socket.gaierror: Adres sayısal olarak çözümlenemezse.
        """
        # localhost davranışını korurken AI_NUMERICHOST ile ağ sorgusu yapılmasını önle.
        address = "127.0.0.1" if host == "localhost" else host
        return getaddrinfo(address, port, flags=socket.AI_NUMERICHOST, **kwargs)

    def unexpected_request(*args, **kwargs):
        """Adres denetimini geçen beklenmedik HTTP isteğinde testi durdurur."""
        pytest.fail("An HTTP request was attempted")

    # Yerel çözümlemeyi kullan ve HTTP'ye ulaşan beklenmedik çağrıları yakala.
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
    """Desteklenmeyen şemaların ve izin verilmeyen adreslerin istekten önce reddedildiğini doğrular.

    F02'de URL ve ilk hedefin adresi, HTTP bağlantısı açılmadan denetlenir.
    Fixture, isteğin bu denetimden kaçmasını test hatası yapar.

    Args:
        url: Reddedilmesi gereken hedef adres.
        message: Beklenen hata ayrıntısıyla eşleşen ifade.
    """
    with pytest.raises(ValueError, match=message):
        fetch.fetch_text(url)


def test_fetch_rejects_large_body_without_content_length(monkeypatch):
    """Content-Length yokken bile 5 MB'ı aşan yanıt gövdesinin reddedildiğini doğrular.

    F02 sınırı yanıt başlığından bağımsız olarak aktarım sırasında uygulanır.
    Yerel stream, indirilen toplamın sınırı geçmesini sağlar.

    Args:
        monkeypatch: HTTP çağrısı yerine kontrollü bir stream sağlar.
    """
    class LargeBody(httpx.SyncByteStream):
        """Content-Length gerektirmeden boyut sınırını aşan gövdeyi temsil eder."""
        def __iter__(self):
            """Boyut kontrolünün aktarım sırasında çalışması için altı adet 1 MiB parça üretir."""
            for _ in range(6):
                yield b"x" * (1024 * 1024)

    # Geçerli hedef ve başarılı durum, hatanın gövde boyutundan gelmesini sağlar.
    response = httpx.Response(200, request=httpx.Request("GET", "https://8.8.8.8"), stream=LargeBody())
    monkeypatch.setattr(httpx, "stream", lambda *args, **kwargs: nullcontext(response))

    with pytest.raises(ValueError, match="5 MB"):
        fetch.fetch_text("https://8.8.8.8")


def test_fetch_bytes_rejects_metadata_address():
    """İkili indirmelerin de yerel metadata adresini engellediğini doğrular."""
    with pytest.raises(ValueError, match="169.254.169.254"):
        fetch.fetch_bytes("http://169.254.169.254/")
