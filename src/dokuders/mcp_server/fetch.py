"""MCP keşif ve sayfa tool'ları için HTTP yanıtlarını boyut sınırıyla indirir."""

import ipaddress
import socket

import httpx

# Tek yanıtın bellekte tutacağı bayt sayısını sınırlar (5 MiB).
MAX_BODY_BYTES = 5 * 1024 * 1024


def _fetch(url: str) -> tuple[bytes, str, str]:
    """HTTP yanıtını ortak adres ve gövde sınırlarıyla indirir.

    F02'de kullanıcıdan veya LLM'den gelen URL'ler için konan indirme sınırı,
    F04'te Sphinx envanterleri de aynı yoldan indirilecek şekilde paylaşıldı.
    Metin ve ikili yanıtlar için adres bağlantıdan önce, boyut aktarım sırasında denetlenir.

    Args:
        url: İndirilecek HTTP veya HTTPS kaynağının adresi.

    Returns:
        Gövdenin baytları, Content-Type değeri ve karakter kodlaması.

    Raises:
        ValueError: URL geçersizse, ilk hedef çözümlenemiyorsa, izin verilmeyen
            bir IP adresi dönerse veya gövde boyut sınırını aşarsa.
        httpx.HTTPError: İstek, HTTP durumu veya yanıt aktarımı başarısızsa.
    """
    # Kontroller ve HTTP istemcisi hedefi aynı URL ayrıştırıcısıyla yorumlasın.
    try:
        target = httpx.URL(url)
    except httpx.InvalidURL as error:
        raise ValueError(f"Invalid URL: {error}") from error
    if target.scheme not in {"http", "https"} or not target.host:
        raise ValueError("URL must use http or https and include a host")

    # SSRF riskini azaltmak için ilk hedefi istemcinin kullandığı ASCII host adıyla çözümle.
    host = target.raw_host.decode("ascii")
    try:
        addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise ValueError(f"Could not resolve host: {host}") from error
    # Bağlantı birden fazla DNS yanıtından herhangi birini kullanabileceği için hepsini denetle.
    for _, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        # IPv4 eşlemeli IPv6 adreslerini taşıdıkları IPv4 adresine göre değerlendir.
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_reserved or ip.is_multicast:
            raise ValueError(f"URL host resolves to a disallowed address: {ip}")

    # shortcut: Redirect hedefleri yeniden denetlenmiyor ve DNS çözümü ile bağlantı arasında IP sabitlenmiyor (DNS rebinding). Sunucuyu dış erişime açmadan önce ikisini de kapat.
    # Gövdeyi parça parça oku; ortam proxy ayarları kullanılmaz (trust_env=False).
    with httpx.stream(
        "GET",
        target,
        timeout=20,
        follow_redirects=True,
        headers={"User-Agent": "dokuders/0.1"},
        trust_env=False,
    ) as response:
        # Adapter fallback kararını HTTP durumuna göre verir. Hata gövdesini okuma.
        response.raise_for_status()
        body = bytearray()
        # Content-Length eksik veya hatalı olsa bile okunan baytları eklemeden önce sınırı uygula.
        for chunk in response.iter_bytes(chunk_size=64 * 1024):
            if len(body) + len(chunk) > MAX_BODY_BYTES:
                raise ValueError("Response body exceeds 5 MB")
            body.extend(chunk)

        return bytes(body), response.headers.get("content-type", ""), response.encoding or "utf-8"


def fetch_text(url: str) -> tuple[str, str]:
    """Doküman metnini sunucunun karakter kodlamasıyla çözer.

    F02 metin adapter'ları HTTP denetimlerini _fetch üzerinden paylaşır.
    Çözülemeyen karakterler yüzünden sayfanın tamamı kaybedilmez.

    Args:
        url: Metin olarak okunacak kaynağın adresi.

    Returns:
        Çözülen metin ve Content-Type değeri.

    Raises:
        ValueError: URL veya gövde _fetch denetiminden geçemezse.
        httpx.HTTPError: HTTP isteği veya aktarımı başarısızsa.
    """
    # MIME türünü adapter seçimine bırak, tekil kodlama hatalarında metnin kalanını koru.
    body, content_type, encoding = _fetch(url)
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
        ValueError: URL veya gövde _fetch denetiminden geçemezse.
        httpx.HTTPError: HTTP isteği veya aktarımı başarısızsa.
    """
    # Kodlama bilgisi metin adapter'ına aittir. Envanter parser'ı gövdeyi kendisi işler.
    body, content_type, _ = _fetch(url)
    return body, content_type
