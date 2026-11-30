"""RAG yanıtının arama sonuçlarına ve kaynak atıflarına bağlı kaldığını sınar."""

from types import SimpleNamespace

import pytest
from langchain_core.documents import Document
from langchain_core.messages import AIMessage

from dokuders.rag import answer, search


@pytest.mark.parametrize("distance", [None, 0.31])
def test_answer_skips_llm_when_gated(monkeypatch, distance):
    """Sonuç yoksa veya en yakın sonuç eşik dışındaysa LLM çağrısını atlar."""
    def unexpected_model(*args, **kwargs):
        """Yetersiz dayanakla model kurulursa testi durdurur."""
        pytest.fail("Yetersiz dayanakla LLM kuruldu.")

    doc = Document(id="unit-tests", page_content="Run unit tests.",
                   metadata={"url": "page", "heading": "Unit tests", "chunk_index": 0})
    hits = [] if distance is None else [(doc, distance)]
    store = SimpleNamespace(similarity_search_with_score=lambda question, k: hits)
    monkeypatch.setattr(search, "get_vectorstore", lambda *_: store)
    monkeypatch.setattr(answer, "DISTANCE_THRESHOLD", 0.30)
    monkeypatch.setattr(answer, "init_chat_model", unexpected_model)

    result = answer.answer("dbt'de unit test ne zaman çalışır?")

    assert result["answer"] == "Bu soru yüklenen dokümanlarda yok."
    assert result["sources"] == ([] if distance is None else [
        {"n": 1, "url": "page", "heading": "Unit tests", "distance": 0.31},
    ])
    assert result["gated"] is True


def test_answer_includes_numbered_sources_in_prompt_and_response(monkeypatch):
    """Prompt'un ve API yanıtının numaralı kaynaklar içerdiğini doğrular.

    F03'te bir atıf numarasının anlamlı olması için modelin gördüğü sıra ile
    kullanıcının gördüğü kaynak listesinin sırası aynı kalmalıdır.

    Args:
        monkeypatch: Vektör aramasını ve LLM yanıtını ağsız karşılıklarla değiştirir.
    """
    question = "dbt'de unit test ne zaman çalışır?"
    url = "https://docs.getdbt.com/docs/build/unit-tests.md"
    other_url = "https://docs.getdbt.com/docs/build/data-tests.md"
    # İki farklı belge, sıralama veya numaralandırma kaymasını görünür kılar.
    hits = [
        (Document(id="unit-tests", page_content="Run unit tests before materializing models.",
                  metadata={"heading": "Unit tests", "url": url, "chunk_index": 0}), 0.1),
        (Document(id="data-tests", page_content="Data tests run on built models.",
                  metadata={"heading": "Data tests", "url": other_url, "chunk_index": 0}), 0.35),
    ]
    captured = []

    def search_store(query, k):
        """Soru ve chunk sınırının aramaya iletildiğini doğrulayıp hazır sonuçları verir.

        Args:
            query: Arama katmanına iletilen soru.
            k: Aramadan istenen chunk sayısı.

        Returns:
            Kontrollü sırada iki doküman ve cosine distance çifti.

        Raises:
            AssertionError: Soru veya istenen chunk sayısı değişmişse.
        """
        assert (query, k) == (question, 2)
        return hits

    def invoke(messages):
        """Model çağrısının mesajlarını sonraki kontroller için kaydeder.

        Args:
            messages: Yanıt üreticisinin LLM'e gönderdiği mesajlar.

        Returns:
            İlk kaynağa atıf yapan sabit LLM yanıtı.
        """
        captured.extend(messages)
        return AIMessage(content="Model materialize edilmeden önce. [1]")

    store = SimpleNamespace(similarity_search_with_score=search_store)
    monkeypatch.setattr(search, "get_vectorstore", lambda *_: store)
    monkeypatch.setattr(answer, "DISTANCE_THRESHOLD", 0.30)
    monkeypatch.setattr(answer, "init_chat_model", lambda *args, **kwargs: SimpleNamespace(invoke=invoke))

    result = answer.answer(question, k=2)

    # Aynı kaynak numarasını kullanıcı çıktısında ve modele giden bağlamda denetle.
    assert result["answer"] == "Model materialize edilmeden önce. [1]"
    assert result["sources"] == [
        {"n": 1, "url": url, "heading": "Unit tests", "distance": 0.1},
        {"n": 2, "url": other_url, "heading": "Data tests", "distance": 0.35},
    ]
    assert f"[1] Unit tests ({url})" in captured[1][1]
    assert question in captured[1][1]
    assert result["gated"] is False
