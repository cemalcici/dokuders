"""Öğrenci profili işlemlerini bellek içi LangGraph Store ile sınar."""

import pytest
from langgraph.store.memory import InMemoryStore

from dokuders.memory import StudentProfile, append_to_profile, get_profile, put_profile


def test_put_get_and_append():
    """Profilin kursa göre saklandığını ve liste eklerinin kalıcı olduğunu doğrular.

    Bellek içi Store, PostgreSQL olmadan ajanların kullanacağı Store sözleşmesini
    sınamaya izin verir.
    """
    # İlk profili sözlü sınavdaki bir soru ve cevapla kaydet.
    store = InMemoryStore()
    profile = StudentProfile(
        goal="Birim testlerini öğrenmek", level=None,
        grilling_answers=[{"question": "Amacın ne?", "answer": "Birim testleri"}],
        weak_topics=[], asked_questions=[], notes=[],
    )
    put_profile(store, 1, profile)
    assert get_profile(store, 1) == profile
    assert get_profile(store, 2) is None

    # Yeni notun yazıldığını ve ilk profil nesnesinin değişmediğini doğrula.
    updated = append_to_profile(store, 1, "weak_topics", "Test verisi")
    assert updated.weak_topics == ["Test verisi"]
    assert get_profile(store, 1) == updated
    assert profile.weak_topics == []

    # Bir liste dışı alan ekleme ile değiştirilemez.
    with pytest.raises(ValueError):
        append_to_profile(store, 1, "goal", "Yeni hedef")
    assert get_profile(store, 1) == updated


def test_missing_profile():
    """Eksik profile ekleme yapılamadığını ve yeni profil oluşmadığını doğrular."""
    store = InMemoryStore()
    assert get_profile(store, 1) is None
    with pytest.raises(ValueError):
        append_to_profile(store, 1, "notes", "Bir not")
    assert get_profile(store, 1) is None
