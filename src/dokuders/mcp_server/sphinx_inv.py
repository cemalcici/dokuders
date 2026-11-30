"""Sphinx sitelerinin sayfa dizinini MCP aracıyla keşfedilebilir kılar."""

import re
import zlib
from urllib.parse import urljoin

# PySpark envanteri açıldığında 5 MiB'ı geçer. Ayrı 32 MiB sınırı açma maliyetini kısıtlar.
MAX_INV_BYTES = 32 * 1024 * 1024

# Sphinx v2 satırındaki öncelik alanı keşif çıktısına taşınmaz.
_ENTRY = re.compile(r"(.+?)\s+(\S+:\S+)\s+-?\d+\s+(\S+)\s+(.+)")


def parse_objects_inv(data: bytes, base_url: str) -> dict:
    """Sayfaları bölüm yollarıyla etiketler, böylece nesne kayıtları kapsam aramasına karışmaz.

    F04, Sphinx'in intersphinx için yayımladığı envanteri belge dizini olarak
    kullanır. Açılmış gövdeye ayrı bir sınır (32 MiB) uygulanır, çünkü indirme
    boyutu açılan verinin bellek maliyetini göstermez.

    Args:
        data: Dört satırlık üst bilgi ve zlib gövdesinden oluşan envanter baytları.
        base_url: Envanterdeki göreli belge adreslerinin tabanı.

    Returns:
        Başlık ve belge kayıtları. Envanter kısa özet sunmadığı için özetler boştur.

    Raises:
        ValueError: Envanter kesikse, sürümü desteklenmiyorsa, açılan gövde sınırı
            aşıyorsa veya bir adres ayrıştırılamıyorsa.
        IndexError: Proje veya sürüm satırında alan ayıracı yoksa.
        zlib.error: Sıkıştırılmış gövde bozuksa.
    """
    # Gövdeyi açmadan önce onu doğru biçimde yorumlayabileceğimiz sürümü doğrula.
    header, project, version, _, compressed = data.split(b"\n", 4)
    if header.rstrip(b"\r") != b"# Sphinx inventory version 2":
        raise ValueError("Unsupported Sphinx inventory version")
    # Proje ve sürümü başlıkta birleştirerek belgenin hangi yayına ait olduğunu göster.
    title = " ".join(
        part.decode("utf-8").split(":", 1)[1].strip() for part in (project, version)
    ).strip()

    # Açılan veriyi küçük adımlarla biriktir ve sınırın aşıldığını tek ek baytla tespit et.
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
    # Yarım gövdeyi geçerli kapsam listesi olarak döndürme.
    if not decoder.eof:
        raise ValueError("Incomplete Sphinx inventory")

    # Sınıf ve metot kayıtları aynı sayfaya işaret edebilir. Kapsamı belge düzeyinde tut.
    entries = []
    for line in body.decode("utf-8").splitlines():
        match = _ENTRY.fullmatch(line)
        if not match:
            continue
        name, role, uri, display_name = match.groups()
        if role != "std:doc":
            continue
        # Sphinx'in yer tutucusunu belge adıyla tamamlayarak gerçek URL'yi kur.
        if uri.endswith("$"):
            uri = uri[:-1] + name
        # İlk iki dizin düzeyi keşif özetindeki bölüm yollarını kısa tutar.
        entries.append({
            "section": " > ".join(name.split("/")[:-1][:2]),
            "title": name if display_name == "-" else display_name,
            "url": urljoin(base_url, uri),
            "summary": "",
        })

    return {"title": title, "entries": entries}
