"""Yayındaki sahip kurslarını kimlik almadan HTTP ve Reflex'e sunar."""

from collections.abc import Callable
from copy import deepcopy
from threading import Lock
from time import monotonic
from typing import Annotated, cast

import psycopg
from fastapi import APIRouter, HTTPException, Path

from dokuders.config import get_pg_dsn
from dokuders.db import repo

router = APIRouter(prefix="/showcase")
PublicId = Annotated[int, Path(gt=0, le=2**63 - 1)]
_PUBLIC_TTL = 60
_PUBLIC_CACHE_LIMIT = 256
_public_cache: dict[tuple[int, ...], tuple[float, list | dict]] = {}
_public_cache_lock = Lock()


def _public_snapshot[T: (list, dict)](key: tuple[int, ...], load: Callable[[psycopg.Connection], T]) -> T:
    """Yalnız vitrin sorgusunun açık sonucunu kısa süre süreç belleğinde tutar.

    Liste, kurs ve ders farklı anahtarlar kullanır. Ders anahtarı kurs
    kimliğini de içerir. Başarısız okumalar saklanmaz. HTTP ve Reflex'e
    kopya verilir, böylece bir çağıran sonraki isteğin sonucunu değiştiremez.
    """
    now = monotonic()
    with _public_cache_lock:
        cached = _public_cache.get(key)
    if cached is not None and now < cached[0]:
        return deepcopy(cast(T, cached[1]))
    with psycopg.connect(get_pg_dsn()) as conn:
        snapshot = load(conn)
    with _public_cache_lock:
        _public_cache.pop(key, None)
        _public_cache[key] = (now + _PUBLIC_TTL, snapshot)
        if len(_public_cache) > _PUBLIC_CACHE_LIMIT:
            del _public_cache[next(iter(_public_cache))]
    return deepcopy(snapshot)


@router.get("")
def list_showcase_courses() -> list[dict]:
    """Yayımlanan sahip kurslarının hedefini ve başlık ağacını listeler."""
    return _public_snapshot((), repo.list_showcase_courses)


@router.get("/{course_id}")
def get_showcase_curriculum(course_id: PublicId) -> dict:
    """Yayındaki kursun hedefini, başlık ağacını, sözlüğünü ve ertelemelerini döndürür.

    Gerekçeli ertelemeler, sahibin yayımladığı müfredatın parçasıdır.
    Modül özetleri, sürüm geçmişi ve öğrenciye özgü alanlar sorgunun dışında kalır.
    """
    def load(conn):
        """Yayındaki tek kursu sözlüğüyle okur, yoksa HTTP 404 verir."""
        courses = repo.list_showcase_courses(conn, course_id=course_id)
        if not courses:
            raise HTTPException(404, "Vitrin kursu bulunamadı.")
        return courses[0]

    return _public_snapshot((course_id,), load)


@router.get("/{course_id}/lessons/{lesson_id}")
def get_showcase_lesson(course_id: PublicId, lesson_id: PublicId) -> dict:
    """Belirtilen vitrin kursundaki hazır dersin `public_view` sonucunu döndürür."""
    try:
        return _public_snapshot(
            (course_id, lesson_id), lambda conn: repo.get_showcase_lesson(conn, lesson_id, course_id=course_id),
        )
    except LookupError:
        raise HTTPException(404, "Vitrin dersi bulunamadı.") from None
