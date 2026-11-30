"""RAG yükleme ve arama için OpenRouter embedding istemcisi ile PGVector sağlar."""

from functools import lru_cache

from langchain_openai import OpenAIEmbeddings
from langchain_postgres import PGVector

from dokuders.config import EMBEDDING_MODEL, OPENROUTER_API_KEY, get_pg_dsn


def get_embeddings() -> OpenAIEmbeddings:
    """Seçili embedding modelini OpenRouter üzerinden çağıran istemciyi oluşturur."""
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
    """Embedding modeline özel PGVector collection'ını açar ve istemciyi yeniden kullanır."""
    dsn = get_pg_dsn()
    if dsn.startswith(("postgresql://", "postgres://")):
        dsn = "postgresql+psycopg://" + dsn.split("://", 1)[1]
    return PGVector(
        embeddings=get_embeddings(),
        collection_name=EMBEDDING_MODEL,
        connection=dsn,
        use_jsonb=True,
    )
