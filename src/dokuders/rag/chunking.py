"""Markdown sayfalarını embedding için başlık ve kaynak bilgisi taşıyan chunk'lara ayırır."""

import re
from collections.abc import Iterator

from langchain_core.documents import Document
from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    RecursiveCharacterTextSplitter,
)

# F03'ün 1500 karakter hedefi, ölçülen 1100 karakterlik kod örneklerine yer bırakır.
_CHUNK_SIZE = 1500
# Kısa son paragrafı taşıyacak kadar overlap ayır ve yinelenen bağlamı sınırla.
_CHUNK_OVERLAP = 200
# Kapanış fence'i en az açılış kadar uzun olmalı. Kapanış yoksa kod dosya sonuna kadar sürer.
_FENCED_CODE = re.compile(
    r"^[ \t]*(`{3,})[^`\n]*(?:\n|\Z).*?(?:^[ \t]*\1`*[ \t]*\r?$|\Z)"
    r"|^[ \t]*(~{3,})[^\n]*(?:\n|\Z).*?(?:^[ \t]*\2~*[ \t]*\r?$|\Z)",
    re.MULTILINE | re.DOTALL,
)

_HEADING = re.compile(
    r"^ {0,3}(#{1,3})[ \t]+([^\n]+)$"
    r"|^ {0,3}([^ \t#>\n][^\n]*)\n {0,3}(=+|-+)[ \t]*\r?$",
    re.MULTILINE,
)



def page_headings(markdown: str) -> list[dict]:
    """Kod blokları dışındaki ilk 60 h1–h3 başlığını belge sırasıyla çıkarır."""
    markdown = _FENCED_CODE.sub("\n", markdown)
    headings = []
    for match in _HEADING.finditer(markdown):
        hashes, atx, setext, underline = match.groups()
        if hashes:
            level = len(hashes)
            text = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", atx.strip())
        else:
            level = 1 if underline.startswith("=") else 2
            text = setext.strip()
        if text:
            headings.append({"level": level, "text": text})
            if len(headings) == 60:
                break
    return headings

def _pack_section(section: str, code_blocks: dict[str, str]) -> Iterator[str]:
    """Bir bölümün paragraflarını ve geri yüklenen kod bloklarını chunk'larda toplar.

    F03'te karakter tabanlı splitter'ın kod örneklerini ortadan kesmesi
    üzerine paketleme paragraf ve kod bloğu birimleriyle yapılır.
    Kod olmayan ve en çok 200 karakterlik son paragraf, sığıyorsa sonraki chunk'a
    overlap olarak taşınır. 1500 karakteri aşan kod bloğu bütün kalır.
    Aynı sınırı aşan düz metin RecursiveCharacterTextSplitter ile bölünür.

    Args:
        section: Başlık splitter'ından gelen, kod blokları maskelenmiş bölüm.
        code_blocks: Yer tutuculardan özgün kod bloklarına eşleme.

    Yields:
        Bölümdeki sırasıyla paketlenmiş ve kodu geri yüklenmiş chunk metinleri.
    """
    chunk = overlap = ""
    # MarkdownHeaderTextSplitter paragrafları Markdown hard break ile birleştirir.
    for paragraph in section.split("  \n"):
        # Gerçek chunk boyutunu ölçebilmek için kodu paketlemeden önce geri yükle.
        is_code = paragraph in code_blocks
        block = code_blocks.get(paragraph, paragraph)
        # Tek başına sınırı aşan birim, önceki chunk'ı kapatır ve ayrı işlenir.
        if len(block) > _CHUNK_SIZE:
            if chunk:
                yield chunk
            if is_code:
                # shortcut: Sınırı aşan kod blokları bütün kalır. Embedding modelinin girdi sınırına takılırsa yeniden değerlendir.
                yield block
            else:
                yield from RecursiveCharacterTextSplitter(
                    chunk_size=_CHUNK_SIZE, chunk_overlap=_CHUNK_OVERLAP
                ).split_text(block)
            chunk = overlap = ""
            continue

        # Yeni birim sığmazsa son kısa paragrafı ancak yeni birimle birlikte sığdığında taşı.
        if chunk and len(chunk) + 2 + len(block) > _CHUNK_SIZE:
            yield chunk
            chunk = overlap if len(overlap) + 2 + len(block) <= _CHUNK_SIZE else ""
        chunk = f"{chunk}\n\n{block}" if chunk else block
        # Overlap, örnekleri çoğaltmadan bir önceki paragrafın bağlamını taşır.
        overlap = block if not is_code and len(block) <= _CHUNK_OVERLAP else ""

    # Boyut sınırına ulaşmadan biten son metni de embedding'e gönder.
    if chunk:
        yield chunk


def chunk_markdown(text: str, url: str, source: str, heading_prefix: bool = False) -> list[Document]:
    """Markdown'ı başlıklara göre böler ve her chunk'ı LangChain Document olarak döndürür.

    F03, başlık yollarını LangChain'den alır ve kod örneklerini bütün tutmak için
    boyut paketlemesini ayrı yapar. Kaynağa geri dönülebilmesi için URL'yi,
    kaynağı, başlık yolunu ve chunk sırasını saklar.

    Args:
        text: Chunk'lara ayrılacak Markdown sayfası.
        url: Kaynak gösteriminde kullanılacak sayfa adresi.
        source: Kaynağı tanımlayan kısa ad.
        heading_prefix: Başlık yolunu chunk metninin başına ekler.

    Returns:
        Sayfadaki sırayla metin ve metadata taşıyan LangChain Document listesi.
    """
    # Derin teknik alt başlıkları da kaynak bağlamına taşı.
    headers = [("#", "h1"), ("##", "h2"), ("###", "h3"), ("####", "h4")]
    # Belgenin kendi metninin yer tutucu olarak geri yüklenmesini önle.
    marker = "FENCED_CODE_BLOCK_"
    while marker in text:
        marker += "_"
    code_blocks: dict[str, str] = {}

    def mask_code(match: re.Match[str]) -> str:
        """Kod bloğunu yer tutucuyla değiştirir ve özgün metnini saklar.

        F03 başlık splitter'ının kod içindeki `#` satırlarını başlık saymasını
        ve girintiyi değiştirmesini önler. _pack_section kodu geri yükler.

        Args:
            match: Açılışından kapanışına kadar yakalanan fence bloğu.

        Returns:
            Ayrı bir paragraf oluşturan benzersiz yer tutucu.
        """
        # Boş satırlar yer tutucuyu paketleyicinin tek bir birim olarak bulmasını sağlar.
        key = f"{marker}{len(code_blocks)}"
        code_blocks[key] = match[0]
        return f"\n\n{key}\n\n"

    # Başlık splitter'ı yalnız sayfanın gerçek başlıklarını görsün.
    masked_text = _FENCED_CODE.sub(mask_code, text)
    sections = MarkdownHeaderTextSplitter(headers, strip_headers=False).split_text(masked_text)
    chunks = []
    # Her chunk'a bölümü ve sayfa sırasını ekle, böylece arama sonucu kaynağa bağlanır.
    for section in sections:
        heading = " > ".join(section.metadata[key] for _, key in headers if key in section.metadata)
        for content in _pack_section(section.page_content, code_blocks):
            metadata = {"url": url, "source": source, "heading": heading, "chunk_index": len(chunks)}
            if heading_prefix and heading:
                content = f"{heading}\n\n{content}"
            chunks.append(Document(page_content=content, metadata=metadata))
    return chunks
