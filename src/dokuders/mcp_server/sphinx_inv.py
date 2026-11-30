"""Sphinx sitelerinin sayfa dizinini MCP aracıyla keşfedilebilir kılar."""

import re
import zlib
from urllib.parse import urljoin

MAX_INV_BYTES = 32 * 1024 * 1024

_ENTRY = re.compile(r"(.+?)\s+(\S+:\S+)\s+-?\d+\s+(\S+)\s+(.+)")


def parse_objects_inv(data: bytes, base_url: str) -> dict:
    """Sayfaları bölüm yollarıyla etiketler, böylece nesne kayıtları kapsam aramasına karışmaz."""
    header, project, version, _, compressed = data.split(b"\n", 4)
    if header.rstrip(b"\r") != b"# Sphinx inventory version 2":
        raise ValueError("Unsupported Sphinx inventory version")
    title = " ".join(
        part.decode("utf-8").split(":", 1)[1].strip() for part in (project, version)
    ).strip()

    # Açılan envanterin boyutunu her parçada sınırla.
    decoder = zlib.decompressobj()
    body = bytearray()
    chunk_size = 64 * 1024
    for offset in range(0, len(compressed), chunk_size):
        body.extend(decoder.decompress(
            compressed[offset : offset + chunk_size], max_length=MAX_INV_BYTES - len(body) + 1
        ))
        if len(body) > MAX_INV_BYTES:
            raise ValueError("Sphinx inventory exceeds 32 MiB after decompression")
        if decoder.eof:
            break
    if not decoder.eof:
        raise ValueError("Incomplete Sphinx inventory")

    entries = []
    for line in body.decode("utf-8").splitlines():
        match = _ENTRY.fullmatch(line)
        if not match:
            continue
        name, role, uri, display_name = match.groups()
        if role != "std:doc":
            continue
        if uri.endswith("$"):
            uri = uri[:-1] + name
        entries.append({
            "section": " > ".join(name.split("/")[:-1][:2]),
            "title": name if display_name == "-" else display_name,
            "url": urljoin(base_url, uri),
            "summary": "",
        })

    return {"title": title, "entries": entries}
