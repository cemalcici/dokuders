"""Kurs ekranının geçici ilerleme satırlarını süreç belleğinde tutar."""

from collections import deque
from datetime import UTC, datetime
from threading import Lock


class ProgressBoard:
    """Kurs bazında son elli genel ilerleme olayını ve çalışma durumunu taşır."""

    def __init__(self):
        """Birden çok arka plan işinin güvenle kullanabileceği boş pano kurar."""
        # Ziyaretçi gizliliği ve geçici arayüz durumu nedeniyle bu pano DB'ye yazılmaz.
        # shortcut: Compose tek API süreci kullanır. Çoklu worker gerekirse iş sahipliğini DB'de tut.
        self._lock = Lock()
        self._courses = {}

    def set_status(self, course_id: int, status: str, *, reset: bool = False) -> None:
        """Durumu değiştirir ve yeniden başlatmada eski ilerlemeyi bırakır."""
        with self._lock:
            previous = self._courses.pop(course_id, None)
            entries = previous[1] if previous and not reset else deque(maxlen=50)
            self._courses[course_id] = (status, entries)
            # Ekranı kapanmış kursların geçici satırları bellekte süresiz birikmesin.
            if len(self._courses) > 256:
                for identifier, (phase, _) in self._courses.items():
                    if identifier != course_id and phase not in {"designing", "ingesting", "generating"}:
                        del self._courses[identifier]
                        break

    def add(self, course_id: int, stage: str, text: str) -> None:
        """Yalnız araçların genel doküman ve sayılardan ürettiği satırı ekler."""
        with self._lock:
            if course_id in self._courses:
                self._courses[course_id][1].append({
                    "stage": stage, "text": text, "at": datetime.now(UTC).isoformat(),
                })

    def snapshot(self, course_id: int) -> tuple[str | None, list[dict]]:
        """Son durumu ve değiştirilemeyen bir ilerleme kopyasını döndürür."""
        with self._lock:
            status, entries = self._courses.get(course_id, (None, ()))
            return status, [entry.copy() for entry in entries]

    def discard(self, course_id: int) -> None:
        """Silinmiş kursun geçici ilerleme kaydını bırakır."""
        with self._lock:
            self._courses.pop(course_id, None)
