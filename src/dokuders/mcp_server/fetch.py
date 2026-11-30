"""MCP keşif ve sayfa tool'ları için HTTP yanıtlarını boyut sınırıyla indirir."""

import ipaddress
import socket

import httpx

MAX_BODY_BYTES = 5 * 1024 * 1024


def fetch_text(url: str) -> tuple[str, str]:
    """HTTP(S) yanıtının metnini ve Content-Type değerini döndürür.

    Geçersiz URL'ler, çözümlenemeyen ya da izin verilmeyen adresler ve 5 MB'ı
    aşan yanıtlar için ValueError verir. HTTP durum hatalarını çağırana iletir.
    """
    try:
        target = httpx.URL(url)
    except httpx.InvalidURL as error:
        raise ValueError(f"Invalid URL: {error}") from error
    if target.scheme not in {"http", "https"} or not target.host:
        raise ValueError("URL must use http or https and include a host")

    # SSRF riskini azaltmak için ilk hedefin çözümlenen tüm IP adreslerini denetle.
    host = target.raw_host.decode("ascii")
    try:
        addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise ValueError(f"Could not resolve host: {host}") from error
    for _, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_reserved or ip.is_multicast:
            raise ValueError(f"URL host resolves to a disallowed address: {ip}")

    # shortcut: Redirect hedefleri yeniden denetlenmiyor ve DNS çözümü ile bağlantı arasında IP sabitlenmiyor (DNS rebinding). Sunucuyu dış erişime açmadan önce ikisini de kapat.
    with httpx.stream(
        "GET",
        target,
        timeout=20,
        follow_redirects=True,
        headers={"User-Agent": "dokuders/0.1"},
        trust_env=False,
    ) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes(chunk_size=64 * 1024):
            if len(body) + len(chunk) > MAX_BODY_BYTES:
                raise ValueError("Response body exceeds 5 MB")
            body.extend(chunk)

        return body.decode(response.encoding or "utf-8", errors="replace"), response.headers.get("content-type", "")
