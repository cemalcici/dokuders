"""MCP keşif ve sayfa tool'ları için HTTP yanıtlarını süre ve boyut sınırıyla indirir."""

import asyncio
import ipaddress
import logging
import socket
import time
from threading import BoundedSemaphore

import anyio.to_thread
import httpx

# Tek yanıtın bellekte tutacağı bayt sayısını sınırlar (5 MiB).
MAX_BODY_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5
MAX_FETCH_SECONDS = 30
_CGNAT = ipaddress.IPv4Network("100.64.0.0/10")
_NAT64 = (ipaddress.IPv6Network("64:ff9b::/96"), ipaddress.IPv6Network("64:ff9b:1::/48"))
_DNS_SLOTS = BoundedSemaphore(40)
_HOST_DENIED = "URL host is not allowed"
_logger = logging.getLogger(__name__)


def _lookup(host: str) -> list:
    """İşletim sistemi çözümleyicisini süreç genelinde sınırlı sayıda çalıştırır.

    Çağıran süre dolunca beklemeyi bırakabilir. Kota yalnız getaddrinfo
    döndüğünde serbest kalır, böylece takılı sorguların sayısı sınırlı kalır.

    Args:
        host: HTTPX tarafından ASCII biçimine dönüştürülmüş alan adı veya IP.

    Returns:
        İşletim sisteminin döndürdüğü adres kayıtları.

    Raises:
        socket.gaierror: Çözümleme başarısızsa veya DNS kotası doluysa.
    """
    if not _DNS_SLOTS.acquire(blocking=False):
        raise socket.gaierror(socket.EAI_AGAIN, "DNS capacity exhausted")
    try:
        return socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    finally:
        _DNS_SLOTS.release()


async def _resolve_public_ip(target: httpx.URL) -> str:
    """Bir istek adımının URL'sini ve bütün DNS yanıtlarını denetler.

    Args:
        target: İlk istek veya yönlendirme için HTTPX'in ayrıştırdığı adres.

    Returns:
        Çözümleyicinin sıralamasındaki ilk onaylı sayısal IP adresi.

    Raises:
        ValueError: Şema veya port yasaksa, hedef çözümlenemezse ya da herhangi
            bir adres genel bağlantı kurallarına uymuyorsa.
    """
    if target.scheme not in {"http", "https"} or not target.host:
        raise ValueError("URL must use http or https and include a host")
    # HTTPX şemanın varsayılan portunu URL.port üzerinde None olarak gösterir.
    if target.port not in {None, 80, 443}:
        raise ValueError("URL port must be 80 or 443")

    host = target.raw_host.decode("ascii")
    try:
        # shortcut: getaddrinfo arka planda tamamlanır, sorgunun kendisini kesmek gerekirse iptal edilebilir bir çözümleyici kullan.
        addresses = await anyio.to_thread.run_sync(_lookup, host, abandon_on_cancel=True)
    except socket.gaierror as error:
        _logger.warning("Fetch DNS lookup failed (code %s)", error.errno)
        raise ValueError(_HOST_DENIED) from None
    if not addresses:
        _logger.warning("Fetch DNS lookup returned no addresses")
        raise ValueError(_HOST_DENIED)

    # Tek bir yasaklı kayıt bile hedefi geçersiz kılar. is_global, multicast ve
    # bazı rezerve veya siteye yerel adresleri kapsamaz. CGNAT açıkça yasaktır.
    for _, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        if (
            not ip.is_global
            or ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
            or ip in _CGNAT
            or (
                isinstance(ip, ipaddress.IPv6Address)
                and (
                    ip.ipv4_mapped is not None
                    or ip.is_site_local
                    or ip.scope_id is not None
                    or any(ip in prefix for prefix in _NAT64)
                )
            )
        ):
            _logger.warning("Fetch DNS lookup returned a disallowed address: %s", ip)
            raise ValueError(_HOST_DENIED)
    return addresses[0][4][0]


async def _download(target: httpx.URL, deadline: float) -> tuple[bytes, str, str]:
    """Doğrulanmış hedeflere bağlanır ve son yanıtı ortak süre ve boyut sınırıyla okur.

    HTTPX, httpcore'un belgelenmiş `sni_hostname` uzantısını bağlantıya iletir.
    İstek URL'sindeki sayısal IP TCP hedefini sabitler. Özgün alan adı HTTP
    `Host` başlığında, TLS SNI'da ve sertifika adı doğrulamasında kullanılır.
    Her adımın ayrı istemcisi, başka bir alan adıyla aynı IP'ye kurulmuş TLS
    bağlantısının yeniden kullanılmasını önler. Göreli yönlendirmeler özgün
    adrese göre çözülür ve her yeni hedef bağlantı kurulmadan denetlenir.

    Args:
        target: İndirilecek kaynağın ayrıştırılmış başlangıç adresi.
        deadline: DNS, TLS, yönlendirmeler ve gövde için ortak monoton son tarih.

    Returns:
        Gövdenin baytları, Content-Type değeri ve karakter kodlaması.

    Raises:
        ValueError: Bir hedef geçersizse, çözümlenemiyorsa, yasaklı bir IP adresi
            döndürürse veya son yanıtın gövdesi boyut sınırını aşarsa.
        httpx.HTTPError: İstek, HTTP durumu veya aktarım başarısızsa ya da
            yönlendirme sayısı sınırı aşarsa.
        TimeoutError: İndirme ortak monoton son tarihi aşarsa.
    """
    def check_deadline() -> None:
        """Bekleme noktaları arasındaki eşzamanlı işlemlerde de son tarihi uygular."""
        if time.monotonic() >= deadline:
            raise TimeoutError

    async def read_location(response: httpx.Response) -> None:
        """HTTPX yönlendirmeyi işlemeden önce Location'ı özgün adrese göre çözer.

        HTTPX otomatik takip kapalıyken de sonraki isteği hazırlar. Hook bu
        hazırlıktan önce geçersiz Location'ı ayrıntısız bir hataya dönüştürür.

        Args:
            response: Başlıkları alınmış, gövdesi henüz okunmamış HTTP yanıtı.
        """
        nonlocal target
        check_deadline()
        if not response.has_redirect_location:
            return
        if redirects == MAX_REDIRECTS:
            raise httpx.TooManyRedirects("Exceeded maximum allowed redirects", request=response.request)
        try:
            target = target.join(response.headers["Location"])
        except (httpx.InvalidURL, ValueError):
            raise ValueError("Invalid redirect URL") from None

    for redirects in range(MAX_REDIRECTS + 1):
        check_deadline()
        # shortcut: İlk onaylı IP kullanılır, bağlantı hatalarına dayanıklılık gerekirse diğer onaylı IP'ler de denenebilir.
        ip = await _resolve_public_ip(target)
        check_deadline()
        # Ortam vekilleri kapalıyken TCP bağlantısı doğrudan onaylı IP'ye gider.
        async with httpx.AsyncClient(
            timeout=20, follow_redirects=False, trust_env=False, event_hooks={"response": [read_location]}
        ) as client, client.stream(
            "GET",
            target.copy_with(host=ip),
            headers={"Host": target.netloc.decode("ascii"), "User-Agent": "dokuders/0.1"},
            extensions={"sni_hostname": target.raw_host.decode("ascii")},
        ) as response:
            if response.has_redirect_location:
                continue

            # Adapter fallback kararını HTTP durumuna göre verir. Hata gövdesini okuma.
            response.raise_for_status()
            body = bytearray()
            # Content-Length eksik veya hatalı olsa bile sınırı baytları eklemeden önce uygula.
            async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                check_deadline()
                if len(body) + len(chunk) > MAX_BODY_BYTES:
                    raise ValueError("Response body exceeds 5 MB")
                body.extend(chunk)

            check_deadline()
            return bytes(body), response.headers.get("content-type", ""), response.encoding or "utf-8"


async def _fetch_with_deadline(url: str) -> tuple[bytes, str, str]:
    """Başlangıç URL'sini ayrıştırır ve indirmeyi tek bir mutlak süreyle sınırlar.

    Zamanlayıcı, başlıklar veya bir gövde parçası henüz tamamlanmamış olsa
    bile ağ bekleyişini keser. DNS için yalnız bekleyiş iptal edilir.

    Args:
        url: İndirilecek HTTP veya HTTPS kaynağının adresi.

    Returns:
        Gövdenin baytları, Content-Type değeri ve karakter kodlaması.

    Raises:
        ValueError: URL ayrıştırılamazsa veya indirme denetimden geçemezse.
        httpx.HTTPError: Toplam süre dolarsa veya HTTP aktarımı başarısızsa.
    """
    deadline = time.monotonic() + MAX_FETCH_SECONDS
    try:
        target = httpx.URL(url)
    except httpx.InvalidURL:
        raise ValueError("Invalid URL") from None

    try:
        async with asyncio.timeout(deadline - time.monotonic()):
            return await _download(target, deadline)
    except TimeoutError:
        raise httpx.TimeoutException("Fetch exceeded total time limit") from None


def fetch_text(url: str) -> tuple[str, str]:
    """Doküman metnini sunucunun karakter kodlamasıyla çözer.

    F02 metin adapter'ları HTTP denetimlerini süreli indirme üzerinden paylaşır.
    Çözülemeyen karakterler yüzünden sayfanın tamamı kaybedilmez.

    Args:
        url: Metin olarak okunacak kaynağın adresi.

    Returns:
        Çözülen metin ve Content-Type değeri.

    Raises:
        ValueError: URL veya gövde indirme denetiminden geçemezse.
        httpx.HTTPError: HTTP isteği veya aktarımı başarısızsa.
    """
    # MIME türünü adapter seçimine bırak, tekil kodlama hatalarında metnin kalanını koru.
    body, content_type, encoding = asyncio.run(_fetch_with_deadline(url))
    return body.decode(encoding, errors="replace"), content_type


def fetch_bytes(url: str) -> tuple[bytes, str]:
    """Sphinx envanteri gibi ikili kaynakları aynı indirme sınırlarıyla, kodlamadan getirir.

    F04'te eklenen envanter adapter'ı zlib gövdesini açmak için özgün baytlara
    ihtiyaç duyar. URL ve gövde denetimleri metin indirmesiyle ortaktır.

    Args:
        url: Bayt olarak okunacak kaynağın adresi.

    Returns:
        Ham gövde ve Content-Type değeri.

    Raises:
        ValueError: URL veya gövde indirme denetiminden geçemezse.
        httpx.HTTPError: HTTP isteği veya aktarımı başarısızsa.
    """
    # Kodlama bilgisi metin adapter'ına aittir. Envanter parser'ı gövdeyi kendisi işler.
    body, content_type, _ = asyncio.run(_fetch_with_deadline(url))
    return body, content_type
