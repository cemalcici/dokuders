"""MCP üzerinden belge metnini alır ve arama için PGVector collection'ını günceller."""

import json
from uuid import NAMESPACE_URL, uuid5

import psycopg
from langchain_core.embeddings import Embeddings
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.types import TextContent
from psycopg.types.json import Jsonb

from dokuders.config import EMBEDDING_MODEL, HEADING_PREFIX, MCP_URL, get_pg_dsn
from dokuders.rag.chunking import chunk_markdown
from dokuders.rag.store import get_vectorstore


async def call_mcp_tool(name: str, **arguments) -> dict:
    """MCP tool'unu çağırır ve yapısal yanıtını döndürür.

    API ve F05 aynı taşıma ve hata yolunu kullanır. Kaynak URL'lerinin
    denetimi ve biçim dönüşümleri MCP katmanında kalır.

    Args:
        name: Çağrılacak MCP tool'unun adı.
        **arguments: Tool'a iletilecek parametreler.

    Returns:
        Tool'un yapısal yanıtı.

    Raises:
        RuntimeError: Tool hata bildirirse veya yapısal yanıt vermezse.
    """
    # Taşıma ve oturum bağlamları, tool çağrısının kaynaklarını birlikte kapatır.
    async with streamablehttp_client(MCP_URL) as (read, write, _):
        async with ClientSession(read, write) as session:
            # Tool isteğinden önce MCP protokol oturumunu kur.
            await session.initialize()
            result = await session.call_tool(name, arguments)

    # MCP bir tool hatasını yanıt içinde taşıyabilir. API'nin 502 ayrıntısına ilet.
    if result.isError:
        message = "\n".join(item.text for item in result.content if isinstance(item, TextContent))
        raise RuntimeError(f"MCP {name} failed: {message or 'no error details'}")

    if result.structuredContent is not None:
        return result.structuredContent
    # Dönüş tipi düz `dict` olan tool'lar (get_toc) için FastMCP yapısal içerik
    # üretmez; aynı yanıt JSON metni olarak gelir.
    text = "".join(item.text for item in result.content if isinstance(item, TextContent))
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"MCP {name} returned no structured content") from error


async def fetch_page_via_mcp(url: str) -> str:
    """MCP fetch_page yanıtındaki belge metnini döndürür.

    Yükleme yalnızca metin alanını kullanır. Eksik metin boş bir belge
    sayılırsa mevcut chunk'lar silinebileceğinden bu durum hata sayılır.

    Args:
        url: MCP fetch_page tool'una iletilecek sayfa adresi.

    Returns:
        Markdown veya düz metin belge.

    Raises:
        RuntimeError: Tool hata bildirirse veya geçerli metin dönmezse.
    """
    # Yükleme sözleşmesindeki metin alanını doğrula.
    text = (await call_mcp_tool("fetch_page", url=url)).get("text")
    if not isinstance(text, str):
        raise RuntimeError("MCP fetch_page returned no text")
    return text


def ingest_markdown(
    text: str,
    url: str,
    source: str,
    *,
    model: str | None = None,
    collection: str | None = None,
    heading_prefix: bool = HEADING_PREFIX,
    api_key: str | None = None,
    embeddings: Embeddings | None = None,
) -> int:
    """Sayfanın chunk'larını ve embedding'lerini kaydeder, chunk sayısını döndürür.

    Collection adı chunk kimliklerini ayırır, böylece aynı modelle iki
    varyant yan yana ölçülür. Embedding tamamlandıktan sonra tek transaction
    eski sayfayı yeniler. Eşzamanlı yüklemeler aynı sayfayı sırayla yazar.

    Args:
        text: MCP'den alınan Markdown metni.
        url: Sayfayı tanımlayan ve eski kayıtların kapsamını belirleyen adres.
        source: Chunk metadata'sına yazılan kaynak adı.
        model: Embedding modeli. Boşsa ortamda seçilen model kullanılır.
        collection: Hedef collection. Boşsa model adı kullanılır.
        heading_prefix: Başlık yolunu chunk metninin başına ekler.
        api_key: Sayfa embedding ücretini karşılayan öğrenci anahtarı.
        embeddings: Varsa hazır collection için yeniden kullanılacak embedding istemcisi.

    Returns:
        Yeni chunk sayısı. Boş metin hiç chunk üretmezse sıfır.

    Raises:
        KeyError: PostgreSQL bağlantı ayarı eksikse.
        psycopg.Error: Sayfa transaction'ı başarısızsa.
        ValueError: Embedding yanıtı eksik veya geçersizse.
    """
    model = model or EMBEDDING_MODEL
    collection = collection or model
    docs = chunk_markdown(text, url, source, heading_prefix=heading_prefix)
    if embeddings is None:
        embeddings = get_vectorstore(model, collection, api_key=api_key).embeddings

    # Dış embedding çağrısını toplu yap ve transaction açmadan önce yanıtı doğrula.
    texts = [doc.page_content for doc in docs]
    vectors = embeddings.embed_documents(texts) if texts else []
    rows = []
    for doc, embedding in zip(docs, vectors, strict=True):
        doc.metadata["embedding_model"] = model
        index = doc.metadata["chunk_index"]
        chunk_id = str(uuid5(NAMESPACE_URL, f"{collection}|{url}|{index}"))
        rows.append((chunk_id, json.dumps(embedding, allow_nan=False), doc.page_content, Jsonb(doc.metadata)))

    # Aynı collection ve sayfa için silme ve eklemeyi bir transaction'da sırala.
    with psycopg.connect(get_pg_dsn()) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                       (json.dumps([collection, url]),))
        cursor.execute("SELECT uuid FROM langchain_pg_collection WHERE name = %s", (collection,))
        collection_row = cursor.fetchone()
        if collection_row is None:
            raise ValueError(f"Collection not found: {collection}")
        collection_id = collection_row[0]
        cursor.execute(
            """
            DELETE FROM langchain_pg_embedding
            WHERE collection_id = %s AND cmetadata->>'url' = %s
            """,
            (collection_id, url),
        )
        if rows:
            cursor.executemany(
                """
                INSERT INTO langchain_pg_embedding (collection_id, id, embedding, document, cmetadata)
                VALUES (%s, %s, %s::vector, %s, %s)
                """,
                [(collection_id, *row) for row in rows],
            )
    return len(docs)
