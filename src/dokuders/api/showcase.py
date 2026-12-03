"""Yayındaki sahip kurslarını kimlik almadan HTTP ve Reflex'e sunar."""

from collections.abc import Callable
from copy import deepcopy
from threading import Lock
from time import monotonic
from typing import Annotated, cast

import psycopg
from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel, Field

from dokuders.api.learner import LearnerContext, _take_budget
from dokuders.config import get_pg_dsn
from dokuders.db import repo

router = APIRouter(prefix="/showcase")
PublicId = Annotated[int, Path(gt=0, le=2**63 - 1)]
_PUBLIC_TTL = 60
_PUBLIC_MISS_TTL = 30
_PUBLIC_CACHE_LIMIT = 256
_public_cache: dict[tuple[int, ...], tuple[float, list | dict | None]] = {}
_public_cache_lock = Lock()
_public_cache_generation = 0


def _public_snapshot[T: (list, dict)](
    key: tuple[int, ...], load: Callable[[psycopg.Connection], T | None],
) -> T | None:
    """Yalnız vitrin sorgusunun açık sonucunu kısa süre süreç belleğinde tutar.

    Üç okuma türü, önbellek isabetleri dahil ortak bir dakikalık bütçe kullanır.
    Ders anahtarı kurs kimliğini de içerir. Bulunamayan kayıtlar daha kısa
    süre saklanır. Sorgu hataları saklanmaz. Sonuç kopyalanarak döndürülür.

    Veritabanı okuması kilit dışında yürür. Okuma sırasında herhangi bir
    yayın değişmişse sorgu sonucu önbelleği yeniden dolduramaz.
    """
    _take_budget("showcase_get", 600)
    with _public_cache_lock:
        now = monotonic()
        cached = _public_cache.get(key)
        generation = _public_cache_generation
    if cached is not None and now < cached[0]:
        return deepcopy(cast(T | None, cached[1]))

    with psycopg.connect(get_pg_dsn()) as conn:
        snapshot = load(conn)
    ttl = _PUBLIC_MISS_TTL if snapshot is None else _PUBLIC_TTL
    with _public_cache_lock:
        if generation == _public_cache_generation:
            _public_cache.pop(key, None)
            _public_cache[key] = (now + ttl, snapshot)
            if len(_public_cache) > _PUBLIC_CACHE_LIMIT:
                del _public_cache[next(iter(_public_cache))]
    return deepcopy(snapshot)


@router.get("")
def list_showcase_courses() -> list[dict]:
    """Yayımlanan sahip kurslarının hedefini ve başlık ağacını listeler."""
    return _public_snapshot((), repo.list_showcase_courses) or []


@router.get("/{course_id}")
def get_showcase_curriculum(course_id: PublicId) -> dict:
    """Yayındaki kursun hedefini, başlık ağacını, sözlüğünü ve ertelemelerini döndürür.

    Gerekçeli ertelemeler, sahibin yayımladığı müfredatın parçasıdır.
    Modül özetleri, sürüm geçmişi ve öğrenciye özgü alanlar sorgunun dışında kalır.
    """
    def load(conn):
        """Yayındaki tek kursu sözlüğüyle okur ve kayıt yoksa None döndürür."""
        courses = repo.list_showcase_courses(conn, course_id=course_id)
        return courses[0] if courses else None

    snapshot = _public_snapshot((course_id,), load)
    if snapshot is None:
        raise HTTPException(404, "Vitrin kursu bulunamadı.")
    return snapshot


@router.get("/{course_id}/lessons/{lesson_id}")
def get_showcase_lesson(course_id: PublicId, lesson_id: PublicId) -> dict:
    """Belirtilen vitrin kursundaki hazır dersin `public_view` sonucunu döndürür."""
    def load(conn):
        """Hazır ve yayındaki dersi okur ve kayıt yoksa None döndürür."""
        try:
            return repo.get_showcase_lesson(conn, lesson_id, course_id=course_id)
        except LookupError:
            return None

    snapshot = _public_snapshot((course_id, lesson_id), load)
    if snapshot is None:
        raise HTTPException(404, "Vitrin dersi bulunamadı.")
    return snapshot


class ShowcaseQuizRequest(BaseModel):
    """Ders bloğunu ve seçilen şıkkı sıfırdan başlayan indekslerle taşır."""

    block_index: int = Field(ge=0, strict=True)
    option: int = Field(ge=0, strict=True)


def set_course_showcase(ctx: LearnerContext, course_id: int, flag: bool) -> dict:
    """Sahip kursunun yayınını değiştirir ve ilgili açık görünümleri bırakır.

    Commit tamamlanınca ilgili kurs, ders ve liste kayıtlarını atar.
    Önbellek sürümünü ilerleterek sürmekte olan okumaların eski yayın
    durumunu tekrar önbelleğe koymasını engeller.
    """
    global _public_cache_generation
    try:
        with psycopg.connect(get_pg_dsn()) as conn:
            repo.set_showcase(conn, ctx.learner_id, course_id, flag)
    except LookupError:
        raise HTTPException(404, "Kurs bulunamadı.") from None
    with _public_cache_lock:
        _public_cache_generation += 1
        for key in tuple(_public_cache):
            if not key or key[0] == course_id:
                del _public_cache[key]
    return {"is_showcase": flag}


def check_showcase_quiz(course_id: int, lesson_id: int, block_index: int, option: int) -> dict:
    """Açık quiz yanıtını güncel yayın durumuyla, kimlik ve kayıt olmadan denetler.

    Dakikalık bütçe HTTP ve Reflex arasında paylaşılır. Sorgu cevap
    anahtarını açık ders önbelleğine koymadan yalnız seçimi değerlendirir.
    """
    _take_budget("showcase_quiz", 120)
    if not (0 < course_id <= 2**63 - 1 and 0 < lesson_id <= 2**63 - 1):
        raise HTTPException(404, "Vitrin dersi bulunamadı.")
    try:
        with psycopg.connect(get_pg_dsn()) as conn:
            return repo.check_showcase_quiz(conn, course_id, lesson_id, block_index, option)
    except LookupError:
        raise HTTPException(404, "Vitrin dersi bulunamadı.") from None
    except ValueError:
        raise HTTPException(422, "Quiz bloğu veya seçenek geçersiz.") from None


@router.post("/{course_id}/lessons/{lesson_id}/quiz")
def post_showcase_quiz(course_id: PublicId, lesson_id: PublicId, request: ShowcaseQuizRequest) -> dict:
    """Kimliksiz HTTP seçimini arayüzle ortak quiz servisine iletir."""
    return check_showcase_quiz(course_id, lesson_id, request.block_index, request.option)
