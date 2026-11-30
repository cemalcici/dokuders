"""RAG yükleme ve arama için OpenRouter embedding istemcisi ile PGVector sağlar."""

from functools import lru_cache

from langchain_openai import OpenAIEmbeddings
from langchain_postgres import PGVector

from dokuders.config import EMBEDDING_MODEL, OPENROUTER_API_KEY, get_pg_dsn


def get_embeddings() -> OpenAIEmbeddings:
    """Seçili embedding modelini OpenRouter üzerinden çağıran istemciyi oluşturur.

    F03, OpenAI uyumlu istemciyi OpenRouter'a yönlendirir. Sağlayıcıya özgü
    token ID'leri yerine metin gönderildiği için model ortam ayarıyla değişebilir.

    Returns:
        Yapılandırılmış OpenAIEmbeddings istemcisi.
    """
    return OpenAIEmbeddings(
        model=EMBEDDING_MODEL,
        base_url="https://openrouter.ai/api/v1",
        api_key=OPENROUTER_API_KEY,
        # Düz metin gönder. OpenAI istemcisinin varsayılan olarak gönderdiği token ID'lerini
        # yalnızca OpenAI'ın kendi modelleri kabul eder.
        check_embedding_ctx_length=False,
    )


@lru_cache
def get_vectorstore() -> PGVector:
    """Embedding modeline özel PGVector collection'ını açar ve istemciyi yeniden kullanır.

    F03'te yükleme ile arama aynı collection'ı paylaşır. Model başına
    collection kullanmak farklı boyut veya anlam uzayındaki embedding'leri
    ayırır. Cache, her işlemde yeniden istemci açılmasını önler.

    Returns:
        Seçili embedding modeline bağlı PGVector istemcisi.

    Raises:
        KeyError: PostgreSQL bağlantı ayarı eksikse.
    """
    # psycopg için kullanılan DSN'i SQLAlchemy'nin aynı sürücüyü seçtiği biçime çevir.
    dsn = get_pg_dsn()
    if dsn.startswith(("postgresql://", "postgres://")):
        dsn = "postgresql+psycopg://" + dsn.split("://", 1)[1]
    # JSONB metadata, yeniden yüklemede URL'ye göre eski kayıtların bulunmasını sağlar.
    return PGVector(
        embeddings=get_embeddings(),
        collection_name=EMBEDDING_MODEL,
        connection=dsn,
        use_jsonb=True,
    )
