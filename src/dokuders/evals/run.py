"""F05 retrieval yapılandırmasını ölçer ve yerel sonuçları Phoenix'e taşıyabilir."""

import argparse
import json
import logging
import math
from collections.abc import Callable
from functools import partial
from statistics import mean

import psycopg

from dokuders.config import EMBEDDING_CANDIDATES, get_pg_dsn
from dokuders.evals import EVALS_DIR, cache_path, collection_name, normalize, write_text
from dokuders.rag.search import (
    Hit,
    cosine_distance,
    ensure_fts,
    hybrid_search,
    vector_search,
)

logger = logging.getLogger(__name__)
SCORE_KEYS = ("recall@5", "rr@10", "evidence_hit@5")
MEAN_KEYS = ("recall@5", "mrr@10", "evidence_hit@5", "context_chars")
THRESHOLD_SCOPE = "örneklem içi"


def collection_urls(collection: str) -> set[str]:
    """Collection'da en az bir chunk'ı bulunan sayfa adreslerini getirir."""
    try:
        with psycopg.connect(get_pg_dsn()) as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT e.cmetadata->>'url'
                FROM langchain_pg_embedding AS e
                JOIN langchain_pg_collection AS c ON c.uuid = e.collection_id
                WHERE c.name = %s AND e.cmetadata->>'url' IS NOT NULL
                """,
                (collection,),
            ).fetchall()
    except psycopg.errors.UndefinedTable:
        # Henüz embedding tabloları kurulmadıysa collection boştur.
        return set()
    return {url for (url,) in rows}


def score_retrieval(urls: list[str], context: str, expected_url: str, evidence: str) -> dict:
    """Sıralı sayfaları ve bağlamı tek bir cevaplanabilir örnek üzerinden puanlar.

    Recall ve reciprocal rank sayfanın bulunmasını, evidence ise modele
    verilecek metinde alıntının tamamının bulunmasını ölçer.

    Args:
        urls: İlk görülme sırasındaki sayfa URL'leri.
        context: Seçilen chunk veya parent metinleri.
        expected_url: Doğru sayfanın adresi.
        evidence: Doğru sayfa metnindeki alıntı.

    Returns:
        Recall@5, reciprocal rank@10 ve evidence hit@5 puanları.
    """
    # Yalnız ilk on sayfa reciprocal rank değerini etkiler.
    pages = list(dict.fromkeys(urls))[:10]
    rank = pages.index(expected_url) + 1 if expected_url in pages else math.inf
    # Chunk sınırları ve satır kırılımları alıntı eşleşmesini bozmasın.
    excerpt = normalize(evidence)
    return {
        "recall@5": float(rank <= 5),
        "rr@10": 1 / rank,
        "evidence_hit@5": float(bool(excerpt) and excerpt in normalize(context)),
    }


def load_sections(sections: list[tuple[str, str]], collection: str) -> list[str]:
    """Aynı collection'daki seçili bölümlerin chunk metinlerini sıralar.

    Retriever sırası bölümler arasında, chunk_index ise ilgili bölümün
    içinde korunur. Tek sorgu, aynı bölümü her hit için yeniden okumaz.

    Args:
        sections: İlk görüldüğü sırada tekil URL ve başlık yolu çiftleri.
        collection: İlk retrieval sorgusunda kullanılan collection.

    Returns:
        Bölüm ve chunk sırasındaki metinler.

    Raises:
        KeyError: PostgreSQL bağlantı ayarı eksikse.
        psycopg.Error: Bölüm sorgusu başarısızsa.
    """
    if not sections:
        return []
    urls, headings = zip(*sections)
    # Ordinality, birden çok bölüm seçildiğinde hit sırasını korur.
    # shortcut: Bölümü chunk metinlerinden kurar, overlap ve prefix tekrarları kalır. Özgün metin gerekirse bölüm metnini sakla.
    with psycopg.connect(get_pg_dsn()) as connection:
        rows = connection.execute(
            """
            SELECT e.document
            FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY AS s(url, heading, position)
            JOIN langchain_pg_embedding AS e
              ON e.cmetadata->>'url' = s.url AND e.cmetadata->>'heading' = s.heading
            JOIN langchain_pg_collection AS c ON c.uuid = e.collection_id
            WHERE c.name = %s
            ORDER BY s.position, (e.cmetadata->>'chunk_index')::int, e.id
            """,
            (list(urls), list(headings), collection),
        ).fetchall()
    return [row[0] for row in rows]


def retrieve(
    question: str,
    search: Callable[[str, int], list[Hit]],
    sections: Callable[[list[tuple[str, str]]], list[str]] | None = None,
    distance: Callable[[str, str], float | None] | None = None,
    vector: Callable[[str, int], list[Hit]] | None = None,
) -> dict:
    """Sayfa sırasını, bağlamı ve ilk hit ile en yakın vektörün mesafelerini üretir.

    Sayfa metrikleri otuz hit'ten hesaplanır. Bağlam yalnız ilk beş hit'i
    kullanır, böylece parent seçeneği sıralamayı değiştirmeden ölçülür.

    Args:
        question: Dataset sorusu.
        search: Soru ile hit limitini alan seçili retriever.
        sections: Parent açıksa tüm bölüm chunk'larını yükleyen işlev.
        distance: İlk hit yalnız FTS'den geldiyse mesafeyi hesaplayan işlev.
        vector: Hybrid aramada en yakın vektör hit'ini getiren işlev.

    Returns:
        Sayfa sırası, bağlam ve iki cosine distance değeri.
    """
    hits = search(question, 30)
    urls = list(dict.fromkeys(hit.url for hit in hits))
    top = hits[:5]
    # Aynı bölüm ilk beş hit'te tekrarlansa da bağlama yalnız bir kez ekle.
    if sections is not None:
        keys = list(dict.fromkeys((hit.url, hit.heading) for hit in top))
        texts = sections(keys)
    else:
        texts = [hit.text for hit in top]

    # Yalnız FTS ile gelen ilk hit'in mesafesini de kaydet.
    top1_distance = hits[0].distance if hits else None
    if hits and top1_distance is None and distance is not None:
        top1_distance = distance(question, hits[0].id)
    vector_hits = vector(question, 1) if vector is not None else hits
    best_vector_distance = vector_hits[0].distance if vector_hits else None
    return {"urls": urls, "context": "\n\n".join(texts), "top1_distance": top1_distance,
            "best_vector_distance": best_vector_distance}


def select_threshold(distances: list[tuple[float | None, bool]]) -> dict | None:
    """Balanced accuracy değerini büyüten cosine distance eşiğini seçer.

    Aynı mesafedeki örnekler birlikte sınıflanır. Eşit puanda daha düşük
    eşik seçilir. Mesafesi olmayan örnekler cevaplanamaz sayılır.

    Args:
        distances: En yakın vektör mesafesi ve örneğin gerçek cevaplanabilirliği.

    Returns:
        Eşik, iki sınıfın doğru sınıflandırma oranı ve balanced accuracy.
        İki sınıf veya sonlu ölçüm yoksa None.
    """
    positives = sum(answerable for _, answerable in distances)
    negatives = len(distances) - positives
    values = sorted({d for d, _ in distances if d is not None and math.isfinite(d)})
    if not values or not positives or not negatives:
        return None

    # Uç kararları ve komşu farklı mesafeler arasındaki her bölünmeyi dene.
    thresholds = [values[0]]
    thresholds.extend(max(low + (high - low) / 2, math.nextafter(low, high))
                      for low, high in zip(values, values[1:]))
    thresholds.append(math.nextafter(values[-1], math.inf))
    best = None
    best_count = -1
    for threshold in thresholds:
        # Eşiğin altındaki sonlu mesafeler cevaplanabilir sınıfına girer.
        true_positives = true_negatives = 0
        for distance, answerable in distances:
            predicted = distance is not None and math.isfinite(distance) and distance < threshold
            true_positives += predicted and answerable
            true_negatives += not predicted and not answerable
        # Tamsayı ile kıyaslamak, eşit puanlarda yuvarlama kaynaklı seçimleri önler.
        count = true_positives * negatives + true_negatives * positives
        if count > best_count:
            best_count = count
            best = {
                "threshold": threshold,
                "scope": THRESHOLD_SCOPE,
                "answerable_rate": true_positives / positives,
                "unanswerable_rate": true_negatives / negatives,
                "balanced_accuracy": count / (2 * positives * negatives),
            }
    return best


def evaluate(rows: list[dict], retrieval: Callable[[str], dict]) -> dict:
    """Dataset'i ölçer ve cevaplanabilir örneklerden ortalamaları hesaplar.

    Negatif sorular eşiğe girer. Retrieval ortalamalarına yalnız doğru
    sayfası ve alıntısı olan örnekler katılır.

    Args:
        rows: JSONL veri setinden okunan kayıtlar.
        retrieval: Bir soru için sayfaları, bağlamı ve mesafeleri döndüren işlev.

    Returns:
        Örnek sonuçları, kaynak ve genel ortalamalar, eşik değerleri.
    """
    per_row = []
    groups = {"overall": []}
    for row in rows:
        result = retrieval(row["question"])
        # Sonuç dosyasında tam bağlam yerine uzunluğu ve denetlenebilir sayfa sırasını sakla.
        scores = dict.fromkeys(SCORE_KEYS)
        group = groups.setdefault(row["source"], [])
        if row["answerable"]:
            scores = score_retrieval(result["urls"], result["context"], row["expected_url"], row["evidence"])
        measurement = {**row, **scores, "urls": result["urls"], "context_chars": len(result["context"]),
                       "top1_distance": result["top1_distance"],
                       "best_vector_distance": result["best_vector_distance"]}
        per_row.append(measurement)
        if row["answerable"]:
            group.append(measurement)
            groups["overall"].append(measurement)

    # RR örnek değerleri MRR olarak raporlanır.
    aggregates = {
        name: {**{key: mean(row[field] for row in group) if group else None
                  for key, field in zip(MEAN_KEYS, (*SCORE_KEYS, "context_chars"), strict=True)},
               "count": len(group)}
        for name, group in groups.items()
    }
    threshold = select_threshold([(row["best_vector_distance"], row["answerable"]) for row in per_row])
    return {"aggregates": aggregates, "threshold": threshold, "rows": per_row}


def metric_cell(metric: str, value: float | None) -> str:
    """Terminal ve Markdown tablosunda sayıları ortak biçime dönüştürür."""
    if value is None:
        return "—"
    if metric == "threshold":
        return repr(value)
    return f"{value:.1f}" if metric == "context_chars" else f"{value:.3f}"


def print_summary(result: dict) -> None:
    """Kaynak ortalamalarını ve varsa eşik oranlarını terminalde gösterir."""
    print(f"{'Kaynak':<12} {'Recall@5':>10} {'MRR@10':>10} {'Evidence@5':>10} {'Bağlam':>10}")
    for name, values in result["aggregates"].items():
        cells = " ".join(f"{metric_cell(key, values[key]):>10}" for key in MEAN_KEYS)
        print(f"{name:<12} {cells}")
    if threshold := result["threshold"]:
        print(f"Eşik {threshold['threshold']} ({THRESHOLD_SCOPE}) | cevaplanabilir {threshold['answerable_rate']:.1%}"
              f" | cevaplanamaz {threshold['unanswerable_rate']:.1%}"
              f" | balanced accuracy {threshold['balanced_accuracy']:.1%}")


def main() -> None:
    """Bir retrieval deneyi çalıştırır ve önce yerel JSON sonucunu kaydeder.

    Yerel sonuç, Phoenix bağlantısı veya deney kaydı başarısız olduğunda
    incelenebilir kalır. Phoenix isteğe bağlı bir ikinci çalıştırmadır.

    Raises:
        OSError: Dataset veya sonuç dosyası erişilemezse.
        SystemExit: Cache'teki sayfalar eksik ve kısmi ölçüme izin verilmemişse.
        RuntimeError: Hedef collection hiç hit döndürmezse.
        psycopg.Error: Veritabanı hazırlığı veya retrieval başarısızsa.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=EMBEDDING_CANDIDATES, required=True)
    parser.add_argument("--variant", choices=("base", "prefix"), required=True)
    parser.add_argument("--search", choices=("vector", "hybrid"), required=True)
    parser.add_argument("--parent", action="store_true")
    parser.add_argument("--phoenix", action="store_true")
    parser.add_argument("--allow-partial", action="store_true", help="Cache'teki bazı sayfalar eksik olsa da ölç.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)

    # Aynı collection'ı retrieval ve parent bağlamı için seç.
    config = {"model": args.model, "variant": args.variant, "search": args.search, "parent": args.parent}
    collection = collection_name(args.model, args.variant)
    pages = json.loads((EVALS_DIR / "corpus.json").read_text(encoding="utf-8"))
    cached = {page["url"] for page in pages if cache_path(page["url"]).is_file()}
    missing = cached - collection_urls(collection)
    page_count = len(cached) - len(missing)
    print(f"{collection}: {page_count}/{len(cached)} sayfa")
    if missing and not args.allow_partial:
        examples = "\n".join(sorted(missing)[:10])
        raise SystemExit(f"Collection'da {len(missing)} cache sayfası eksik. "
                         f"Kısmi ölçüm için --allow-partial kullanın.\n{examples}")

    options = {"model": args.model, "collection": collection}
    vector = partial(vector_search, **options)
    search = vector
    fallback = None
    if args.search == "hybrid":
        # API boş veritabanıyla başlamışsa index hazırlığını burada da tamamla.
        ensure_fts()
        search = partial(hybrid_search, **options)
        fallback = partial(cosine_distance, **options)
    retrieval = partial(retrieve, search=search, distance=fallback,
                        vector=vector if args.search == "hybrid" else None,
                        sections=partial(load_sections, collection=collection) if args.parent else None)

    # Phoenix'e geçmeden önce sonuçları dosyaya ve terminale yaz.
    rows = [json.loads(line) for line in (EVALS_DIR / "dataset.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]
    result = {"config": config, "page_count": page_count, "corpus_page_count": len(cached),
              **evaluate(rows, retrieval)}
    if not any(row["urls"] for row in result["rows"]):
        raise RuntimeError(f"Dataset boş veya collection hiç hit döndürmedi: {collection}")
    directory = EVALS_DIR / "results"
    directory.mkdir(parents=True, exist_ok=True)
    slug = args.model.replace("/", "-")
    suffix = "__parent" if args.parent else ""
    path = directory / f"{slug}__{args.variant}__{args.search}{suffix}.json"
    write_text(path, json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    print_summary(result)
    print(path)

    if args.phoenix:
        try:
            from dokuders.evals.phoenix import publish_experiment

            publish_experiment(rows, config, retrieval)
        except Exception:
            logger.exception("Phoenix deneyi başarısız. Yerel sonuç: %s", path)


if __name__ == "__main__":
    main()
