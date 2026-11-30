"""Markdown sayfalarını embedding için başlık ve kaynak bilgisi taşıyan chunk'lara ayırır."""

import re
from collections.abc import Iterator

from langchain_core.documents import Document
from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter

_CHUNK_SIZE = 1500
_CHUNK_OVERLAP = 200
_FENCED_CODE = re.compile(
    r"^[ \t]*(`{3,})[^`\n]*(?:\n|\Z).*?(?:^[ \t]*\1`*[ \t]*\r?$|\Z)",
    re.MULTILINE | re.DOTALL,
)


def _pack_section(section: str, code_blocks: dict[str, str]) -> Iterator[str]:
    """Bir bölümün paragraflarını ve geri yüklenen kod bloklarını chunk'larda toplar.

    Kod olmayan ve en çok 200 karakterlik son paragraf, sığıyorsa sonraki chunk'a
    overlap olarak taşınır. 1500 karakteri aşan kod bloğu bütün kalır; aşan düz metin
    RecursiveCharacterTextSplitter ile bölünür.
    """
    chunk = overlap = ""
    # MarkdownHeaderTextSplitter paragrafları Markdown hard break ile birleştirir.
    for paragraph in section.split("  \n"):
        is_code = paragraph in code_blocks
        block = code_blocks.get(paragraph, paragraph)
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

        if chunk and len(chunk) + 2 + len(block) > _CHUNK_SIZE:
            yield chunk
            chunk = overlap if len(overlap) + 2 + len(block) <= _CHUNK_SIZE else ""
        chunk = f"{chunk}\n\n{block}" if chunk else block
        overlap = block if not is_code and len(block) <= _CHUNK_OVERLAP else ""

    if chunk:
        yield chunk


def chunk_markdown(text: str, url: str, source: str) -> list[Document]:
    """Markdown'ı başlıklara göre böler ve her chunk'ı LangChain Document olarak döndürür.

    Kaynağa geri dönülebilmesi için URL'yi, kaynağı, başlık yolunu ve chunk sırasını saklar.
    """
    headers = [("#", "h1"), ("##", "h2"), ("###", "h3"), ("####", "h4")]
    marker = "FENCED_CODE_BLOCK_"
    while marker in text:
        marker += "_"
    code_blocks: dict[str, str] = {}

    def mask_code(match: re.Match[str]) -> str:
        """Kod bloğunu yer tutucuyla değiştirir; böylece girintisi ve içindeki `#` satırları başlık splitter'ından korunur. Yer tutucu `_pack_section` içinde geri konur."""
        key = f"{marker}{len(code_blocks)}"
        code_blocks[key] = match[0]
        return f"\n\n{key}\n\n"

    masked_text = _FENCED_CODE.sub(mask_code, text)
    sections = MarkdownHeaderTextSplitter(headers, strip_headers=False).split_text(masked_text)
    chunks = []
    for section in sections:
        heading = " > ".join(section.metadata[key] for _, key in headers if key in section.metadata)
        for content in _pack_section(section.page_content, code_blocks):
            metadata = {"url": url, "source": source, "heading": heading, "chunk_index": len(chunks)}
            chunks.append(Document(page_content=content, metadata=metadata))
    return chunks
