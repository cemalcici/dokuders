"""MCP indirmesinin URL, süre ve yanıt boyutu sınırlarını ağsız sınar."""

import asyncio
import socket
import ssl
from threading import Event
from types import SimpleNamespace

import httpcore
import httpx
import pytest

from dokuders.mcp_server import fetch


@pytest.fixture(autouse=True)
def offline_transport(monkeypatch):
    """DNS ve HTTP işlemlerini ağ erişimi olmadan sınamak için yerel karşılıklarını kurar.

    F02'nin indirme kontrolleri gerçek DNS ve HTTP gerektirmez. Varsayılan
    ağ backend'i, açıkça yanıt hazırlanmayan her TCP bağlantısını test hatasına çevirir.

    Args:
        monkeypatch: DNS çözümleyicisini ve TCP bağlantısını geçici olarak değiştirir.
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
        # Sayısal takma adların yorumu işletim sistemine göre değişebilir.
        address = {"localhost": "127.0.0.1", "2130706433": "127.0.0.1", "0x7f.1": "127.0.0.1"}.get(host, host)
        return getaddrinfo(address, port, flags=socket.AI_NUMERICHOST, **kwargs)

    async def unexpected_request(*args, **kwargs):
        """Adres denetimini geçen beklenmedik HTTP isteğinde testi durdurur."""
        pytest.fail("An HTTP request was attempted")

    # Yerel çözümlemeyi kullan ve HTTP'ye ulaşan beklenmedik çağrıları yakala.
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", unexpected_request)


@pytest.fixture
def scripted_http(monkeypatch):
    """HTTPX'in gerçek HTTP ve TLS kurulumunu ağsız TCP akışlarıyla gözlemler.

    Her bağlantı sıradaki ham HTTP yanıtını alır. TCP hedefi, TLS adı ve
    gönderilen HTTP başlıkları kaydedilir. Kuyruk bitince bağlantı yasaktır.

    Returns:
        Yanıt kuyruğu ile sırasıyla TCP, TLS ve HTTP yazma kayıtları.
    """
    responses, connections, tls_names, writes = [], [], [], []

    class Stream(httpcore.AsyncNetworkStream):
        """TCP ve TLS uygulamasını atlayıp HTTP/1.1 baytlarını bellekte taşır."""

        def __init__(self, response):
            """Ayrı bağlantının okunacak yanıtını saklar."""
            self.response = response

        async def read(self, max_bytes, timeout=None):
            """Akıştan en çok istenen sayıda bayt döndürür ve okunan kısmı düşürür."""
            chunk, self.response = self.response[:max_bytes], self.response[max_bytes:]
            return chunk

        async def write(self, buffer, timeout=None):
            """HTTP istek satırının ve başlıklarının incelenebilmesi için baytları saklar."""
            if buffer:
                writes.append(buffer)

        async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            """Ağ el sıkışması yerine sertifika doğrulama ayarlarını ve beklenen adı denetler."""
            assert ssl_context.check_hostname
            assert ssl_context.verify_mode == ssl.CERT_REQUIRED
            tls_names.append(server_hostname)
            return self

        async def aclose(self):
            """Bellekteki akışı kapatır."""
            self.response = b""

    async def connect(backend, host, port, **kwargs):
        """TCP'ye iletilen hedefi kaydeder ve yalnız hazırlanmış yanıtları sunar."""
        assert responses, "Beklenmedik TCP bağlantısı"
        connections.append((host, port))
        return Stream(responses.pop(0))

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    return responses, connections, tls_names, writes


@pytest.mark.parametrize(
    "url, message",
    [
        ("file:///etc/passwd", "http"),
        ("https://8.8.8.8:8443/", "port"),
        ("http://8.8.8.8:0/", "port"),
        ("http://127.0.0.1/", "^URL host is not allowed$"),
        ("http://0.0.0.0/", "^URL host is not allowed$"),
        ("http://[::1]/", "^URL host is not allowed$"),
        ("http://10.0.0.1/", "^URL host is not allowed$"),
        ("http://172.16.0.1/", "^URL host is not allowed$"),
        ("http://172.31.255.254/", "^URL host is not allowed$"),
        ("http://169.254.169.254/", "^URL host is not allowed$"),
        ("http://100.64.0.1/", "^URL host is not allowed$"),
        ("http://224.0.0.1/", "^URL host is not allowed$"),
        ("http://[fe80::1]/", "^URL host is not allowed$"),
        ("http://[fec0::1]/", "^URL host is not allowed$"),
        ("http://[::ffff:8.8.8.8]/", "^URL host is not allowed$"),
        ("http://[64:ff9b::808:808]/", "^URL host is not allowed$"),
        ("http://[64:ff9b:1::808:808]/", "^URL host is not allowed$"),
        ("http://localhost/", "^URL host is not allowed$"),
        ("http://2130706433/", "^URL host is not allowed$"),
        ("http://0x7f.1/", "^URL host is not allowed$"),
        ("http://does-not-resolve.example/", "^URL host is not allowed$"),
    ],
)
def test_fetch_rejects_unsafe_urls(url, message):
    """Desteklenmeyen şemaların ve izin verilmeyen adreslerin istekten önce reddedildiğini doğrular.

    URL ve hedefin adresi HTTP bağlantısı açılmadan denetlenir.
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
    class LargeBody(httpx.AsyncByteStream):
        """Content-Length gerektirmeden boyut sınırını aşan gövdeyi temsil eder."""
        async def __aiter__(self):
            """Boyut kontrolünün aktarım sırasında çalışması için altı adet 1 MiB parça üretir."""
            for _ in range(6):
                yield b"x" * (1024 * 1024)

    # Geçerli hedef ve başarılı durum, hatanın gövde boyutundan gelmesini sağlar.
    async def respond(transport, request):
        """Doğrulanmış URL'ye boyut başlığı olmadan akış yanıtı döndürür."""
        return httpx.Response(200, request=request, stream=LargeBody())

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)

    with pytest.raises(ValueError, match="5 MB"):
        fetch.fetch_text("https://8.8.8.8")


def test_fetch_bytes_rejects_metadata_address(caplog):
    """İkili indirmede engellenen adresin yalnız sunucu günlüğüne yazıldığını doğrular."""
    with pytest.raises(ValueError, match="^URL host is not allowed$"):
        fetch.fetch_bytes("http://169.254.169.254/")
    assert "169.254.169.254" in caplog.text


@pytest.mark.parametrize(
    "location, message",
    [
        ("http://169.254.169.254/", "^URL host is not allowed$"),
        ("http://postgres/", "^URL host is not allowed$"),
        ("http://8.8.8.8:private/", "^Invalid redirect URL$"),
        ("http://8.8.8.8:8080/", "port"),
        ("ftp://8.8.8.8/", "http or https"),
    ],
)
def test_fetch_rejects_unsafe_redirect_before_connecting(monkeypatch, scripted_http, location, message):
    """Bir dış sunucudan gelen Location için bağlantıdan önce aynı kuralları uygular.

    PostgreSQL adı hem genel hem de Docker iç ağından bir kayıt döndürür.
    Tek bir sakıncalı kayıt bile ikinci TCP bağlantısını engellemelidir.
    """
    resolve_numeric = socket.getaddrinfo

    def resolve(host, port, **kwargs):
        """İç servis adını karışık adres kayıtlarına, diğer adları sayısal adreslere çözer."""
        ips = ("8.8.4.4", "172.18.0.2") if host == "postgres" else (host,)
        return [record for ip in ips for record in resolve_numeric(ip, port, **kwargs)]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    responses, connections, _, _ = scripted_http
    responses.append(f"HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\n\r\n".encode())

    with pytest.raises(ValueError, match=message):
        fetch.fetch_text("https://8.8.8.8/")
    assert connections == [("8.8.8.8", 443)]


@pytest.mark.parametrize("redirect", [None, "/son", "https://next.example/son"])
def test_fetch_pins_tcp_and_keeps_https_identity(monkeypatch, scripted_http, redirect):
    """Her adımın onaylı IP'sini kullanırken HTTP ve TLS kimliğini korur.

    Aynı alan adı tekrar çözümlenirse ikinci yanıt bu kez özeldir. Aynı
    sunucuya göreli yönlendirme de yeni adım olduğu için bu yanıta takılır.
    Dış ada yönlendirme ise farklı bir onaylı IP ve TLS adı kullanır.
    """
    resolve_numeric = socket.getaddrinfo
    queries = []

    def resolve(host, port, **kwargs):
        """İlk DNS yanıtını genel, sonraki aynı ad sorgusunu özel olarak verir."""
        ip = {"docs.example": "8.8.8.8", "next.example": "2606:4700::1111"}[host]
        if host in queries:
            ip = "10.0.0.7"
        queries.append(host)
        return resolve_numeric(ip, port, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    responses, connections, tls_names, writes = scripted_http
    if redirect is not None:
        responses.append(f"HTTP/1.1 302 Found\r\nLocation: {redirect}\r\nContent-Length: 0\r\n\r\n".encode())
    responses.append(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\nOK")

    if redirect == "/son":
        with pytest.raises(ValueError, match="^URL host is not allowed$"):
            fetch.fetch_text("https://docs.example/ilk")
        assert queries == ["docs.example", "docs.example"]
    else:
        assert fetch.fetch_text("https://docs.example/ilk") == ("OK", "text/plain")
        assert queries == (["docs.example", "next.example"] if redirect else ["docs.example"])

    assert connections[0] == ("8.8.8.8", 443)
    assert tls_names[0] == "docs.example"
    assert b"Host: docs.example\r\n" in writes[0]
    if redirect == "https://next.example/son":
        assert connections[1] == ("2606:4700::1111", 443)
        assert tls_names[1] == "next.example"
        assert b"Host: next.example\r\n" in writes[1]
        assert writes[1].startswith(b"GET /son HTTP/1.1\r\n")
    else:
        assert len(connections) == 1


def test_fetch_caps_redirects(scripted_http):
    """Döngüde beş yönlendirmeden sonra yeni bağlantı açılmadığını doğrular."""
    responses, connections, _, _ = scripted_http
    responses.extend([b"HTTP/1.1 302 Found\r\nLocation: /\r\nContent-Length: 0\r\n\r\n"] * 6)

    with pytest.raises(httpx.TooManyRedirects):
        fetch.fetch_text("http://8.8.8.8/")
    assert len(connections) == 6


@pytest.mark.parametrize(("scheme", "port"), [("http", 80), ("https", 443)])
def test_fetch_ignores_environment_proxy(monkeypatch, scripted_http, scheme, port):
    """İki şema için de ortam vekili yerine doğrulanmış IP'ye bağlanıldığını doğrular."""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("NO_PROXY", "")
    responses, connections, _, _ = scripted_http
    responses.append(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK")

    assert fetch.fetch_text(f"{scheme}://8.8.8.8/")[0] == "OK"
    assert connections == [("8.8.8.8", port)]


def test_fetch_deadline_bounds_dns_wait(monkeypatch):
    """Takılı getaddrinfo çağrısının indirme iş parçacığını bekletmediğini doğrular.

    Olay yalnız indirme döndükten sonra bırakılır. Çözümleyicinin kendi
    bekleme sınırı, süre denetimi bozulsa da testin takılı kalmasını önler.
    """
    entered, release, finished = Event(), Event(), Event()

    def blocked_lookup(*args, **kwargs):
        """İşletim sisteminde devam eden, iptal edilemeyen bir DNS sorgusunu taklit eder."""
        entered.set()
        release.wait(3)
        finished.set()
        raise socket.gaierror(socket.EAI_AGAIN, "DNS lookup did not complete")

    monkeypatch.setattr(socket, "getaddrinfo", blocked_lookup)
    monkeypatch.setattr(fetch, "MAX_FETCH_SECONDS", 0.25)

    try:
        with pytest.raises(httpx.TimeoutException, match="total time limit"):
            fetch.fetch_text("http://docs.example/")
        assert entered.is_set()
        assert not finished.is_set()
    finally:
        release.set()
        assert finished.wait(1)


def test_fetch_deadline_interrupts_buffered_body(monkeypatch):
    """Bir okuma parçası dolmadan gelen küçük baytların son tarihi aşamadığını doğrular.

    Gövde 64 KiB'lık indirme parçasını doldurmaz. Bu yüzden yalnız döngü
    içindeki süre denetimi yetmez, bekleyen aktarım da iptal edilmelidir.
    """
    received = []

    class DrippingBody(httpx.AsyncByteStream):
        """Tek baytlık parçaları düzenli aralıklarla gönderen bir uzak sunucuyu taklit eder."""

        async def __aiter__(self):
            """Her ağ bekleyişini kısa tutarken toplam aktarımı süre sınırından uzun tutar."""
            for _ in range(100):
                await asyncio.sleep(0.01)
                received.append(b"x")
                yield b"x"

    async def respond(transport, request):
        """Gövdesi başlıklardan sonra yavaş gelen başarılı bir yanıt döndürür."""
        return httpx.Response(200, request=request, stream=DrippingBody())

    monkeypatch.setattr(fetch, "MAX_FETCH_SECONDS", 0.25)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)

    with pytest.raises(httpx.TimeoutException, match="total time limit"):
        fetch.fetch_bytes("http://8.8.8.8/")
    assert 0 < len(received) < 100


def test_fetch_deadline_is_shared_across_redirects(monkeypatch, scripted_http):
    """Her yönlendirme için yeni süre verilmediğini bağlantı kayıtlarıyla doğrular."""
    elapsed = 0
    resolve_numeric = socket.getaddrinfo

    def resolve(host, port, **kwargs):
        """Gerçek bekleme yapmadan her DNS adımının bütçeden 11 saniye harcamasını sağlar."""
        nonlocal elapsed
        elapsed += 11
        return resolve_numeric(host, port, **kwargs)

    monkeypatch.setattr(fetch, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    responses, connections, _, _ = scripted_http
    responses.extend([b"HTTP/1.1 302 Found\r\nLocation: /\r\nContent-Length: 0\r\n\r\n"] * 2)

    with pytest.raises(httpx.TimeoutException, match="total time limit"):
        fetch.fetch_text("http://8.8.8.8/")
    assert connections == [("8.8.8.8", 80)] * 2
