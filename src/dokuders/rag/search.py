"""F05 için vektör ve PostgreSQL tam metin aramasını ortak hit biçiminde sunar."""

import json
import re
from dataclasses import dataclass, replace

import psycopg
from langchain_postgres import PGVector

from dokuders.config import EMBEDDING_MODEL, get_pg_dsn
from dokuders.rag.store import get_embeddings, get_vectorstore

# RRF için standart k=60 değeri, iki listenin katkısını dengeler.
RRF_K = 60


@dataclass(frozen=True)
class Hit:
    """Sıralı chunk'ı ve vektör listesinde varsa cosine distance değerini taşır."""

    id: str
    url: str
    heading: str
    chunk_index: int
    text: str
    distance: float | None
    rank: int
    heading_match: bool = False


def ensure_fts() -> None:
    """PGVector tablosuna üretilen İngilizce tsvector sütununu ve GIN index'i ekler.

    Sütun içerik değiştiğinde PostgreSQL tarafından güncellenir. Boş bir
    veritabanında tabloyu önce onu kullanan PGVector oluşturur.

    Raises:
        KeyError: PostgreSQL bağlantı ayarı eksikse.
        psycopg.Error: Index veya sütun hazırlanamazsa.
        ValueError: PGVector istemci yapılandırması geçersizse.
    """
    with psycopg.connect(get_pg_dsn()) as connection:
        # API henüz hiç belge yüklememiş olsa da şemayı gerektiğinde hazırla.
        if connection.execute("SELECT to_regclass('langchain_pg_embedding')").fetchone()[0] is None:
            get_vectorstore()
        # İki DDL adımı birlikte commit edilir ve tekrar çalıştırılabilir.
        connection.execute(
            """
            ALTER TABLE langchain_pg_embedding
            ADD COLUMN IF NOT EXISTS document_tsv tsvector
            GENERATED ALWAYS AS (to_tsvector('english', document)) STORED
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS langchain_pg_embedding_document_tsv_idx
            ON langchain_pg_embedding USING gin (document_tsv)
            """
        )


def vector_search(question: str, k: int, model: str | None = None,
                  collection: str | None = None, *, metadata_filter: dict | None = None,
                  query_vector: list[float] | None = None, store: PGVector | None = None) -> list[Hit]:
    """PGVector'un cosine distance sırasını ortak Hit biçimine dönüştürür.

    Vektör aramasında üretimde kullanılan PGVector çağrısını kullanmak,
    F05 taban ölçümünün aynı benzerlik sırasını değerlendirmesini sağlar.

    Args:
        question: Aranacak kullanıcı sorusu.
        k: Döndürülecek en yüksek hit sayısı.
        model: Soru vektörünü üreten model.
        collection: Aranacak collection. Boşsa model adı kullanılır.
        metadata_filter: Vektör sıralamasından önce uygulanan PGVector filtresi.
        query_vector: Öğrencinin anahtarıyla ayrıca üretilmiş sorgu vektörü.
        store: Varsa çağıranın bu çalışma için açtığı collection.

    Returns:
        Cosine distance sırasına göre birden başlayan sıralı hit'ler.

    Raises:
        KeyError: Bağlantı ayarı veya hit metadata'sı eksikse.
    """
    # Vektör sırasını ve kimliğini ortak çıktı biçiminde koru.
    if store is None:
        store = get_vectorstore(model, collection)
    if query_vector is not None:
        hits = store.similarity_search_with_score_by_vector(query_vector, k, filter=metadata_filter)
    elif metadata_filter is not None:
        hits = store.similarity_search_with_score(question, k, filter=metadata_filter)
    else:
        hits = store.similarity_search_with_score(question, k)
    return [
        Hit(doc.id, doc.metadata["url"], doc.metadata["heading"], doc.metadata["chunk_index"],
            doc.page_content, float(distance), rank)
        for rank, (doc, distance) in enumerate(hits, start=1)
    ]


def heading_matches(question: str, hits: list[Hit]) -> list[Hit]:
    """Sorgudaki bir sözcüğü tek başına taşıyan bölüm başlığının parçalarını sırasıyla verir.

    Uzun kod içeren bölümler vektör sırasında geride kalabilir. "pytest" yalnız
    "Option 3: Using Pytest" başlığında geçiyorsa o bölüm aranan bölümdür. Birden
    çok başlıkta geçen sözcükler ("using", "option") ayırt edici sayılmaz.
    """
    headings = {hit.heading: set(re.findall(r"\w+", hit.heading.rsplit(" > ", 1)[-1].casefold())) for hit in hits}
    words = {word for word in re.findall(r"\w+", question.casefold()) if len(word) > 3}
    found = {
        owners[0] for word in words
        if len(owners := [heading for heading, tokens in headings.items() if word in tokens]) == 1
    }
    return [replace(hit, heading_match=True) for hit in hits if hit.heading in found]


def rrf_score_sql() -> str:
    """Aday listelerindeki rank katkılarını toplayan sabit SQL ifadesini verir."""
    return f"SUM(1.0 / ({RRF_K} + rank))"


_HYBRID_SQL = f"""
    WITH scope AS (
        SELECT uuid FROM langchain_pg_collection WHERE name = %(collection)s
    ), query AS (
        SELECT %(qvec)s::vector AS qvec, to_tsquery('english', NULLIF(%(terms)s, '')) AS tsquery
    ), vector_top AS (
        SELECT e.id, e.embedding <=> q.qvec AS distance
        FROM langchain_pg_embedding AS e
        JOIN scope ON e.collection_id = scope.uuid
        CROSS JOIN query AS q
        ORDER BY distance, e.id
        LIMIT 50
    ), fts_top AS (
        SELECT e.id, ts_rank_cd(e.document_tsv, q.tsquery) AS relevance
        FROM langchain_pg_embedding AS e
        JOIN scope ON e.collection_id = scope.uuid
        CROSS JOIN query AS q
        WHERE e.document_tsv @@ q.tsquery
        ORDER BY relevance DESC, e.id
        LIMIT 50
    ), ranks AS (
        SELECT id, distance, row_number() OVER (ORDER BY distance, id) AS rank FROM vector_top
        UNION ALL
        SELECT id, NULL, row_number() OVER (ORDER BY relevance DESC, id) FROM fts_top
    ), fused AS (
        SELECT id, MAX(distance) AS distance, {rrf_score_sql()} AS score
        FROM ranks GROUP BY id
    )
    SELECT e.id, e.cmetadata->>'url', e.cmetadata->>'heading',
           (e.cmetadata->>'chunk_index')::int, e.document, fused.distance
    FROM fused JOIN langchain_pg_embedding AS e ON e.id = fused.id
    ORDER BY fused.score DESC, fused.distance NULLS LAST, e.id
    LIMIT %(k)s
"""


def hybrid_search(question: str, k: int, model: str | None = None,
                  collection: str | None = None) -> list[Hit]:
    """Vektör ve FTS'nin ilk 50 hit'ini tek sorguda RRF ile birleştirir.

    Türkçe sorular ile İngilizce belgeler genellikle yalnız ortak teknik
    terimlerde eşleşir. OR sorgusu bu eşleşmeleri tek terimden de bulur.

    Args:
        question: Aranacak kullanıcı sorusu.
        k: Döndürülecek en yüksek hit sayısı.
        model: Soru vektörünü üreten model.
        collection: Aranacak collection. Boşsa model adı kullanılır.

    Returns:
        RRF sırasındaki hit'ler. Yalnız FTS'deki hit'in distance alanı boştur.

    Raises:
        KeyError: PostgreSQL bağlantı ayarı eksikse.
        psycopg.Error: Arama sorgusu başarısızsa.
    """
    # Noktalama ve tsquery operatörlerini çıkar. Boş sorguda FTS hit üretmez.
    tokens = re.findall(r"[^\W_]+", question.casefold())
    params = {
        "collection": collection or model or EMBEDDING_MODEL,
        "qvec": json.dumps(get_embeddings(model).embed_query(question), allow_nan=False),
        "terms": " | ".join(dict.fromkeys(tokens)),
        "k": k,
    }
    # Vektör ve FTS adaylarını ayrı limitlerle aynı collection'dan getir.
    with psycopg.connect(get_pg_dsn()) as connection:
        rows = connection.execute(_HYBRID_SQL, params).fetchall()
    return [Hit(*row, rank) for rank, row in enumerate(rows, start=1)]


def cosine_distance(question: str, chunk_id: str, model: str | None = None,
                    collection: str | None = None) -> float | None:
    """FTS ile bulunan bir chunk'ın cosine distance değerini gerektiğinde hesaplar.

    Hybrid sonuç vektör listesinin kapsamını korur. İlk hit yalnız FTS ile
    geldiyse bu işlevle o chunk'ın vektör mesafesi de kaydedilebilir.

    Args:
        question: Aranan kullanıcı sorusu.
        chunk_id: Mesafesi ölçülecek chunk kimliği.
        model: Soru vektörünü üreten model.
        collection: Chunk'ın bulunduğu collection. Boşsa model adı kullanılır.

    Returns:
        Cosine distance veya chunk artık bulunmuyorsa None.

    Raises:
        KeyError: PostgreSQL bağlantı ayarı eksikse.
        psycopg.Error: Mesafe sorgusu başarısızsa.
    """
    # shortcut: Yalnız FTS ile bulunan ilk hit için soru tekrar embed edilir. Sık oluşursa sorgu vektörünü paylaş.
    qvec = json.dumps(get_embeddings(model).embed_query(question), allow_nan=False)
    # Küresel kimliğe ek olarak collection kapsamını da doğrula.
    with psycopg.connect(get_pg_dsn()) as connection:
        row = connection.execute(
            """
            SELECT e.embedding <=> %s::vector
            FROM langchain_pg_embedding AS e
            JOIN langchain_pg_collection AS c ON c.uuid = e.collection_id
            WHERE c.name = %s AND e.id = %s
            """,
            (qvec, collection or model or EMBEDDING_MODEL, chunk_id),
        ).fetchone()
    return row[0] if row else None
