"""MCP üzerinden belge metnini alır ve arama için PGVector collection'ını günceller."""

from uuid import NAMESPACE_URL, uuid5

import psycopg
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.types import TextContent

from dokuders.config import EMBEDDING_MODEL, MCP_URL, get_pg_dsn
from dokuders.rag.chunking import chunk_markdown
from dokuders.rag.store import get_vectorstore


async def fetch_page_via_mcp(url: str) -> str:
    """MCP fetch_page yanıtından metni alır ve tool hatasını çağırana iletir.

    Tool hata bildirirse veya yanıtta metin yoksa RuntimeError verir.
    """
    async with streamablehttp_client(MCP_URL) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("fetch_page", {"url": url})

    if result.isError:
        message = "\n".join(item.text for item in result.content if isinstance(item, TextContent))
        raise RuntimeError(f"MCP fetch_page failed: {message or 'no error details'}")

    text = (result.structuredContent or {}).get("text")
    if not isinstance(text, str):
        raise RuntimeError("MCP fetch_page returned no text")
    return text


def ingest_markdown(text: str, url: str, source: str) -> int:
    """Sayfanın chunk'larını ve embedding'lerini kaydeder, chunk sayısını döndürür.

    Sayfa kısaldığında eski chunk'ların aramada çıkmaması için aynı URL'nin
    geçerli embedding modeline ait kayıtlarını kaldırır. Sıra güvenlik içindir: önce
    embedding'ler hesaplanır, sonra eski kayıtlar silinir, sonra yenileri eklenir;
    embedding çağrısı hata verirse eski veri yerinde kalır.
    """
    docs = chunk_markdown(text, url, source)
    ids = []
    for doc in docs:
        doc.metadata["embedding_model"] = EMBEDDING_MODEL
        index = doc.metadata["chunk_index"]
        ids.append(str(uuid5(NAMESPACE_URL, f"{EMBEDDING_MODEL}|{url}|{index}")))

    store = get_vectorstore()
    texts = [doc.page_content for doc in docs]
    embeddings = store.embeddings.embed_documents(texts) if texts else []
    with psycopg.connect(get_pg_dsn()) as connection:
        connection.execute(
            """
            DELETE FROM langchain_pg_embedding AS embedding
            USING langchain_pg_collection AS collection
            WHERE embedding.collection_id = collection.uuid
              AND collection.name = %s
              AND embedding.cmetadata->>'url' = %s
            """,
            (EMBEDDING_MODEL, url),
        )
    if texts:
        store.add_embeddings(texts, embeddings, [doc.metadata for doc in docs], ids)
    return len(docs)
