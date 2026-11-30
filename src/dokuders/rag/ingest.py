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

    F03'te API, doküman indirmesini F02 MCP tool'una bırakır. Böylece URL
    denetimleri ve kaynak biçimlerinin işlenmesi MCP katmanında kalır.

    Args:
        url: MCP fetch_page tool'una iletilecek sayfa adresi.

    Returns:
        Tool'un yapısal yanıtındaki belge metni.

    Raises:
        RuntimeError: Tool hata bildirirse veya yapısal yanıtta metin yoksa.
    """
    # Taşıma ve oturum bağlamları, tool çağrısının kaynaklarını birlikte kapatır.
    async with streamablehttp_client(MCP_URL) as (read, write, _):
        async with ClientSession(read, write) as session:
            # Tool isteğinden önce MCP protokol oturumunu kur.
            await session.initialize()
            result = await session.call_tool("fetch_page", {"url": url})

    # MCP bir tool hatasını yanıt içinde taşıyabilir. API'nin 502 ayrıntısına ilet.
    if result.isError:
        message = "\n".join(item.text for item in result.content if isinstance(item, TextContent))
        raise RuntimeError(f"MCP fetch_page failed: {message or 'no error details'}")

    # Chunking'e yalnız tool sözleşmesindeki metin alanını ver.
    text = (result.structuredContent or {}).get("text")
    if not isinstance(text, str):
        raise RuntimeError("MCP fetch_page returned no text")
    return text


def ingest_markdown(text: str, url: str, source: str) -> int:
    """Sayfanın chunk'larını ve embedding'lerini kaydeder, chunk sayısını döndürür.

    F03'te sayfa kısaldığında eski chunk'ların aramada çıkmaması için aynı
    URL'nin geçerli embedding modeline ait kayıtları yenilenir. Önce
    embedding'ler hesaplanır, sonra silme ve ekleme yapılır. Embedding
    çağrısı başarısız olursa eski veri yerinde kalır. Silme ayrı bir
    transaction'da tamamlandığı için ekleme hatası sayfayı boş bırakabilir.

    Args:
        text: MCP'den alınan Markdown metni.
        url: Sayfayı tanımlayan ve eski kayıtların kapsamını belirleyen adres.
        source: Chunk metadata'sına yazılan kaynak adı.

    Returns:
        Yeni chunk sayısı. Boş metin hiç chunk üretmezse sıfır.

    Raises:
        KeyError: PostgreSQL bağlantı ayarı eksikse.
        psycopg.Error: Eski kayıtları silmek için kullanılan bağlantı veya sorgu başarısızsa.
    """
    # Aynı model, adres ve chunk sırası tekrar yüklendiğinde aynı kimliği üret.
    docs = chunk_markdown(text, url, source)
    ids = []
    for doc in docs:
        doc.metadata["embedding_model"] = EMBEDDING_MODEL
        index = doc.metadata["chunk_index"]
        ids.append(str(uuid5(NAMESPACE_URL, f"{EMBEDDING_MODEL}|{url}|{index}")))

    # Dış embedding çağrısı bitmeden mevcut dizine dokunma.
    store = get_vectorstore()
    texts = [doc.page_content for doc in docs]
    embeddings = store.embeddings.embed_documents(texts) if texts else []
    # SQL'i modelin collection'ı ve URL ile sınırla. Kısalan sayfanın eski kuyruğu da silinsin.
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
    # Hesaplanan embedding'leri yeniden model çağrısı yapmadan ekle.
    if texts:
        store.add_embeddings(texts, embeddings, [doc.metadata for doc in docs], ids)
    return len(docs)
