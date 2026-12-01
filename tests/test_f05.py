"""F05 ölçümlerini ağ ve veritabanı olmadan sınar."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokuders.rag import chunking, store

FIXTURES = Path(__file__).with_name("fixtures")


@pytest.mark.parametrize(("model", "query", "document"), [
    ("intfloat/multilingual-e5-large", "query: soru", "passage: belge"),
    ("qwen/qwen3-embedding-8b",
     "Instruct: Given a question in Turkish, retrieve English documentation passages that answer it\nQuery: soru",
     "belge"),
    ("baai/bge-m3", "soru", "belge"),
    ("openai/text-embedding-3-small", "soru", "belge"),
])
def test_embedding_prefixes(monkeypatch, model, query, document):
    """Sahte istemcide sorgunun ve belge grubunun eğitim biçimini doğrular."""
    fake = SimpleNamespace(embed_query=lambda text: text, embed_documents=lambda texts: texts)
    monkeypatch.setattr(store, "OpenAIEmbeddings", lambda **kwargs: fake)
    embeddings = store.get_embeddings(model, api_key="test-embedding-key")
    assert embeddings.embed_query("soru") == query
    assert embeddings.embed_documents(["belge", "ikinci"]) == [document, document[:-5] + "ikinci"]


def test_heading_prefix():
    """Başlık yolu yalnız aday metnine eklenir ve metadata aynı kalır."""
    text = "# Guide\n\n## Models\n\nUse a model."
    base = chunking.chunk_markdown(text, "url", "dbt")
    prefixed = chunking.chunk_markdown(text, "url", "dbt", heading_prefix=True)
    assert prefixed[-1].page_content == f"Guide > Models\n\n{base[-1].page_content}"
    assert prefixed[-1].metadata == base[-1].metadata
    assert chunking.chunk_markdown("No headings.", "url", "dbt", True)[0].page_content == "No headings."


def test_corpus_filters_real_tocs(monkeypatch):
    """TOC sırasını koruyarak rehberleri seçer ve API referansını dışarıda bırakır.

    Gerçek envanter biçimleri, bölüm yollarının canlı kaynaklarla uyumlu
    kalmasını sağlar. Ağ yerine dosyalar MCP aracının girişinde kullanılır.

    Args:
        monkeypatch: MCP bağlantısının ve kaynak indirmelerinin sahtelerini kurar.
    """
    import httpx

    from dokuders.evals import corpus
    from dokuders.mcp_server import server

    def fetch_text(url):
        """dbt TOC metnini verir ve diğer llms.txt dosyalarını eksik gösterir."""
        if "getdbt.com" in url:
            # Eski fixture'ın yanında güncel build yolunu da gerçek parser'a ver.
            text = (FIXTURES / "dbt_llms_sample.txt").read_text()
            return text + (
                "\n## Docs\n"
                "- [Unit tests](https://docs.getdbt.com/docs/build/unit-tests.md)\n"
                "- [Models](https://docs.getdbt.com/docs/build/models.md)\n"
                "- [Examples](https://docs.getdbt.com/docs/building/examples.md)\n"
            ), "text/plain"
        raise httpx.HTTPStatusError("missing", request=httpx.Request("GET", url),
                                    response=httpx.Response(404))

    def fetch_bytes(url):
        """İlgili Sphinx kaynağının gerçek envanterini dosyadan verir."""
        name = "airflow" if "airflow.apache" in url else "pyspark"
        return (FIXTURES / f"{name}_objects.inv").read_bytes(), "application/octet-stream"

    async def call_tool(name, **kwargs):
        """Ağ taşımacılığı yerine gerçek MCP aracını çağırır."""
        assert name == "get_toc"
        return await server.get_toc(**kwargs)

    # Sıra ve alt bölüm davranışını gerçek parser çıktısı üzerinden denetle.
    monkeypatch.setattr(server, "fetch_text", fetch_text)
    monkeypatch.setattr(server, "fetch_bytes", fetch_bytes)
    monkeypatch.setattr(corpus, "call_mcp_tool", call_tool)
    pages = asyncio.run(corpus.build_corpus())
    dbt = [p["url"] for p in pages if p["source"] == "dbt"]
    airflow = [p["url"] for p in pages if p["source"] == "airflow"]
    spark = [p["url"] for p in pages if p["source"] == "pyspark"]
    assert dbt == ["https://docs.getdbt.com/docs/build/unit-tests.md",
                   "https://docs.getdbt.com/docs/build/models.md"]
    assert any(url.endswith("/best-practices.html") for url in airflow)
    assert any("/core-concepts/" in url for url in airflow)
    assert any("/getting_started/testing_pyspark.html" in url for url in spark)
    assert not any("/reference/" in url or "/_api/" in url for url in spark + airflow)
    for source, urls in (("dbt", dbt), ("airflow", airflow), ("pyspark", spark)):
        spec = next(spec for spec in corpus.CORPUS if spec["source"] == source)
        toc = asyncio.run(server.get_toc(spec["toc_url"], query="", limit=10000))
        assert urls == list(dict.fromkeys(p["url"] for p in toc["entries"] if p["url"] in urls))


def test_generate_retries_evidence_after_whitespace_normalization():
    """Sahte LLM ilk uydurma alıntıdan sonra sayfadaki alıntıyla kabul edilir."""
    from dokuders.evals.generate import Answerable, generate_answerable

    fake = SimpleNamespace(invoke=lambda _: next(replies))
    evidence = "Configure the model before you run the example."
    replies = iter([Answerable(question="Soru?", evidence=text, answer="Yanıt")
                    for text in ("This fabricated quotation does not appear on the page.", evidence)])
    assert generate_answerable(fake, evidence.replace("before", "\n  before")).evidence == evidence


def test_generate_skips_two_invalid_evidence_attempts(caplog):
    """İkinci alıntı da sayfada bulunamazsa kaynak kayda geçer."""
    from dokuders.evals.generate import Answerable, generate_answerable

    fake = SimpleNamespace(invoke=lambda _: Answerable(
        question="Soru?", evidence="Made up.", answer="Yanıt"))
    assert generate_answerable(fake, "Use the model.", "page-url") is None
    assert "page-url" in caplog.text


@pytest.mark.parametrize("length", [39, 40, 400, 401])
def test_generate_checks_normalized_evidence_length(length):
    """Sayfada bulunan alıntının boyutunu boşluklar normalleştikten sonra ölçer."""
    from unittest.mock import Mock

    from dokuders.evals.generate import Answerable, generate_answerable

    evidence = "a\n   " + "b" * (length - 2)
    model = Mock()
    model.invoke.return_value = Answerable(question="Soru?", evidence=evidence, answer="Yanıt.")
    if 40 <= length <= 400:
        assert generate_answerable(model, evidence).evidence == evidence
        assert model.invoke.call_count == 1
    else:
        assert generate_answerable(model, evidence) is None
        assert model.invoke.call_count == 2


def test_generation_schemas_have_no_length_constraints():
    """Sağlayıcıya gönderilen JSON şemalarında uzunluk sınırı olmadığını doğrular."""
    from dokuders.evals.generate import Answerable, Unanswerable

    for schema in (Answerable, Unanswerable):
        for field in schema.model_json_schema()["properties"].values():
            assert not field.keys() & {"minLength", "maxLength", "minItems", "maxItems"}


@pytest.mark.parametrize("second_count", [4, 7])
def test_generate_retries_short_negative_lists_then_fails_or_trims(tmp_path, monkeypatch, second_count):
    """Kısa negatif listeyi bir kez yeniden ister ve en çok beş soru tutar."""
    from unittest.mock import Mock

    from dokuders.evals.generate import Unanswerable, generate_rows

    questions = [f"Kapsam dışı {n}?" for n in range(7)]
    model = Mock()
    negatives = Mock()
    negatives.invoke.side_effect = [Unanswerable(questions=questions[:count]) for count in (4, second_count)]
    model.with_structured_output.return_value = negatives
    monkeypatch.chdir(tmp_path)
    pages = [{"url": "offline-missing-page", "source": "dbt", "title": "Models"}]
    if second_count < 5:
        with pytest.raises(RuntimeError, match="dbt"):
            generate_rows(pages, model)
    else:
        assert [row["question"] for row in generate_rows(pages, model)] == questions[:5]
    assert negatives.invoke.call_count == 2


def test_metrics_rank_unique_urls_and_normalize_evidence():
    """Sayfa sırası tekrarlardan etkilenmez, alıntı boşluklardan etkilenmez."""
    from dokuders.evals.run import score_retrieval

    result = score_retrieval(["first", "first", "target"], "A first\n\nsecond line.", "target", "first second")
    assert result == {"recall@5": 1.0, "rr@10": 0.5, "evidence_hit@5": 1.0}
    pages = [str(index) for index in range(11)]
    assert score_retrieval(pages, "", "5", "abc")["recall@5"] == 0
    assert score_retrieval(pages, "", "10", "abc")["rr@10"] == 0


def test_retrieval_parent_context_dedupes_sections_and_keeps_order():
    """Sahte aramadan aynı bölüme ait hit'ler gelse de bölüm bir kez okunur."""
    from dokuders.evals.run import retrieve
    from dokuders.rag.search import Hit

    hits = [
        Hit("b", "a", "H", 1, "second", 0.2, 1),
        Hit("a", "a", "H", 0, "first", 0.3, 2),
        Hit("c", "b", "H", 0, "other", 0.4, 3),
    ]

    def sections(keys):
        """Seçilen bölüm çiftlerinin tekilleştirildiğini doğrular."""
        assert keys == [("a", "H"), ("b", "H")]
        return ["first", "second", "other"]

    result = retrieve("soru", lambda *_: hits, sections)
    assert result == {"urls": ["a", "b"], "context": "first\n\nsecond\n\nother",
                      "top1_distance": 0.2, "best_vector_distance": 0.2}


def test_threshold_balances_rates_and_respects_ties():
    """Eşik iki sınıfa eşit ağırlık verir ve eşit mesafeleri birlikte sınıflar."""
    from dokuders.evals.run import select_threshold

    result = select_threshold([(0.1, True), (0.2, True), (0.2, False), (0.4, False)])
    assert result["balanced_accuracy"] == pytest.approx(0.75)
    assert result["threshold"] == pytest.approx(0.15)
    assert result["answerable_rate"] == 0.5
    assert result["unanswerable_rate"] == 1.0


def test_rrf_fuses_a_shared_hit_above_single_list_winners():
    """Ortak üçüncü sıranın katkıları tek listenin birinci sırasını geçer."""
    import sqlite3
    from contextlib import closing

    from dokuders.rag.search import rrf_score_sql

    # Gerçek SQL ifadesini RRF dışında PostgreSQL özelliği gerektirmeyen küçük adaylarla çalıştır.
    with closing(sqlite3.connect(":memory:")) as connection:
        scores = dict(connection.execute(f"""
            WITH ranks(id, rank) AS (
                VALUES ('a', 1), ('b', 2), ('shared', 3), ('c', 1), ('d', 2), ('shared', 3)
            )
            SELECT id, {rrf_score_sql()} FROM ranks GROUP BY id
        """))
    assert scores["a"] == pytest.approx(1 / 61)
    assert scores["shared"] == pytest.approx(2 / 63)
    assert max(scores, key=scores.get) == "shared"


def test_ingest_uses_shared_cache_and_skips_failed_fetch(tmp_path, monkeypatch):
    """İki model aynı başarılı indirmeyi paylaşır ve başarısız sayfayı dizinlemez.

    Cache, embedding karşılaştırmasında girdi değişimini önler. Bir MCP
    hatasından sonra diğer sayfalar da işlenebilmelidir.

    Args:
        tmp_path: Corpus cache'i için geçici çalışma dizini.
        monkeypatch: Çalışma dizinini ve dış çağrıları değiştirir.
    """
    from dokuders.evals import cache_path, ingest

    calls = []
    writes = []

    async def fetch(url):
        """Bir URL için hata, diğerinde aynı Markdown'ı döndürür."""
        calls.append(url)
        if url == "missing":
            raise RuntimeError("not found")
        return "# Guide\n\nA paragraph."

    def save(text, url, source, **options):
        """Dizinleme girdilerini ve hedef collection'ı kaydeder."""
        writes.append((text, url, options["collection"], options["heading_prefix"]))
        return 1

    # Hatalı sayfadan sonra geçerli bir sayfa gelsin ve ikinci model cache'i kullansın.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ingest, "fetch_page_via_mcp", fetch)
    monkeypatch.setattr(ingest, "ingest_markdown", save)
    pages = [{"url": "missing", "source": "dbt"}, {"url": "ok", "source": "dbt"}]
    asyncio.run(ingest.ingest_corpus(pages, "baai/bge-m3", False))
    asyncio.run(ingest.ingest_corpus(pages, "openai/text-embedding-3-small", True))
    assert calls == ["missing", "ok", "missing"]
    assert writes == [
        ("# Guide\n\nA paragraph.", "ok", "eval__base__baai/bge-m3", False),
        ("# Guide\n\nA paragraph.", "ok", "eval__prefix__openai/text-embedding-3-small", True),
    ]
    assert cache_path("ok").read_text() == "# Guide\n\nA paragraph."
    assert not cache_path("missing").exists()


def test_ingest_continues_after_embedding_error(tmp_path, monkeypatch, caplog, capsys):
    """Embedding hatasını sayfayla birlikte kaydeder ve kalan sayfaları yükler."""
    from dokuders.evals import cache_path, ingest

    def save(text, url, source, **options):
        """İlk sayfa için modelin giriş boyutu hatasını taklit eder."""
        if url == "large":
            raise RuntimeError("512-token limit")
        return 1

    monkeypatch.chdir(tmp_path)
    for url in ("large", "ok"):
        path = cache_path(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Guide\n\nA paragraph.")
    monkeypatch.setattr(ingest, "ingest_markdown", save)
    pages = [{"url": url, "source": "dbt"} for url in ("large", "ok")]
    asyncio.run(ingest.ingest_corpus(pages, "intfloat/multilingual-e5-large", False))
    assert "large" in caplog.text and "512-token limit" in caplog.text
    assert "1 başarılı, 1 başarısız" in capsys.readouterr().out


def test_generate_dataset_and_review_with_fake_llm(tmp_path, monkeypatch):
    """Generate komutu JSONL, on pozitif örnek ve bütün negatif soruları yazar.

    Sahte model kullanmak, örnek sayısını ve dataset sözleşmesini API
    çağrısı ve değişken model çıktıları olmadan sınar.

    Args:
        tmp_path: Corpus, cache ve dataset için geçici çalışma dizini.
        monkeypatch: Çalışma dizinini ve sohbet modelini değiştirir.
    """
    import json

    from dokuders.evals import EVALS_DIR, cache_path, generate

    evidence = "Configure the model before you run the example."

    def structured_output(schema, **kwargs):
        """İstenen şemaya uygun pozitif veya negatif yanıt döndürür."""
        if schema is generate.Answerable:
            return SimpleNamespace(invoke=lambda _: schema(question="Soru?", evidence=evidence, answer="Yanıt."))
        return SimpleNamespace(invoke=lambda messages: schema(
            questions=[f"{messages[1][1].splitlines()[0]} | Kapsam dışı {n}?" for n in range(6)]))

    # Tek kısa sayfanın dışında her kaynakta on altı uygun aday hazırla.
    monkeypatch.chdir(tmp_path)
    pages = []
    for source in ("dbt", "pyspark", "airflow"):
        for n in range(17):
            url = f"https://example.test/{source}/{n}"
            path = cache_path(url)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("A fact." if n == 0 else (evidence + " ") * 40)
            pages.append({"url": url, "source": source, "title": f"{source} {n}"})
    (EVALS_DIR / "corpus.json").write_text(json.dumps(pages))
    monkeypatch.setattr(generate, "init_chat_model",
                        lambda *_, **__: SimpleNamespace(with_structured_output=structured_output))

    # Bir pozitif örnek, kaynak başına sabit seçim ve beş negatif örnek bekle.
    generate.main()
    dataset = (EVALS_DIR / "dataset.jsonl").read_text()
    rows = [json.loads(line) for line in dataset.splitlines()]
    assert len(rows) == 60
    assert len({row["id"] for row in rows}) == 60
    for source in ("dbt", "pyspark", "airflow"):
        positive = [row for row in rows if row["source"] == source and row["answerable"]]
        assert len(positive) == 15
        assert positive[0]["expected_url"] == f"https://example.test/{source}/4"
        assert all(not row["expected_url"].endswith("/0") for row in positive)
        negative = [row for row in rows if row["source"] == source and not row["answerable"]]
        assert len(negative) == 5
        assert all(row["expected_url"] is None and row["evidence"] is None for row in negative)
    positive_table, negative_table = (EVALS_DIR / "review_sample.md").read_text().strip().split("\n\n")
    assert len(positive_table.splitlines()) == 12
    assert len(negative_table.splitlines()) == 17
    for row in rows:
        if not row["answerable"]:
            assert row["question"].replace("|", r"\|") in negative_table
    assert "Kapsam dışı 5?" not in negative_table
    generate.main()
    assert (EVALS_DIR / "dataset.jsonl").read_text() == dataset


def test_run_refuses_missing_cached_pages_before_scoring(tmp_path, monkeypatch, capsys):
    """Cache kapsamı eksikse puanlama başlamaz ve en çok on URL gösterilir."""
    import json
    import sys
    from unittest.mock import MagicMock

    from dokuders.evals import EVALS_DIR, cache_path, run

    monkeypatch.chdir(tmp_path)
    urls = [f"https://example.test/missing/{n:02d}" for n in range(11)]
    for url in [*urls, "indexed"]:
        path = cache_path(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Cache.")
    (EVALS_DIR / "corpus.json").write_text(json.dumps([{"url": url} for url in [*urls, "indexed", "uncached"]]))
    connect = MagicMock()
    connection = connect.return_value.__enter__.return_value
    connection.execute.return_value.fetchall.return_value = [("indexed",), ("extra",)]
    monkeypatch.setenv("PG_DSN", "postgresql://offline/test")
    monkeypatch.setattr(run.psycopg, "connect", connect)
    monkeypatch.setattr(sys, "argv", ["run", "--model", "baai/bge-m3", "--variant", "base", "--search", "vector"])

    with pytest.raises(SystemExit) as error:
        run.main()
    assert "eval__base__baai/bge-m3: 1/12 sayfa" in capsys.readouterr().out
    assert "--allow-partial" in str(error.value)
    assert all(url in str(error.value) for url in urls[:10])
    assert urls[10] not in str(error.value)
    assert "uncached" not in str(error.value)


@pytest.mark.parametrize("mode", ["vector", "hybrid"])
def test_run_preserves_local_results_when_phoenix_fails(tmp_path, monkeypatch, caplog, capsys, mode):
    """Sahte PGVector ile ölçüp Phoenix hatasında okunabilir JSON ve Markdown üretir.

    Ölçüm, Phoenix'ten bağımsız kaydedilmeli ve negatif sorular yalnız
    eşik için kullanılmalıdır.

    Args:
        tmp_path: Dataset ve deney çıktıları için geçici çalışma dizini.
        monkeypatch: PGVector'u, Phoenix'i ve komut argümanlarını değiştirir.
        caplog: Phoenix hatasının kayda geçtiğini denetler.
    """
    import json
    import sys
    from unittest.mock import MagicMock

    from langchain_core.documents import Document

    from dokuders.evals import EVALS_DIR, cache_path, phoenix, report, run
    from dokuders.rag import search

    def similar(question, k):
        """İki soru için aynı sayfayı farklı cosine distance ile döndürür."""
        assert k == (30 if mode == "vector" else 1)
        doc = Document(id="chunk", page_content="Use the model.", metadata={
            "url": "page", "heading": "Guide", "chunk_index": 0,
        })
        return [(doc, 0.1 if question == "in?" else 0.8)]

    def hybrid(question, k, *, model, collection):
        """En yakın vektör sonucu ilk hybrid hit yerine ayrı aramadan gelir."""
        assert k == 30
        assert model == "baai/bge-m3" and collection == "eval__base__baai/bge-m3"
        distance = 0.9 if question == "in?" else 0.8
        return [search.Hit("fused", "page", "Guide", 1, "Use the model.", distance, 1)]

    def get_store(model, collection):
        """Runner'ın üretim yerine seçilen varyantın collection'ını açtığını doğrular."""
        assert model == "baai/bge-m3"
        assert collection == "eval__base__baai/bge-m3"
        return SimpleNamespace(similarity_search_with_score=similar)

    def fail_publish(*args):
        """Phoenix olmadan önce yerel sonuç dosyasının yazıldığını doğrular."""
        assert path.is_file()
        raise RuntimeError("offline")

    # Komutun normal girişini servis taklitleriyle çalıştır.
    monkeypatch.chdir(tmp_path)
    EVALS_DIR.mkdir()
    path = EVALS_DIR / "results" / f"baai-bge-m3__base__{mode}.json"
    rows = [
        {"id": "a", "source": "dbt", "question": "in?", "answerable": True,
         "expected_url": "page", "evidence": "Use the model.", "answer": "Yanıt."},
        {"id": "b", "source": "dbt", "question": "out?", "answerable": False,
         "expected_url": None, "evidence": None, "answer": None},
    ]
    (EVALS_DIR / "dataset.jsonl").write_text("\n".join(map(json.dumps, rows)))
    (EVALS_DIR / "corpus.json").write_text(json.dumps([{"url": "page"}, {"url": "missing"}]))
    for url in ("page", "missing"):
        cached = cache_path(url)
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text("Cache.")
    connect = MagicMock()
    connection = connect.return_value.__enter__.return_value
    partial = mode == "hybrid"
    connection.execute.return_value.fetchall.return_value = [("page",)] if partial else [("page",), ("missing",)]
    monkeypatch.setenv("PG_DSN", "postgresql://offline/test")
    monkeypatch.setattr(run.psycopg, "connect", connect)
    monkeypatch.setattr(search, "get_vectorstore", get_store)
    monkeypatch.setattr(run, "hybrid_search", hybrid)
    monkeypatch.setattr(run, "ensure_fts", lambda: None)
    monkeypatch.setattr(phoenix, "publish_experiment", fail_publish)
    monkeypatch.setattr(sys, "argv", ["run", "--model", "baai/bge-m3", "--variant", "base",
                                      "--search", mode, "--phoenix", *(["--allow-partial"] if partial else [])])
    run.main()

    # Yerel rapor yalnız pozitif örnekten retrieval ortalaması alır.
    result = json.loads(path.read_text())
    indexed = 1 if partial else 2
    assert f"eval__base__baai/bge-m3: {indexed}/2 sayfa" in capsys.readouterr().out
    assert result["page_count"] == indexed and result["corpus_page_count"] == 2
    assert result["aggregates"]["overall"]["count"] == 1
    assert result["aggregates"]["overall"]["recall@5"] == 1
    assert result["rows"][1]["evidence_hit@5"] is None
    assert result["rows"][0]["top1_distance"] == (0.1 if mode == "vector" else 0.9)
    assert [row["best_vector_distance"] for row in result["rows"]] == [0.1, 0.8]
    assert result["threshold"]["threshold"] == pytest.approx(0.45)
    assert result["threshold"]["balanced_accuracy"] == 1
    assert result["threshold"]["scope"] == "örneklem içi"
    assert "Phoenix deneyi başarısız" in caplog.text
    report.main()
    summary = path.with_name("summary.md").read_text()
    assert f"| baai/bge-m3 | base | {mode} | Hayır |" in summary
    assert "dbt MRR@10" in summary
    assert "örneklem içi" in summary
    assert "başlık yolunu başlıklı her chunk'ta tekrarlar" in summary
    assert "aynı başlık yoluna sahip bölümleri birleştirir" in summary


def test_phoenix_uses_named_dataset_and_unscored_negative(monkeypatch):
    """Phoenix SDK sınırında dataset alanlarını ve evaluator davranışını doğrular.

    SDK'nın gerçek evaluator bağlaması kullanılır. Ağ çağrıları bir kayıt
    nesnesi ve deney çağrısı taklidiyle yerel kalır.

    Args:
        monkeypatch: Phoenix istemcisi ve deney çağrısını değiştirir.
    """
    import phoenix.client as phoenix_client
    import phoenix.client.experiments as phoenix_sdk

    from dokuders.evals import phoenix

    datasets = {}

    def get_dataset(*, dataset):
        """İlk çağrıda eksik dataset hatası, sonrakinde örnekleri verir."""
        if dataset not in datasets:
            raise ValueError(f"Dataset not found: {dataset}")
        return datasets[dataset]

    def create_dataset(*, name, examples):
        """Gönderilen örnekleri saklar ve ikinci oluşturmayı engeller."""
        assert name == "dokuders-retrieval-v1" and name not in datasets
        assert examples[0] == {
            "input": {"question": "inside?", "source": "dbt"},
            "output": {"expected_url": "page", "evidence": "A fact."},
            "metadata": {"answerable": True, "id": "a"},
        }
        datasets[name] = examples
        return examples

    def experiment(**kwargs):
        """SDK evaluator'larına gerçek task, expected ve metadata değerlerini bağlar."""
        assert kwargs["experiment_name"] == "baai/bge-m3 | base | hybrid+parent"
        assert kwargs["experiment_metadata"] == config
        for example in kwargs["dataset"]:
            output = kwargs["task"](example["input"])
            for key, evaluate in kwargs["evaluators"].items():
                evaluator = phoenix_sdk.create_evaluator(name=key)(evaluate)
                score = evaluator.evaluate(output=output, expected=example["output"],
                                           metadata=example["metadata"]).get("score")
                assert score == (1.0 if example["metadata"]["answerable"] else None)

    # Aynı veri setiyle ikinci deneyde var olan örnekler yeniden kullanılmalı.
    client = SimpleNamespace(datasets=SimpleNamespace(get_dataset=get_dataset, create_dataset=create_dataset))
    monkeypatch.setattr(phoenix_sdk, "run_experiment", experiment)
    monkeypatch.setattr(phoenix_client, "Client", lambda **kwargs: client)
    rows = [
        {"id": "a", "source": "dbt", "question": "inside?", "answerable": True,
         "expected_url": "page", "evidence": "A fact."},
        {"id": "b", "source": "dbt", "question": "outside?", "answerable": False,
         "expected_url": None, "evidence": None},
    ]
    config = {"model": "baai/bge-m3", "variant": "base", "search": "hybrid", "parent": True}
    for _ in range(2):
        phoenix.publish_experiment(rows, config, lambda _: {"urls": ["page"], "context": "A fact."})


def test_hybrid_parameters_and_fts_only_distance(monkeypatch):
    """Hybrid SQL girdilerini bağlar ve yalnız FTS ile gelen ilk hit'in mesafesini ölçer.

    Ham soru, tsquery işleçlerine dönüşmemelidir. Eşik için hesaplanan
    mesafe, hybrid Hit üzerindeki boş vektör sırası alanını değiştirmez.

    Args:
        monkeypatch: Embedding ve PostgreSQL çağrılarını değiştirir.
    """
    from unittest.mock import MagicMock

    from dokuders.evals.run import retrieve
    from dokuders.rag import search

    connection = MagicMock()
    connection.execute.return_value.fetchall.return_value = [
        ("fts", "guide", "Models", 2, "Use a model.", None),
        ("vec", "other", "Setup", 3, "Set it up.", 0.2),
    ]
    connection.execute.return_value.fetchone.return_value = (0.7,)
    monkeypatch.setenv("PG_DSN", "postgresql://offline/test")
    monkeypatch.setattr(search.psycopg, "connect", lambda _: connection)
    connection.__enter__.return_value = connection
    monkeypatch.setattr(search, "get_embeddings",
                        lambda _: SimpleNamespace(embed_query=lambda _: [0.25, 0.75]))

    # Kullanıcı girdisi tsquery sözdizimine ve SQL metnine doğrudan girmesin.
    question = "Model & !veri:__ * model?"
    hits = search.hybrid_search(question, 30, "test", "eval collection")
    query, params = connection.execute.call_args.args
    assert "eval collection" not in query and question not in query
    assert params == {"collection": "eval collection", "qvec": "[0.25, 0.75]",
                      "terms": "model | veri", "k": 30}
    assert [(hit.id, hit.distance, hit.rank) for hit in hits] == [("fts", None, 1), ("vec", 0.2, 2)]

    # İlk fused hit'in vektör mesafesi, ikinci hit'in vektör sırasıyla karışmasın.
    result = retrieve(question, lambda *_: hits,
                      distance=lambda text, chunk: search.cosine_distance(text, chunk, "test", "eval collection"))
    assert result["top1_distance"] == 0.7
    assert connection.execute.call_args.args[1] == ("[0.25, 0.75]", "eval collection", "fts")


def test_ingest_namespaces_chunk_ids_by_collection(monkeypatch):
    """Aynı model ve URL için taban ve prefix kayıtlarının kimliklerini ayırır.

    PGVector chunk kimliği tablo genelinde birincil anahtardır. Bir
    varyantın yazılması diğerinin aynı kimlikli kaydına çarpmamalıdır.

    Args:
        monkeypatch: Embedding istemcisini ve transaction bağlantısını değiştirir.
    """
    from unittest.mock import MagicMock

    from dokuders.rag import ingest

    model = "baai/bge-m3"
    fake = SimpleNamespace(embeddings=SimpleNamespace(embed_documents=lambda texts: [[0.1]] * len(texts)))
    connection = MagicMock()
    connection.__enter__.return_value = connection
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = [("base-uuid",), ("prefix-uuid",)]
    monkeypatch.setenv("PG_DSN", "postgresql://offline/test")
    monkeypatch.setattr(ingest.psycopg, "connect", lambda _: connection)
    monkeypatch.setattr(ingest, "get_vectorstore", lambda *_, **kw: fake)

    # Her iki varyant aynı sayfadan başlar ve ayrı collection kimliğiyle yazılır.
    text = "# Guide\n\nUse a model."
    for variant in ("base", "prefix"):
        assert ingest.ingest_markdown(text, "page", "dbt", model=model, collection=f"eval__{variant}__{model}",
                                      heading_prefix=variant == "prefix") == 1
    base, prefix = [call.args[1][0] for call in cursor.executemany.call_args_list]
    assert base[0] == "base-uuid" and prefix[0] == "prefix-uuid"
    assert base[1] != prefix[1]
    assert prefix[3] == "Guide\n\n" + base[3]
    assert prefix[4].obj["embedding_model"] == model
