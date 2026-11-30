"""RAG yanıtının arama sonuçlarına ve kaynak atıflarına bağlı kaldığını sınar."""

from types import SimpleNamespace

from langchain_core.documents import Document
from langchain_core.messages import AIMessage

from dokuders.rag import answer


def test_answer_skips_llm_without_hits(monkeypatch):
    """Arama boşsa LLM çağrılmadan kaynak içermeyen hazır yanıtın döndüğünü doğrular.

    F03'te hiçbir dayanak bulunmadığında model çağrısı yapılmamalıdır.

    Args:
        monkeypatch: Vektör aramasını ve model kurulumunu yerel karşılıklarla değiştirir.
    """
    def unexpected_model(*args, **kwargs):
        """Model kurulursa testi durdurur, çünkü boş arama LLM çağrısı gerektirmez."""
        raise AssertionError("Chat model called without retrieval hits")

    # Boş aramayı ve model kurulumuna yanlışlıkla girilmesini ağsız olarak denetle.
    store = SimpleNamespace(similarity_search_with_score=lambda question, k: [])
    monkeypatch.setattr(answer, "get_vectorstore", lambda: store)
    monkeypatch.setattr(answer, "init_chat_model", unexpected_model)

    result = answer.answer("dbt'de unit test ne zaman çalışır?")

    assert result["answer"] == "Bu soru yüklenen dokümanlarda yok."
    assert result["sources"] == []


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
        (Document(page_content="Run unit tests before materializing models.",
                  metadata={"heading": "Unit tests", "url": url}), 0.1),
        (Document(page_content="Data tests run on built models.",
                  metadata={"heading": "Data tests", "url": other_url}), 0.2),
    ]
    captured = []

    def search(query, k):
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

    monkeypatch.setattr(answer, "get_vectorstore", lambda: SimpleNamespace(similarity_search_with_score=search))
    monkeypatch.setattr(answer, "init_chat_model", lambda *args, **kwargs: SimpleNamespace(invoke=invoke))

    result = answer.answer(question, k=2)

    # Aynı kaynak numarasını kullanıcı çıktısında ve modele giden bağlamda denetle.
    assert result["answer"] == "Model materialize edilmeden önce. [1]"
    assert result["sources"] == [
        {"n": 1, "url": url, "heading": "Unit tests", "distance": 0.1},
        {"n": 2, "url": other_url, "heading": "Data tests", "distance": 0.2},
    ]
    assert f"[1] Unit tests ({url})" in captured[1][1]
    assert question in captured[1][1]
