"""Kurslara ait öğrenci profillerini LangGraph Store'da saklar."""

from functools import lru_cache

from langgraph.store.base import BaseStore
from langgraph.store.postgres import PostgresStore
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel

from dokuders.config import get_pg_dsn


class StudentProfile(BaseModel):
    """Öğrencinin niyetini, ilk görüşmesini ve öğrenme sinyallerini taşır."""

    goal: str
    level: str | None
    grilling_answers: list[dict]
    weak_topics: list[str]
    asked_questions: list[str]
    notes: list[str]


@lru_cache
def get_store() -> PostgresStore:
    """Profil işlemleri için süreç boyunca paylaşılan PostgreSQL Store'u açar.

    Havuz, bozulan bağlantıların yerine yenilerini açar ve PostgresStore'un
    birden çok thread'den erişim için kabul ettiği bağlantı biçimidir.
    PostgresStore işlemleri kendi kilidiyle sıraya alır.

    Returns:
        Bağlantı havuzunu kullanan LangGraph Store.

    Raises:
        KeyError: PG_DSN tanımsız veya boşsa.
    """
    # Store migration'ları için autocommit, okumalar için dict_row kullan.
    pool = ConnectionPool(
        get_pg_dsn(),
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
        open=True,
    )
    return PostgresStore(conn=pool)


def setup_store() -> None:
    """LangGraph Store tablolarını ve migration'larını tekrar çalıştırılabilir biçimde kurar."""
    get_store().setup()


def get_profile(store: BaseStore, course_id: int) -> StudentProfile | None:
    """Kursun profilini Store'dan okur ve doğrulanmış model olarak döndürür.

    Doğrulama, Store'da saklanmış değerlerin profil sözleşmesine uymasını sağlar.

    Args:
        store: Profilin saklandığı LangGraph Store.
        course_id: Profilin ait olduğu kursun kimliği.

    Returns:
        Doğrulanmış profil veya kayıt yoksa None.

    Raises:
        ValidationError: Store'daki değer profil şemasına uymuyorsa.
    """
    # Kursun profil kaydını okuduktan sonra varsa modele dönüştür.
    item = store.get(("courses", str(course_id)), "profile")
    return None if item is None else StudentProfile.model_validate(item.value)


def put_profile(store: BaseStore, course_id: int, profile: StudentProfile) -> None:
    """Öğrenci profilini kursun namespace'i altında kaydeder."""
    store.put(("courses", str(course_id)), "profile", profile.model_dump(mode="json"))


def append_to_profile(store: BaseStore, course_id: int, field: str, item: str | dict) -> StudentProfile:
    """Var olan profilin bir liste alanına öğe ekler ve yeni profili döndürür.

    Öğrenme sinyalleri birikimli tutulur. Güncelleme öncesi doğrulama
    yanlış bir alanın veya öğe türünün profili bozmasını önler.

    Args:
        store: Profilin saklandığı LangGraph Store.
        course_id: Profilin ait olduğu kursun kimliği.
        field: Profilde güncellenecek liste alanının adı.
        item: Listeye eklenecek metin veya soru cevap sözlüğü.

    Returns:
        Store'a yazılmış güncel profil.

    Raises:
        ValueError: Profil yoksa, alan liste değilse veya öğe türü geçersizse.
    """
    # shortcut: Ekleme atomik değildir, aynı profile eşzamanlı yazılar başlayınca güncellemeleri sırala.
    profile = get_profile(store, course_id)
    if profile is None:
        raise ValueError("Öğrenci profili bulunamadı.")

    # Liste dışındaki alanları koru ve yazmadan önce yeni değeri doğrula.
    data = profile.model_dump()
    if not isinstance(data.get(field), list):
        raise ValueError(f"Profil alanı bir liste değil: {field}")
    data[field].append(item)
    updated = StudentProfile.model_validate(data)

    # Doğrulanmış profili aynı kurs anahtarına kaydet.
    put_profile(store, course_id, updated)
    return updated
