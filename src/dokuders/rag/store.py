"""RAG yükleme ve arama için OpenRouter embedding istemcisi ile PGVector sağlar."""

from dataclasses import dataclass
from functools import lru_cache
from threading import Lock

from langchain_core.embeddings import Embeddings
from langchain_openai import OpenAIEmbeddings
from langchain_postgres import PGVector

from dokuders.config import (
    EMBEDDING_MODEL,
    EMBEDDING_PREFIXES,
    OPENROUTER_API_KEY,
    get_pg_dsn,
)

_VECTORSTORE_BUILD_LOCK = Lock()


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


def get_embeddings(model: str | None = None, *, api_key: str | None = None) -> Embeddings:
    """Seçili embedding modelini OpenRouter üzerinden çağıran istemciyi oluşturur.

    F03, OpenAI uyumlu istemciyi OpenRouter'a yönlendirir. Sağlayıcıya özgü
    token ID'leri yerine metin gönderildiği için model ortam ayarıyla değişebilir.

    Args:
        model: Embedding modeli. Boşsa ortamda seçilen model kullanılır.
        api_key: Ziyaretçi anahtarı verilirse istemci önbelleğe alınmaz.

    Returns:
        Modele özgü prefix'leri uygulayan OpenRouter istemcisi.

    Raises:
        ValueError: İstemci yapılandırması geçersizse.
    """
    if api_key is None:
        return _server_embeddings(model)
    return _build_embeddings(model, api_key)


@lru_cache
def _server_embeddings(model: str | None) -> Embeddings:
    """Yalnız sunucu anahtarıyla kurulan embedding istemcisini yeniden kullanır."""
    return _build_embeddings(model, OPENROUTER_API_KEY)


def _build_embeddings(model: str | None, api_key: str | None) -> Embeddings:
    """Modelin eğitim biçimini uygulayan OpenRouter istemcisini kurar."""
    # Modelin beklediği metin biçimini bağlantı ayarlarından ayrı tut.
    model = model or EMBEDDING_MODEL
    query_prefix, document_prefix = EMBEDDING_PREFIXES.get(model, ("", ""))
    client = OpenAIEmbeddings(
        model=model,
        base_url="https://openrouter.ai/api/v1",
        api_key=api_key,
        # Düz metin gönder. OpenAI istemcisinin varsayılan olarak gönderdiği token ID'lerini
        # yalnızca OpenAI'ın kendi modelleri kabul eder.
        check_embedding_ctx_length=False,
    )
    return PrefixedEmbeddings(client, query_prefix, document_prefix)


def get_vectorstore(
    model: str | None = None, collection: str | None = None, *, api_key: str | None = None,
) -> PGVector:
    """Embedding modeline özel PGVector collection'ını açar.

    F03'te yükleme ile arama aynı collection'ı paylaşır. Model başına
    collection kullanmak farklı boyut veya anlam uzayındaki embedding'leri
    ayırır. Yalnız sunucu anahtarıyla kurulan istemci önbelleğe alınır.

    Args:
        model: Collection'daki vektörlerin embedding modeli.
        collection: Açılacak collection. Boşsa model adı kullanılır.
        api_key: Verilirse öğrenciye özel istemci önbelleğe alınmaz.

    Returns:
        Seçili embedding modeline bağlı PGVector istemcisi.

    Raises:
        KeyError: PostgreSQL bağlantı ayarı eksikse.
    """
    if api_key is None:
        return _server_vectorstore(model, collection)
    return _build_vectorstore(model, collection, get_embeddings(model, api_key=api_key))


@lru_cache
def _server_vectorstore(model: str | None, collection: str | None) -> PGVector:
    """Sunucu anahtarıyla açılan collection istemcisini tekrar kullanır."""
    return _build_vectorstore(model, collection, get_embeddings(model))


def _build_vectorstore(model: str | None, collection: str | None, embeddings: Embeddings) -> PGVector:
    """Embedding istemcisini PostgreSQL collection'ına bağlar."""
    # psycopg için kullanılan DSN'i SQLAlchemy'nin aynı sürücüyü seçtiği biçime çevir.
    dsn = get_pg_dsn()
    if dsn.startswith(("postgresql://", "postgres://")):
        dsn = "postgresql+psycopg://" + dsn.split("://", 1)[1]
    # shortcut: qwen3-embedding-8b 4096 boyutlu, pgvector HNSW/IVFFlat vector indeksleri en çok
    # 2000 boyutu destekler. İndeks olmadan arama tam tarama yapar. Derlem büyürse halfvec indeksinin
    # 4000 boyut sınırı ve modelin dimensions parametresiyle 1024 boyuta indirilmesi değerlendirilmeli.
    # JSONB metadata, yeniden yüklemede URL'ye göre eski kayıtların bulunmasını sağlar.
    # İlk iki arka plan işi collection'ı aynı anda oluşturmaya kalkmasın.
    with _VECTORSTORE_BUILD_LOCK:
        return PGVector(
            embeddings=embeddings,
            collection_name=collection or model or EMBEDDING_MODEL,
            connection=dsn,
            use_jsonb=True,
        )
