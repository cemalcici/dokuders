"""RAG yükleme ve arama için OpenRouter embedding istemcisi ile PGVector sağlar."""

from dataclasses import dataclass
from functools import lru_cache

from langchain_core.embeddings import Embeddings
from langchain_openai import OpenAIEmbeddings
from langchain_postgres import PGVector

from dokuders.config import EMBEDDING_MODEL, EMBEDDING_PREFIXES, OPENROUTER_API_KEY, get_pg_dsn


@dataclass
class PrefixedEmbeddings(Embeddings):
    """İstemciye sorgu ve belgeleri modelin eğitim biçimiyle iletir."""

    client: OpenAIEmbeddings
    query_prefix: str
    document_prefix: str

    def embed_query(self, text: str) -> list[float]:
        """Tek bir sorguyu eğitimdeki sorgu prefix'iyle embed eder."""
        return self.client.embed_query(self.query_prefix + text)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Belge grubunu eğitimdeki belge prefix'iyle toplu embed eder."""
        return self.client.embed_documents([self.document_prefix + text for text in texts])


@lru_cache
def get_embeddings(model: str | None = None) -> Embeddings:
    """Seçili embedding modelini OpenRouter üzerinden çağıran istemciyi oluşturur.

    F03, OpenAI uyumlu istemciyi OpenRouter'a yönlendirir. Sağlayıcıya özgü
    token ID'leri yerine metin gönderildiği için model ortam ayarıyla değişebilir.

    Args:
        model: Embedding modeli. Boşsa ortamda seçilen model kullanılır.

    Returns:
        Modele özgü prefix'leri uygulayan OpenRouter istemcisi.

    Raises:
        ValueError: İstemci yapılandırması geçersizse.
    """
    # Modelin beklediği metin biçimini bağlantı ayarlarından ayrı tut.
    model = model or EMBEDDING_MODEL
    query_prefix, document_prefix = EMBEDDING_PREFIXES.get(model, ("", ""))
    client = OpenAIEmbeddings(
        model=model,
        base_url="https://openrouter.ai/api/v1",
        api_key=OPENROUTER_API_KEY,
        # Düz metin gönder. OpenAI istemcisinin varsayılan olarak gönderdiği token ID'lerini
        # yalnızca OpenAI'ın kendi modelleri kabul eder.
        check_embedding_ctx_length=False,
    )
    return PrefixedEmbeddings(client, query_prefix, document_prefix)


@lru_cache
def get_vectorstore(model: str | None = None, collection: str | None = None) -> PGVector:
    """Embedding modeline özel PGVector collection'ını açar ve istemciyi yeniden kullanır.

    F03'te yükleme ile arama aynı collection'ı paylaşır. Model başına
    collection kullanmak farklı boyut veya anlam uzayındaki embedding'leri
    ayırır. Cache, her işlemde yeniden istemci açılmasını önler.

    Args:
        model: Collection'daki vektörlerin embedding modeli.
        collection: Açılacak collection. Boşsa model adı kullanılır.

    Returns:
        Seçili embedding modeline bağlı PGVector istemcisi.

    Raises:
        KeyError: PostgreSQL bağlantı ayarı eksikse.
    """
    # psycopg için kullanılan DSN'i SQLAlchemy'nin aynı sürücüyü seçtiği biçime çevir.
    dsn = get_pg_dsn()
    if dsn.startswith(("postgresql://", "postgres://")):
        dsn = "postgresql+psycopg://" + dsn.split("://", 1)[1]
    # shortcut: qwen3-embedding-8b 4096 boyutlu, pgvector HNSW/IVFFlat vector indeksleri en çok
    # 2000 boyutu destekler. İndeks olmadan arama tam tarama yapar. Derlem büyürse halfvec indeksinin
    # 4000 boyut sınırı ve modelin dimensions parametresiyle 1024 boyuta indirilmesi değerlendirilmeli.
    # JSONB metadata, yeniden yüklemede URL'ye göre eski kayıtların bulunmasını sağlar.
    return PGVector(
        embeddings=get_embeddings(model),
        collection_name=collection or model or EMBEDDING_MODEL,
        connection=dsn,
        use_jsonb=True,
    )
