"""Kurs ve olay verisini öğrenciye göre sınırlar.

Public site için erişim denetimi sınırı bu repository'dir. Özel işlemler
çağıranın learner_id değerini kullanır. Vitrin sorguları yalnız yayınlanan
sahip kurslarının açık alanlarını döndürür.

Ziyaretçi kayıtlarında kimlikler (oturum özeti dahil), pozisyonlar, modül,
ders ve sözlük satırı sayıları, durumlar, alıştırma verdict değeri, quiz
tamsayıları ve doğruluğu, olay türü ve zaman damgaları görünür. Belge kaynağını
gösteren source_id, llm_model, embedding_model, thread_id, modül başına
URL sayısı, alanların NULL olup olmadığı ve şifreli içeriğin 64 baytlık
uzunluk kovası da görünür.
Sahibin kendi verisi ve vitrin açık kalır.
"""

import logging
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from typing import Literal

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from dokuders.config import VISITOR_TTL_DAYS
from dokuders.crypto import LearnerCipher, derive_keys, require_cipher
from dokuders.learners import BackgroundSummary
from dokuders.lessons.schemas import Block, CourseBrief, Curriculum, ExerciseBlock, LearningPath, LessonContent, QuizBlock, ScopeReport, public_view


logger = logging.getLogger(__name__)
_EVENT_KINDS = frozenset({
    "course_requested", "grilling_answer", "quiz_attempt", "exercise_feedback",
    "chat_question", "lesson_completed", "learner_correction", "background_imported", "curriculum_decision", "code_prediction",
})
_SECRET_KEY = re.compile(r"api[_-]?key|token|secret|passw|authorization|bearer|openrouter[_-]?key|credential", re.IGNORECASE)
_SECRET_VALUE = re.compile(r"sk-or-[A-Za-z0-9_-]{10,}|sk-[A-Za-z0-9_-]{20,}|Bearer\s+\S{10,}")
# Bu sabit olay kimliklerinin farklı transaction'larda ters sırayla commit edilmesini önler.
_EVENT_WRITE_LOCK = 0x444F4B01
_LESSON_GENERATION_LOCK = 0x444F4B09


@contextmanager
def _event_transaction(conn: Connection, learner_id: int, cipher: LearnerCipher | None) -> Iterator[None]:
    """Olay yazısını sıralar, ilişkili değişikliklerin birlikte kalmasını sağlar.

    Önce global olay kilidini, sonra öğrenci ve kurs satırı kilitlerini al.
    Olay kimliklerinin commit sırası watermark'ın olay atlamasını önler.
    Öğrenci satırını önce korumak, cascade silmeyle ters sırada beklemeyi önler.
    Çağıran bu işleve kurs veya ders satırı kilidiyle girmemeli.

    Normal bağlantıda ilk sorgu çağıranın transaction'ını açar. Savepoint
    bir hata halinde bu işlemi geri alır, dış transaction çağıranda kalır.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Olayı kaydedilecek öğrencinin kimliği.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Yields:
        Yazı kilidi alınmış transaction kapsamı.

    Raises:
        LookupError: Öğrenci bulunamazsa.
        ValueError: Şifreleyici öğrenciye uygun değilse.
    """
    # Normal bağlantıda transaction'ı çağırana bırak, autocommit'te kendimiz aç.
    if not conn.autocommit:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_EVENT_WRITE_LOCK,))
    with conn.transaction():
        if conn.autocommit:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_EVENT_WRITE_LOCK,))
        # Olay yazılırken öğrenci silinemez, son görülme zamanı güncellenebilir.
        kind = get_learner_kind(conn, learner_id, key_share=True)
        require_cipher(kind, learner_id, cipher, writing=True)
        yield


def get_owner_id(conn: Connection) -> int:
    """Şemada oluşturulan sahip öğrencinin kimliğini döndürür."""
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute("SELECT id FROM learners WHERE kind = 'owner'").fetchone()
    if row is None:
        raise LookupError("Sahip öğrenci bulunamadı.")
    return row["id"]


def get_learner_kind(conn: Connection, learner_id: int, *, key_share: bool = False) -> str:
    """Öğrencinin türünü veritabanından okur, istenirse satırı silmeye karşı kilitler.

    Raises:
        LookupError: Öğrenci bulunamazsa.
    """
    query = "SELECT kind FROM learners WHERE id = %s"
    if key_share:
        query += " FOR KEY SHARE"
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(query, (learner_id,)).fetchone()
    if row is None:
        raise LookupError("Öğrenci bulunamadı.")
    return row["kind"]


def get_or_create_visitor(
    conn: Connection, session_token: str, *, before_create: Callable[[], None] | None = None,
) -> int:
    """Oturumun ziyaretçisini açar veya son görülme zamanını yeniler.

    Aynı oturumun eşzamanlı ilk istekleri bir ekleme hakkı ayırabilir,
    fakat tekil özet kısıtı aynı öğrenci kimliğini almalarını sağlar.
    F14, sunucunun secrets ile ürettiği 256 bitlik anahtarı çereze koyar.
    Anahtarı her zaman sunucu seçer. Biçim denetimi yanlışlıkla zayıf
    anahtar kullanımını önler, rastgeleliği secrets sağlar.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        session_token: Tarayıcı için üretilmiş rastgele oturum anahtarı.
        before_create: Yalnız mevcut kayıt bulunamazsa çalıştırılan hız sınırı denetimi.

    Returns:
        Ziyaretçinin öğrenci kimliği.

    Raises:
        ValueError: Oturum anahtarının biçimi geçersizse.
        LookupError: Oturum özeti bir ziyaretçi satırına bağlı değilse.
    """
    # Saklamadan önce anahtarı doğrula ve yalnız SHA-256 özetini gönder.
    session_hash, _ = derive_keys(session_token)
    # Çakışmada aynı satırı kullan ve etkinlik zamanını yenile.
    with conn.cursor(row_factory=dict_row) as cursor:
        if before_create is not None:
            row = cursor.execute(
                """UPDATE learners SET last_seen_at = clock_timestamp()
                   WHERE session_hash = %s AND kind = 'visitor' RETURNING id""",
                (session_hash,),
            ).fetchone()
            if row is not None:
                return row["id"]
            before_create()
        row = cursor.execute(
            """
            INSERT INTO learners (kind, session_hash) VALUES ('visitor', %s)
            ON CONFLICT (session_hash) DO UPDATE SET last_seen_at = clock_timestamp()
            WHERE learners.kind = 'visitor'
            RETURNING id
            """,
            (session_hash,),
        ).fetchone()
    if row is None:
        raise LookupError("Ziyaretçi bulunamadı.")
    return row["id"]


def touch_learner(conn: Connection, learner_id: int) -> None:
    """Öğrencinin son görülme zamanını günceller."""
    result = conn.execute("UPDATE learners SET last_seen_at = clock_timestamp() WHERE id = %s", (learner_id,))
    if result.rowcount == 0:
        raise LookupError("Öğrenci bulunamadı.")


def _sanitize_event_payload(payload: object) -> object:
    """İç içe anahtarları denetler ve metinlerdeki gizli değerleri kopyada gizler."""
    if isinstance(payload, dict):
        for key in payload:
            if isinstance(key, str) and _SECRET_KEY.search(key):
                raise ValueError("Olay içeriğinde gizli bilgi anahtarı olamaz.")
        return {key: _sanitize_event_payload(value) for key, value in payload.items()}
    if isinstance(payload, (list, tuple)):
        return [_sanitize_event_payload(value) for value in payload]
    if isinstance(payload, str):
        sanitized, count = _SECRET_VALUE.subn("[gizlendi]", payload)
        if count:
            logger.warning("Öğrenme olayı metninde gizli değer maskelendi.")
        return sanitized
    return payload


def log_event(
    conn: Connection, learner_id: int, kind: str, payload: dict | None, *,
    course_id: int | None = None, lesson_id: int | None = None, cipher: LearnerCipher | None = None,
) -> int:
    """Öğrenme günlüğüne değiştirilemez bir olay ekler.

    Olay yazan her işlev global olay kilidini satır kilitlerinden önce alır.
    Çağıranlar kurs veya ders satırı kilidi tutarken olay yazan işlevleri
    çağırmamalı. Olaylar kimlik sırasıyla commit edilmeli, yoksa watermark
    bir olayı atlayabilir.

    İç içe nesnelerde de gizli bilgi kalıbını içeren alan adları reddedilir.
    Bu denetim `max_tokens` gibi alanları da kapsar. Metinlerdeki gizli değerler
    `[gizlendi]` ile değiştirilir ve olayın geri kalanı saklanır.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Olayın ait olduğu öğrencinin kimliği.
        kind: Olayın türü.
        payload: Olayın JSON olarak saklanan içeriği.
        course_id: Varsa olayın ait olduğu kursun kimliği.
        lesson_id: Varsa olayın ait olduğu dersin kimliği.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Returns:
        Eklenen olayın kimliği.

    Raises:
        ValueError: Olay türü, gizli bilgi alanı, ders-kurs ilişkisi veya
            öğrenciye verilen şifreleyici geçersizse.
        LookupError: Öğrenci yoksa ya da referans verilen kurs veya ders ona ait değilse.
    """
    # Veritabanına gitmeden önce bilinmeyen türe açık bir hata ver.
    if not isinstance(kind, str) or kind not in _EVENT_KINDS:
        raise ValueError("Bilinmeyen öğrenme olayı.")
    sanitized_payload = _sanitize_event_payload(payload)

    # Kilidi ve yazıyı autocommit bağlantıda da aynı transaction'da tut.
    with _event_transaction(conn, learner_id, cipher), conn.cursor(row_factory=dict_row) as cursor:
        # Dersin kursu zaten doğrulanmışsa aynı satırı tekrar sorgulama.
        lesson_course_id = None
        if lesson_id is not None:
            lesson_course_id = _owned_lesson(conn, learner_id, lesson_id, lock=True)["course_id"]
        if course_id is not None:
            if lesson_course_id is None:
                _owned_course(conn, learner_id, course_id, lock=True)
            elif course_id != lesson_course_id:
                raise ValueError("Ders belirtilen kursa ait değil.")
        # Gizli değer denetimi açık yükte tamamlandıktan sonra şifrele.
        stored_payload = cipher.seal_json(sanitized_payload, "learning_events.payload") if cipher else sanitized_payload
        row = cursor.execute(
            """
            INSERT INTO learning_events (learner_id, kind, payload, course_id, lesson_id)
            VALUES (%s, %s, %s, %s, %s) RETURNING id
            """,
            (learner_id, kind, Jsonb(stored_payload), course_id, lesson_id),
        ).fetchone()
    return row["id"]


def events_since(
    conn: Connection, learner_id: int, after_id: int, limit: int = 500, *,
    through_id: int | None = None, cipher: LearnerCipher | None = None,
) -> list[dict]:
    """Verilen kimlikten sonraki olayları sırayla açar.

    Sol birleşim, henüz olayı olmayan bir ziyaretçinin de aynı sorguda
    şifreleyici denetiminden geçmesini sağlar.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Olayların ait olduğu öğrenci.
        after_id: Hariç tutulan son olay kimliği.
        limit: Bir çağrıda okunacak en fazla olay sayısı.
        through_id: Yansıtma için son işlenmiş olay. Verilirse bu aralığın en yeni kayıtları seçilir.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Returns:
        Yükleri açılmış olaylar veya öğrenci ya da olay yoksa boş liste.

    Raises:
        ValueError: Şifreleyici öğrenciye uygun değilse.
        DecryptError: Ziyaretçi olayının yükü açılamazsa.
    """
    # Hakimiyet eski olayları sırayla işler. Yansıtıcı bütçesi son olaylara öncelik verir.
    order = "ASC" if through_id is None else "DESC"
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            f"""
            SELECT learners.kind AS learner_kind, events.*
            FROM learners LEFT JOIN LATERAL (
                SELECT * FROM learning_events
                WHERE learner_id = learners.id AND id > %s AND (%s::bigint IS NULL OR id <= %s)
                ORDER BY id {order} LIMIT %s
            ) AS events ON true
            WHERE learners.id = %s ORDER BY events.id
            """,
            (after_id, through_id, through_id, limit, learner_id),
        ).fetchall()

    if not rows:
        # Silinmiş öğrenci için boş listeyi koru, yanlış kimliğe bağlı anahtarı reddet.
        if cipher is not None and cipher.learner_id != learner_id:
            raise ValueError("Şifreleyici başka bir öğrenciye bağlı.")
        return []
    require_cipher(rows[0]["learner_kind"], learner_id, cipher, writing=False)

    # Yalnız gerçek olayları döndür ve ziyaretçi yükünü bellekte aç.
    events = []
    for row in rows:
        if row["id"] is not None:
            row.pop("learner_kind")
            if cipher:
                row["payload"] = cipher.open_json(row["payload"], "learning_events.payload")
            events.append(row)
    return events


def selected_learning_events(
    conn: Connection, learner_id: int, *, event_ids: list[int] | None = None,
    lesson_id: int | None = None, kind: str | None = None, cipher: LearnerCipher | None = None,
) -> list[dict]:
    """Seçili kanıt olaylarını yalnız sahibinin kapsamından okur ve açar.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Olayların ait olması gereken öğrenci.
        event_ids: Varsa doğrudan seçilecek kanıt kimlikleri.
        lesson_id: Varsa olayların bağlı olduğu ders.
        kind: Varsa seçilecek olay türü.
        cipher: Ziyaretçinin isteğe özel şifreleyicisi.

    Returns:
        Öğrenciye ait ve bütün filtreleri karşılayan, sırayla açılmış kayıtlar.

    Raises:
        LookupError: Öğrenci bulunamazsa.
        ValueError: Şifreleyici geçersizse veya seçim kapsamı belirtilmediyse.
    """
    # Bir çağıranın öğrenci günlüğünün tamamını yanlışlıkla açmasını önle.
    require_cipher(get_learner_kind(conn, learner_id), learner_id, cipher, writing=False)
    if event_ids is None and lesson_id is None:
        raise ValueError("Kanıt kimlikleri veya ders gerekli.")
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT id, kind, created_at, payload FROM learning_events
            WHERE learner_id = %s
              AND (%s::bigint[] IS NULL OR id = ANY(%s::bigint[]))
              AND (%s::int IS NULL OR lesson_id = %s)
              AND (%s::text IS NULL OR kind = %s)
            ORDER BY id
            """,
            (learner_id, event_ids, event_ids, lesson_id, lesson_id, kind, kind),
        ).fetchall()
    # Vitrin veya ortak sorgulara açılmış yükü taşımadan yalnız çağırana ver.
    if cipher:
        for row in rows:
            row["payload"] = cipher.open_json(row["payload"], "learning_events.payload")
    return rows


def record_background_import(
    conn: Connection, learner_id: int, summary: BackgroundSummary, *, cipher: LearnerCipher | None = None,
) -> int:
    """Ham özgeçmiş yerine yalnız yapılandırılmış öğrenci beyanını günlüğe ekler."""
    return log_event(conn, learner_id, "background_imported", summary.model_dump(mode="json"), cipher=cipher)


def _seal_text(value: str | None, cipher: LearnerCipher | None, location: str) -> str | None:
    """Ziyaretçi metnini şifreler ve SQL NULL değerini korur."""
    return cipher.seal_text(value, location) if cipher and value is not None else value


def _owned_course(conn: Connection, learner_id: int, course_id: int, *, lock: bool = False) -> dict:
    """Öğrencinin kursunu bulur ve yazı gerekiyorsa aynı sorguda kilitler.

    Sahipliği kilit sorgusunda denetlemek, doğrulanan satırı sonraki yazıya
    kadar korur ve başka öğrencinin kursuna kilit alınmasını önler.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Kursun ait olması gereken öğrencinin kimliği.
        course_id: Aranan kursun kimliği.
        lock: Yazı transaction'ı için kursu kilitle.

    Returns:
        Öğrenciye ait kurs satırı.

    Raises:
        LookupError: Kurs öğrenciye ait değilse veya bulunamazsa.
    """
    # Yazı için doğrulamayla aynı sorguda satırı kilitle.
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """
            SELECT courses.*, learners.kind AS learner_kind FROM courses
            JOIN learners ON learners.id = courses.learner_id
            WHERE courses.id = %s AND courses.learner_id = %s
            """ + (" FOR UPDATE OF courses" if lock else ""),
            (course_id, learner_id),
        ).fetchone()
    if row is None:
        raise LookupError(f"Kurs bulunamadı: {course_id}")
    return row


def _owned_lesson(conn: Connection, learner_id: int, lesson_id: int, *, lock: bool = False) -> dict:
    """Dersi kursun sahibiyle sınırlar ve yazı için kursu, ardından dersi kilitler.

    Mülkiyet denetimi ve satır kilitleri aynı sorguda alınır, böylece
    müfredat değişikliği doğrulanan dersle sonraki yazı arasına giremez.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Kursun ait olması gereken öğrencinin kimliği.
        lesson_id: Okunacak veya kilitlenecek dersin kimliği.
        lock: Yazı transaction'ı için satırları kilitle.

    Returns:
        Dersin içeriği ve bağlı kursun kimliği.

    Raises:
        LookupError: Ders öğrenciye ait değilse veya bulunamazsa.
    """
    # Kurs kilidi müfredat değişiklikleriyle aynı sırada alınır.
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """
            SELECT courses.id AS course_id, courses.path_id, lessons.content, lessons.status, learners.kind AS learner_kind
            FROM courses JOIN modules ON modules.course_id = courses.id
            JOIN lessons ON lessons.module_id = modules.id
            JOIN learners ON learners.id = courses.learner_id
            WHERE courses.learner_id = %s AND lessons.id = %s
            """ + (" FOR UPDATE OF courses, lessons" if lock else ""),
            (learner_id, lesson_id),
        ).fetchone()
    if row is None:
        raise LookupError(f"Ders bulunamadı: {lesson_id}")
    return row


def record_grilling_answer(
    conn: Connection, learner_id: int, course_id: int, question: str, answer: str, *,
    cipher: LearnerCipher | None = None, number: int | None = None, thread_id: str | None = None,
) -> int:
    """Grilling cevabını kaydeder ve numaralı bir sorunun yeniden gönderimini tanır.

    Cevap checkpoint ilerlemeden yazılır. Sağlayıcı çağrısı kesilirse aynı
    cevabın yinelenmesi öğrenci günlüğünde ikinci bir olay üretmemeli.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Kursun sahibi.
        course_id: Grilling kursunun kimliği.
        question: Gösterilen soru.
        answer: Öğrencinin cevabı.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.
        number: Yeniden gönderim için oturumdaki soru numarası.
        thread_id: Yeniden başlatılan görüşmelerde soru numarasının ait olduğu thread.

    Returns:
        Yeni veya önceden kaydedilmiş cevabın olay kimliği.

    Raises:
        ValueError: Başka bir cevap zaten kaydedilmişse veya şifreleyici uygun değilse.
        LookupError: Kurs veya öğrenci bulunamazsa.
    """
    payload = {"question": question, "answer": answer}
    if number is None:
        return log_event(conn, learner_id, "grilling_answer", payload, course_id=course_id, cipher=cipher)

    # Olay kilidi içinde aynı kursun cevaplarını denetle.
    payload["number"] = number
    if thread_id is not None:
        payload["thread_id"] = thread_id
    with _event_transaction(conn, learner_id, cipher):
        course = _owned_course(conn, learner_id, course_id, lock=True)
        if thread_id is not None and (course["thread_id"] != thread_id or course["brief"] is not None):
            raise ValueError("Kurs görüşmesi değişti.")
        rows = grilling_answers(conn, learner_id, course_id, thread_id, cipher=cipher)
        sanitized = _sanitize_event_payload(payload)
        for row in rows:
            stored = row["payload"]
            if stored.get("number") == number:
                if stored != sanitized:
                    raise ValueError("Bu soru için bir cevap zaten kaydedildi.")
                return row["id"]

        # İlk cevap normal olay yolundan geçerek şifrelenir.
        return log_event(conn, learner_id, "grilling_answer", payload, course_id=course_id, cipher=cipher)


def grilling_answers(
    conn: Connection, learner_id: int, course_id: int, thread_id: str | None, *,
    cipher: LearnerCipher | None = None,
) -> list[dict]:
    """Yalnız istenen görüşme thread'ine ait soru olaylarını açar."""
    course = _owned_course(conn, learner_id, course_id)
    require_cipher(course["learner_kind"], learner_id, cipher, writing=False)
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT id, payload FROM learning_events
            WHERE learner_id = %s AND course_id = %s AND kind = 'grilling_answer'
            """,
            (learner_id, course_id),
        ).fetchall()
    matches = []
    for row in rows:
        payload = cipher.open_json(row["payload"], "learning_events.payload") if cipher else row["payload"]
        if isinstance(payload, dict) and payload.get("thread_id") == thread_id:
            matches.append({"id": row["id"], "payload": payload})
    return matches


def record_chat_question(conn: Connection, learner_id: int, lesson_id: int, question: str, *, cipher: LearnerCipher | None = None) -> int:
    """Öğrencinin sohbet sorusunu dersine ve kursuna bağlı bir olay olarak kaydeder.

    Kurs bağlantısı dersten çözülür ki aynı soru kurs dökümünde de bulunabilsin.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: Sorunun sorulduğu dersin kimliği.
        question: Öğrencinin sorduğu soru.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Returns:
        Eklenen olayın kimliği.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValueError: Şifreleyici öğrenciye uygun değilse.
    """
    # Kursu çözmeden önce diğer olay yazılarıyla aynı kilit sırasını kullan.
    with _event_transaction(conn, learner_id, cipher):
        course_id = _owned_lesson(conn, learner_id, lesson_id, lock=True)["course_id"]
        return log_event(conn, learner_id, "chat_question", {"question": question}, course_id=course_id, lesson_id=lesson_id, cipher=cipher)


class PathUnavailableError(ValueError):
    """Kurs bağlanırken öğrenciye ait onaylı rota bulunamadığını bildirir."""


def create_course(
    conn: Connection,
    learner_id: int,
    *,
    title: str,
    goal: str,
    source_slug: str | None,
    thread_id: str,
    embedding_model: str,
    llm_model: str | None = None,
    level: str | None = None,
    scope_report: dict | None = None,
    cipher: LearnerCipher | None = None,
    path_id: int | None = None,
    path_stage: int | None = None,
) -> int:
    """Kaynak kataloğundaki slug ile bir kurs açar ve kurs kimliğini döndürür.

    Katalog kimliği kaynak bağlantısını, embedding modeli de sonraki
    aramaların doğru koleksiyona gitmesini sağlar. Rota bağlantısı için
    onaylı satır kurs ve olay yazısı tamamlanana kadar korunur.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        title: Kursun başlığı.
        goal: Öğrencinin kendi sözleriyle hedefi.
        source_slug: Kayıtlı kaynağın slug değeri veya grilling sırasında seçilecekse None.
        thread_id: Kurs ajanının LangGraph thread kimliği. Ziyaretçiler için
            rastgele olmalı. F07 bu alana uuid4 ile üretilen kimliği verir.
        embedding_model: Kursun arayacağı koleksiyonun embedding modeli.
        llm_model: Öğrencinin kurs için seçtiği LLM modeli.
        level: Öğrencinin biliniyorsa seviyesi.
        scope_report: Varsa kursun yapılandırılmış kapsam raporu.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.
        path_id: Varsa bu kursun ait olduğu onaylı rota.
        path_stage: Rota içindeki sıfır tabanlı aşama indeksi.

    Returns:
        Oluşturulan kursun kimliği.

    Raises:
        PathUnavailableError: Rota bulunamazsa, başka öğrenciye aitse veya artık onaylı değilse.
        ValueError: Kaynak slug değeri katalogda yoksa veya şifreleyici öğrenciye uygun değilse.
        LookupError: Öğrenci bulunamazsa.
    """
    if (path_id is None) != (path_stage is None):
        raise ValueError("Rota ve aşama birlikte belirtilmeli.")
    with _event_transaction(conn, learner_id, cipher):
        # İçerik alanlarını SQL'e vermeden önce şifrele.
        if cipher and scope_report is not None:
            scope_report = cipher.seal_json(scope_report, "courses.scope_report")
        # Kaynak seçildiyse katalogdan çöz, seçilmediyse NULL olarak bırak.
        with conn.cursor(row_factory=dict_row) as cursor:
            if path_id is not None and cursor.execute(
                """
                SELECT 1 FROM learning_paths
                WHERE id = %s AND learner_id = %s AND status IN ('active', 'done') AND path IS NOT NULL
                FOR SHARE
                """,
                (path_id, learner_id),
            ).fetchone() is None:
                raise PathUnavailableError("Öğrenciye ait onaylı rota bulunamadı.")
            row = cursor.execute(
                """
                INSERT INTO courses (learner_id, title, goal, source_id, thread_id, embedding_model, llm_model, level, scope_report,
                                     path_id, path_stage, updated_at)
                SELECT %s, %s, %s, sources.id, %s, %s, %s, %s, %s, %s, %s, clock_timestamp()
                FROM (VALUES (%s::text)) AS selected(slug)
                LEFT JOIN sources ON sources.slug = selected.slug
                WHERE (selected.slug IS NULL OR sources.id IS NOT NULL)
                RETURNING id
                """,
                (
                    learner_id, _seal_text(title, cipher, "courses.title"), _seal_text(goal, cipher, "courses.goal"),
                    thread_id, embedding_model, llm_model, _seal_text(level, cipher, "courses.level"),
                    Jsonb(scope_report) if scope_report is not None else None, path_id, path_stage, source_slug,
                ),
            ).fetchone()

        if row is None:
            raise ValueError("Bilinmeyen kaynak.")
        # Kurs isteğini kurs kaydıyla birlikte sakla.
        log_event(conn, learner_id, "course_requested", {"goal": goal, "level": level, "source_slug": source_slug}, course_id=row["id"], cipher=cipher)
    return row["id"]


def discard_failed_course_start(
    conn: Connection, learner_id: int, course_id: int, *, cipher: LearnerCipher | None = None,
) -> None:
    """İlk adımı dönmeden hata veren kursu ve açılış olayını birlikte kaldırır.

    İstemci bu kursun kimliğini öğrenmedi. Başlangıcı tekrar denediğinde
    başarısız açılıştan kalan kurs ve öğrenme olayıyla karşılaşmamalı.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Başarısız isteğin öğrencisi.
        course_id: İlk adımı gösterilemeyen kurs.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Raises:
        ValueError: Kurs tamamlanmışsa veya şifreleyici öğrenciye uygun değilse.
        LookupError: Kurs öğrenciye ait değilse veya bulunamazsa.
    """
    with _event_transaction(conn, learner_id, cipher):
        # Tamamlanan veya F08'e geçmiş kurs silme yoluna giremez.
        course = _owned_course(conn, learner_id, course_id, lock=True)
        if course["status"] != "grilling" or course["brief"] is not None:
            raise ValueError("Bu kursun başlangıç kaydı kaldırılamaz.")

        # Olay genel günlüğe açık bir referans olarak kalmamalı.
        conn.execute(
            "DELETE FROM learning_events WHERE learner_id = %s AND course_id = %s", (learner_id, course_id),
        )
        conn.execute("DELETE FROM courses WHERE learner_id = %s AND id = %s", (learner_id, course_id))


def save_course_brief(
    conn: Connection, learner_id: int, course_id: int, brief: CourseBrief, *,
    cipher: LearnerCipher | None = None,
) -> None:
    """Doğrulanmış brief'i ve kursun üst bilgilerini birlikte kaydeder.

    Kurs satırı kilitliyken sahiplik ve şifreleme denetimi, ziyaretçi
    içeriğinin anahtarsız yazılmasını önler. F08'e kadar durum grilling kalır.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Kursun sahibi.
        course_id: Güncellenecek kursun kimliği.
        brief: Görüşme sonunda oluşturulan kurs özeti.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Raises:
        ValueError: Şifreleyici, kaynak veya kurs durumu uygun değilse.
        LookupError: Kurs öğrenciye ait değilse veya bulunamazsa.
    """
    # Satır kilidini ve güncellemeyi aynı transaction'da tut.
    with conn.transaction():
        course = _owned_course(conn, learner_id, course_id, lock=True)
        require_cipher(course["learner_kind"], learner_id, cipher, writing=True)
        if course["status"] != "grilling":
            raise ValueError("Kurs artık grilling aşamasında değil.")

        # Türetilmiş başlık ve seviye de brief ile aynı gizlilik kuralına tabi.
        data = brief.model_dump(mode="json")
        if cipher:
            data = cipher.seal_json(data, "courses.brief")
        result = conn.execute(
            """
            UPDATE courses SET title = %s, level = %s, brief = %s,
                source_id = sources.id, updated_at = clock_timestamp()
            FROM sources WHERE courses.id = %s AND courses.learner_id = %s AND sources.slug = %s
                AND (courses.source_id IS NULL OR courses.source_id = sources.id)
            """,
            (
                _seal_text(brief.title, cipher, "courses.title"),
                _seal_text(brief.level, cipher, "courses.level"), Jsonb(data),
                course_id, learner_id, brief.source_slug,
            ),
        )
        if not result.rowcount:
            raise ValueError("Brief için geçerli bir kurs kaynağı bulunamadı.")


def get_course_grilling(
    conn: Connection, learner_id: int, course_id: int, *, cipher: LearnerCipher | None = None,
) -> dict:
    """Kursa ait checkpoint bilgilerini ve varsa açılmış brief'i döndürür."""
    course = _owned_course(conn, learner_id, course_id)
    require_cipher(course["learner_kind"], learner_id, cipher, writing=False)
    with conn.cursor(row_factory=dict_row) as cursor:
        source = cursor.execute("SELECT slug, docs_url FROM sources WHERE id = %s", (course["source_id"],)).fetchone()
    running = conn.execute(
        """
        SELECT 1 FROM pg_stat_activity
        WHERE pid::text || '/' || extract(epoch FROM backend_start)::text = %s
        """,
        (course["grilling_runner"],),
    ).fetchone()
    return {key: course[key] for key in ("thread_id", "llm_model", "status", "design_attempt", "path_id", "path_stage")} | {
        "brief": _read_course_brief(course, cipher),
        "goal": cipher.open_text(course["goal"], "courses.goal") if cipher else course["goal"],
        "source_slug": source["slug"] if source else None,
        "docs_url": source["docs_url"] if source else None,
        "running": running is not None,
    }


def set_grilling_runner(
    conn: Connection, learner_id: int, course_id: int, thread_id: str, *,
    running: bool, restart_thread: str | None = None,
) -> None:
    """Kısa istek kilidi altında çalışan bağlantıyı işaretler veya işaretini kaldırır."""
    # Bağlantı kopunca işaret geçersizleşir; başlangıç saati yeniden kullanılan PID'yi ayırır.
    conn.execute(
        """
        UPDATE courses SET thread_id = COALESCE(%s, thread_id),
            grilling_runner = CASE WHEN %s THEN (
                SELECT pid::text || '/' || extract(epoch FROM backend_start)::text
                FROM pg_stat_activity WHERE pid = pg_backend_pid()
            ) ELSE NULL END
        WHERE id = %s AND learner_id = %s AND thread_id = %s
        """,
        (restart_thread, running, course_id, learner_id, thread_id),
    )


def _read_course_brief(course: dict, cipher: LearnerCipher | None) -> dict | None:
    """Kaydedilmiş brief'i ziyaretçi için doğru sütun bağlamıyla açar."""
    brief = course["brief"]
    return cipher.open_json(brief, "courses.brief") if cipher and brief is not None else brief


def save_curriculum(conn: Connection, learner_id: int, course_id: int, curriculum: Curriculum, *, cipher: LearnerCipher | None = None) -> None:
    """Kursun onay öncesi müfredatını, sözlüğünü ve ertelenen konularını değiştirir.

    Kurs satırını kilitlemek, eski taslak silinirken onayın araya girmesini
    ve öğrenci verilerinin silinmesini önler. Erteleme listesi aynı işlemde
    yazılır ve ziyaretçi için kurs sütununa bağlı şifreli bir zarf kullanılır.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        course_id: Taslağı güncellenecek kursun kimliği.
        curriculum: Öğrenme sırasındaki modüller, dersler, sözlük ve gerekçeli ertelemeler.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValueError: Kurs öğrenciye açılmışsa veya şifreleyici öğrenciye uygun değilse.
    """
    # Müfredat değişikliğini ve onayı aynı kurs satırı üzerinde sırala.
    with (conn.transaction() if conn.autocommit else nullcontext()), conn.cursor(row_factory=dict_row) as cursor:
        course = _owned_course(conn, learner_id, course_id, lock=True)
        require_cipher(course["learner_kind"], learner_id, cipher, writing=True)
        if course["status"] in ("active", "completed"):
            raise ValueError("Müfredat yalnız onay öncesinde değiştirilebilir.")

        # Eski taslağı sil. Modül silinince altındaki dersler de silinir.
        cursor.execute("DELETE FROM modules WHERE course_id = %s", (course_id,))
        cursor.execute("DELETE FROM glossary WHERE course_id = %s", (course_id,))

        # Liste sırasını birden başlayan pozisyonlarla sakla.
        for position, module in enumerate(curriculum.modules, start=1):
            row = cursor.execute(
                """
                INSERT INTO modules (course_id, position, title, summary, page_urls)
                VALUES (%s, %s, %s, %s, %s) RETURNING id
                """,
                (
                    course_id, position,
                    _seal_text(module.title, cipher, "modules.title"),
                    _seal_text(module.summary, cipher, "modules.summary"),
                    [cipher.seal_text(url, "modules.page_urls") for url in module.page_urls] if cipher else module.page_urls,
                ),
            ).fetchone()
            cursor.executemany(
                "INSERT INTO lessons (module_id, position, title, objective) VALUES (%s, %s, %s, %s)",
                (
                    (
                        row["id"], lesson_position,
                        _seal_text(lesson.title, cipher, "lessons.title"),
                        _seal_text(lesson.objective, cipher, "lessons.objective"),
                    )
                    for lesson_position, lesson in enumerate(module.lessons, start=1)
                ),
            )
        cursor.executemany(
            "INSERT INTO glossary (course_id, term, explanation, source_url) VALUES (%s, %s, %s, %s)",
            (
                (
                    course_id, _seal_text(entry.term, cipher, "glossary.term"),
                    _seal_text(entry.explanation, cipher, "glossary.explanation"),
                    _seal_text(entry.source_url, cipher, "glossary.source_url"),
                )
                for entry in curriculum.glossary
            ),
        )

        # Bütün taslak yazılınca yeniden öğrenci onayına aç.
        deferred = [item.model_dump(mode="json") for item in curriculum.deferred]
        cursor.execute(
            """
            UPDATE courses SET status = 'awaiting_approval', deferred_topics = %s, updated_at = clock_timestamp()
            WHERE id = %s
            """,
            (Jsonb(cipher.seal_json(deferred, "courses.deferred_topics") if cipher else deferred), course_id),
        )


def save_scope_report(
    conn: Connection, learner_id: int, course_id: int, report: ScopeReport, *, cipher: LearnerCipher | None = None,
) -> None:
    """Kapsam raporunu sahiplik ve ziyaretçi şifreleyicisi doğrulandıktan sonra yazar."""
    with (conn.transaction() if conn.autocommit else nullcontext()):
        course = _owned_course(conn, learner_id, course_id, lock=True)
        require_cipher(course["learner_kind"], learner_id, cipher, writing=True)
        data = report.model_dump(mode="json")
        if cipher:
            data = cipher.seal_json(data, "courses.scope_report")
        conn.execute(
            "UPDATE courses SET scope_report = %s, updated_at = clock_timestamp() WHERE id = %s",
            (Jsonb(data), course_id),
        )


def design_thread_id(thread_id: str, attempt: int = 0) -> str:
    """İlk tasarım ve yeniden başlatmalar için kursa bağlı checkpoint kimliği üretir."""
    return f"{thread_id}:design:{attempt}" if attempt else f"{thread_id}:design"


def chat_thread_id(thread_id: str, lesson_id: int) -> str:
    """Kurs thread kimliğinden ders sohbetinin kimliğini türetir."""
    return f"{thread_id}:chat:{lesson_id}"


def restart_course_design(conn: Connection, learner_id: int, course_id: int) -> None:
    """İstek kilidi altında sonraki tasarım çalışmasının sıra numarasını ayırır."""
    conn.execute(
        "UPDATE courses SET design_attempt = design_attempt + 1 WHERE id = %s AND learner_id = %s",
        (course_id, learner_id),
    )


def mark_module_ingested(conn: Connection, learner_id: int, module_id: int) -> None:
    """Tüm sayfaları hazır olan modüle öğrenci sahipliğiyle yükleme zamanı yazar."""
    conn.execute(
        """
        UPDATE modules SET ingested_at = COALESCE(ingested_at, clock_timestamp())
        FROM courses
        WHERE modules.id = %s AND modules.course_id = courses.id AND courses.learner_id = %s
        """,
        (module_id, learner_id),
    )


def approve_course(conn: Connection, learner_id: int, course_id: int, *, cipher: LearnerCipher | None = None) -> None:
    """Kursu etkinleştirir ve derslerin ilk ilerleme kayıtlarını açar.

    Tekrar onay geldiğinde var olan ilerlemeyi korumak, aynı isteğin
    yeniden işlenmesiyle öğrenci durumunun sıfırlanmasını önler.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        course_id: Onaylanacak kursun kimliği.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValueError: Kursun durumu onay bekleyen ya da etkin değilse veya şifreleyici öğrenciye uygun değilse.
    """
    # Durumu müfredat yazılarıyla aynı kurs kilidi altında denetle.
    with (conn.transaction() if conn.autocommit else nullcontext()):
        course = _owned_course(conn, learner_id, course_id, lock=True)
        require_cipher(course["learner_kind"], learner_id, cipher, writing=True)
        if course["status"] not in ("awaiting_approval", "active"):
            raise ValueError("Kurs onaya uygun durumda değil.")
        if course["status"] == "active":
            return

        conn.execute(
            "UPDATE courses SET status = 'active', updated_at = clock_timestamp() WHERE id = %s",
            (course_id,),
        )

        # İlk onayda mevcut ilerlemeyi koruyarak eksik kayıtları aç.
        conn.execute(
            """
            INSERT INTO progress (lesson_id, status, updated_at)
            SELECT lessons.id, 'not_started', clock_timestamp()
            FROM lessons JOIN modules ON modules.id = lessons.module_id
            WHERE modules.course_id = %s
            ON CONFLICT (lesson_id) DO NOTHING
            """,
            (course_id,),
        )


def _touch_course(conn: Connection, course_id: int) -> None:
    """Sahipliği doğrulanıp kilitlenmiş kursun değişiklik zamanını günceller."""
    conn.execute("UPDATE courses SET updated_at = clock_timestamp() WHERE id = %s", (course_id,))


def save_lesson_content(
    conn: Connection, learner_id: int, lesson_id: int, content: LessonContent, adaptation_note: str | None = None,
    *, cipher: LearnerCipher | None = None,
) -> None:
    """Doğrulanmış içeriği dersin üretim bilgileriyle birlikte kaydeder.

    İçerik, üretim zamanı ve hazır durumu birlikte yazılır. Böylece hazır
    görünen dersin içeriği aynı transaction içinde kullanılabilir olur.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: İçeriğin yazılacağı dersin kimliği.
        content: Doğrulanmış ders blokları.
        adaptation_note: Önceki sonuçların dersi nasıl değiştirdiği.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValueError: Derse ait quiz denemesi veya alıştırma cevabı varsa veya şifreleyici öğrenciye uygun değilse.
    """
    # Müfredat işlemleriyle aynı kilit sırasını koru, sonra yanıt yazılarını bekle.
    with (conn.transaction() if conn.autocommit else nullcontext()):
        lesson = _owned_lesson(conn, learner_id, lesson_id, lock=True)
        require_cipher(lesson["learner_kind"], learner_id, cipher, writing=True)
        course_id = lesson["course_id"]
        # Ders JSON'unu ve uyarlama notunu SQL'e göndermeden önce şifrele.
        data = content.model_dump(mode="json")
        stored_content = cipher.seal_json(data, "lessons.content") if cipher else data
        # Yanıtlar blok indeksine bağlıdır. Denetimi ders kilidini aldıktan sonra yap.
        updated = conn.execute(
            """
            UPDATE lessons SET content = %s, status = 'ready', generation_error = NULL, adaptation_note = %s, generated_at = clock_timestamp()
            WHERE id = %s
              AND NOT EXISTS (SELECT 1 FROM quiz_attempts WHERE lesson_id = lessons.id)
              AND NOT EXISTS (SELECT 1 FROM exercise_submissions WHERE lesson_id = lessons.id)
            """,
            (Jsonb(stored_content), _seal_text(adaptation_note, cipher, "lessons.adaptation_note"), lesson_id),
        )
        if updated.rowcount == 0:
            raise ValueError("Quiz denemesi veya alıştırma cevabı olan dersin içeriği değiştirilemez.")
        _touch_course(conn, course_id)


def claim_lesson_generation(conn: Connection, learner_id: int, lesson_id: int, *, cipher: LearnerCipher | None = None) -> bool:
    """Dersi üretime ayırır ve çağıranın üretim bağlantısı açıkken kilitli tutar."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cursor:
        lesson = _owned_lesson(conn, learner_id, lesson_id, lock=True)
        require_cipher(lesson["learner_kind"], learner_id, cipher, writing=True)
        if lesson["status"] not in {"planned", "failed"}:
            return False
        # Bağlantı beklenmedik şekilde kapanırsa PostgreSQL oturum kilidini bırakır.
        acquired = cursor.execute(
            "SELECT pg_try_advisory_lock(%s, %s) AS acquired", (_LESSON_GENERATION_LOCK, lesson_id),
        ).fetchone()["acquired"]
        if not acquired:
            return False
        _touch_course(conn, lesson["course_id"])
        conn.execute("UPDATE lessons SET status = 'generating', generation_error = NULL WHERE id = %s", (lesson_id,))
        return True


def recover_lesson_generation(
    conn: Connection, learner_id: int, lesson_id: int, *, cipher: LearnerCipher | None = None, error: str,
) -> bool:
    """Açık bir üretim bağlantısı kalmamışsa yarım dersi tekrar denenebilir yapar."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cursor:
        lesson = _owned_lesson(conn, learner_id, lesson_id, lock=True)
        require_cipher(lesson["learner_kind"], learner_id, cipher, writing=True)
        if lesson["status"] != "generating":
            return False
        acquired = cursor.execute(
            "SELECT pg_try_advisory_xact_lock(%s, %s) AS acquired", (_LESSON_GENERATION_LOCK, lesson_id),
        ).fetchone()["acquired"]
        if not acquired:
            return False
        set_lesson_status(conn, learner_id, lesson_id, "failed", cipher=cipher, error=error)
        return True


def set_lesson_status(
    conn: Connection, learner_id: int, lesson_id: int, status: str, *,
    cipher: LearnerCipher | None = None, error: str | None = None,
) -> None:
    """Dersin üretim durumunu ve bağlı kursun güncelleme zamanını değiştirir.

    Varsa üretim hatası ziyaretçi için şifreli saklanır.
    Üretim başarısız olsa da durumun kaydedilebilmesi için bu işlem
    ders içeriğinden bağımsızdır.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: Güncellenecek dersin kimliği.
        status: Yeni üretim durumu.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.
        error: Öğrenciye gösterilecek güvenli üretim hatası.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        psycopg.errors.CheckViolation: Üretim durumu şemada tanımlı değilse.
        ValueError: Üretim durumu ziyaretçi için geçersizse veya şifreleyici öğrenciye uygun değilse.
    """
    # Onay ve müfredat işlemleriyle aynı kilit sırasını kullan.
    with (conn.transaction() if conn.autocommit else nullcontext()):
        lesson = _owned_lesson(conn, learner_id, lesson_id, lock=True)
        require_cipher(lesson["learner_kind"], learner_id, cipher, writing=True)
        # Geçersiz ziyaretçi metni PostgreSQL hata kaydına girmesin.
        if cipher and status not in ("planned", "generating", "ready", "failed"):
            raise ValueError("Ders üretim durumu geçersiz.")
        course_id = lesson["course_id"]
        _touch_course(conn, course_id)
        # Üretim durumunu ders içeriğine dokunmadan yaz.
        conn.execute(
            "UPDATE lessons SET status = %s, generation_error = %s WHERE id = %s",
            (status, _seal_text(error, cipher, "lessons.generation_error"), lesson_id),
        )


def _read_lesson_content(data: dict, cipher: LearnerCipher | None) -> LessonContent:
    """Ders içeriğini açar ve eski dersleri eksik kavram alanlarıyla doğrular.

    F06'nın ilk sürümü kavram eşlemesi kaydetmiyordu. Aynı bloklar
    okunabilir ve cevaplanabilir, ancak terim kanıtı üretilmez.

    Args:
        data: PostgreSQL'de saklanan ders JSON değeri.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Returns:
        Doğrulanmış ders içeriği.

    Raises:
        ValidationError: Sahip içeriği ders şemasına uymuyorsa.
        ValueError: Ziyaretçi içeriği ders şemasına uymuyorsa.
        DecryptError: Ziyaretçi içeriği açılamazsa.
    """
    if cipher:
        data = cipher.open_json(data, "lessons.content")
    try:
        # shortcut: Eski bloklar hakimiyet sinyali üretmez, terimler ancak kaynaklı eşleme yapılınca eklenebilir.
        if isinstance(data, dict) and isinstance(data.get("blocks"), list):
            blocks = [
                {"concepts": [], **block}
                if isinstance(block, dict) and block.get("type") in ("quiz", "exercise") else block
                for block in data["blocks"]
            ]
            return LessonContent.model_validate({**data, "blocks": blocks}, context={"legacy_concepts": True})
        return LessonContent.model_validate(data)
    except ValidationError:
        if cipher:
            raise ValueError("ziyaretçi içeriği doğrulanamadı") from None
        raise


def get_lesson_content(conn: Connection, learner_id: int, lesson_id: int, *, cipher: LearnerCipher | None = None) -> LessonContent | None:
    """Saklanmış ders içeriğini tekrar doğrulayarak döndürür.

    Veritabanındaki JSON, mevcut blok sözleşmesiyle uyumluysa ders olarak
    kullanılabilir.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: Okunacak dersin kimliği.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Returns:
        Doğrulanmış içerik veya içerik yoksa None.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValidationError: Sahip içeriği ders şemasına uymuyorsa.
        ValueError: Ziyaretçi içeriği şemaya uymuyorsa veya şifreleyici uygun değilse.
        DecryptError: Ziyaretçi içeriği açılamazsa.
    """
    # Yalnız istenen dersin içeriğini oku.
    row = _owned_lesson(conn, learner_id, lesson_id)
    require_cipher(row["learner_kind"], learner_id, cipher, writing=False)
    # İçeriği üretilmemiş dersin JSON alanı boş kalır.
    data = row["content"]
    return None if data is None else _read_lesson_content(data, cipher)


def _lesson_block(content: dict | None, block_index: int, cipher: LearnerCipher | None) -> Block:
    """Kilitli dersten kayıt sırasında kullanılacak bloğu doğrulayarak döndürür.

    Yanıt yazılırken dersin içeriğinin değişmesini engeller. Quiz için
    aynı kilit deneme numaralarının da sırayla verilmesini sağlar.

    Args:
        content: Kilitli dersin veritabanında saklanan içeriği.
        block_index: Bloğun sıfırdan başlayan indeksi.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Returns:
        Doğrulanmış ders bloğu.

    Raises:
        ValueError: İçerik yoksa, geçersizse veya indeks aralık dışındaysa.
    """
    if content is None:
        raise ValueError("Ders içeriği bulunamadı.")

    # Negatif indeksin Python'da listenin sonuna erişmesini engelle.
    blocks = _read_lesson_content(content, cipher).blocks
    if type(block_index) is not int or not 0 <= block_index < len(blocks):
        raise ValueError("Blok indeksi dersin aralığında olmalı.")
    return blocks[block_index]


class LessonConflict(ValueError):
    """Üretim veya deneme durumu yeni ders işlemiyle uyuşmuyor."""


@contextmanager
def lesson_transaction(
    conn: Connection, learner_id: int, course_id: int, lesson_id: int, *,
    cipher: LearnerCipher | None = None,
) -> Iterator[None]:
    """Ders etkileşimini ve tamamlanma kontrolünü aynı işlemde sıralar."""
    with _event_transaction(conn, learner_id, cipher):
        lesson = _owned_lesson(conn, learner_id, lesson_id, lock=True)
        if lesson["course_id"] != course_id:
            raise LookupError("Ders belirtilen kursa ait değil.")
        if lesson["status"] != "ready":
            raise LessonConflict("Ders henüz hazır değil.")
        yield


def claim_lesson_reflection(conn: Connection, learner_id: int, lesson_id: int) -> bool:
    """Tamamlanmış dersin yalnız ilk yansıtma tetikleyicisini ayırır.

    Çağıran ders işlemi altında her alıştırmanın başarıyla değerlendirildiğini
    doğrular. Başarısız değerlendirme, yeniden deneme için işareti boş bırakır.
    İşaret, son quiz ve değerlendiricinin aynı dersi iki kez tetiklemesini önler.

    Args:
        conn: Dersi kilitlemiş transaction bağlantısı.
        learner_id: Dersi tamamlayan öğrenci.
        lesson_id: Yansıtılmaya hazır dersin kimliği.

    Returns:
        Bu işlem ilk tetikleyiciyi ayırdıysa doğru.
    """
    return conn.execute(
        """
        UPDATE lessons SET reflection_claimed = true
        FROM modules, courses, progress
        WHERE lessons.id = %s AND NOT lessons.reflection_claimed
          AND modules.id = lessons.module_id AND courses.id = modules.course_id
          AND courses.learner_id = %s AND progress.lesson_id = lessons.id AND progress.status = 'completed'
        """, (lesson_id, learner_id),
    ).rowcount == 1


def finish_lesson_reflection(conn: Connection, learner_id: int, lesson_id: int) -> bool:
    """Kalıcı profil yenilemesinden sonra aynı derse tek seferlik bitiş işareti koyar.

    Args:
        conn: Yansıtma yazısı commit edilmiş bağlantı.
        learner_id: İşaretin yazılacağı dersin sahibi.
        lesson_id: Yenilemesi tamamlanan ders.

    Returns:
        Bu iş ilk kez bitiş işareti yazdıysa doğru.
    """
    return conn.execute(
        """
        UPDATE lessons SET reflection_finished = true
        FROM modules, courses
        WHERE lessons.id = %s AND lessons.reflection_claimed AND NOT lessons.reflection_finished
          AND modules.id = lessons.module_id AND courses.id = modules.course_id
          AND courses.learner_id = %s
        """, (lesson_id, learner_id),
    ).rowcount == 1


def get_lesson_activity(
    conn: Connection, learner_id: int, lesson_id: int, *, cipher: LearnerCipher | None = None,
) -> tuple[dict[int, list[dict]], set[int], str]:
    """Yalnız deneme sayılarını, cevap varlığını ve öğrenme durumunu okur."""
    lesson = _owned_lesson(conn, learner_id, lesson_id)
    require_cipher(lesson["learner_kind"], learner_id, cipher, writing=False)
    with conn.cursor(row_factory=dict_row) as cursor:
        attempts = {}
        for row in cursor.execute(
            """SELECT block_index, chosen_option, is_correct, attempt_no
               FROM quiz_attempts WHERE lesson_id = %s ORDER BY block_index, attempt_no""",
            (lesson_id,),
        ):
            attempts.setdefault(row.pop("block_index"), []).append(row)
        submitted = {row["block_index"] for row in cursor.execute(
            "SELECT DISTINCT block_index FROM exercise_submissions WHERE lesson_id = %s", (lesson_id,),
        )}
        progress = cursor.execute("SELECT status FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    return attempts, submitted, progress["status"] if progress else "not_started"


def has_code_prediction(
    conn: Connection, learner_id: int, lesson_id: int, block_index: int, *,
    cipher: LearnerCipher | None = None,
) -> bool:
    """Kilitli ders etkileşiminde bloğun daha önceki tahminini arar."""
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT payload FROM learning_events
            WHERE learner_id = %s AND lesson_id = %s AND kind = 'code_prediction'
            """,
            (learner_id, lesson_id),
        )
        for row in rows:
            payload = row["payload"]
            if cipher:
                payload = cipher.open_json(payload, "learning_events.payload")
            if payload.get("block_index") == block_index:
                return True
    return False


def record_quiz_attempt(conn: Connection, learner_id: int, lesson_id: int, block_index: int, chosen_option: int, *, cipher: LearnerCipher | None = None) -> dict:
    """Quiz cevabını değerlendirir ve sıradaki denemeyi kaydeder.

    Doğruluk dersin cevap anahtarından hesaplanır. Ders kilidi iki isteğin
    aynı deneme numarasını almasını önler.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: Quiz içeren dersin kimliği.
        block_index: Quiz bloğunun sıfırdan başlayan indeksi.
        chosen_option: Seçilen seçeneğin sıfırdan başlayan indeksi.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Returns:
        Doğruluk, deneme numarası ve seçilen seçeneğin açıklaması. Doğru
        seçeneğin indeksi yalnız başarılı denemeye eklenir.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        LessonConflict: Quiz daha önce doğru cevaplandıysa.
        ValueError: Ders içeriği, quiz bloğu veya seçenek indeksi geçersizse veya şifreleyici öğrenciye uygun değilse.
        DecryptError: Ziyaretçi içeriği açılamazsa.
    """
    with _event_transaction(conn, learner_id, cipher):
        lesson = _owned_lesson(conn, learner_id, lesson_id, lock=True)
        # Blok ve seçenek aralığını denetle, doğruluğu kayıtlı cevaptan hesapla.
        block = _lesson_block(lesson["content"], block_index, cipher)
        if (
            not isinstance(block, QuizBlock)
            or type(chosen_option) is not int
            or not 0 <= chosen_option < len(block.options)
        ):
            raise ValueError("Blok bir quiz olmalı ve seçim quiz seçeneklerinin aralığında olmalı.")
        is_correct = chosen_option == block.correct_option

        # Ders kilitliyken önceki denemelerden sıradaki numarayı ver ve yaz.
        with conn.cursor(row_factory=dict_row) as cursor:
            row = cursor.execute(
                """
                INSERT INTO quiz_attempts (lesson_id, block_index, chosen_option, is_correct, attempt_no)
                SELECT %s, %s, %s, %s, (count(*) + 1)::int
                FROM quiz_attempts WHERE lesson_id = %s AND block_index = %s
                HAVING NOT COALESCE(bool_or(is_correct), false)
                RETURNING attempt_no
                """,
                (lesson_id, block_index, chosen_option, is_correct, lesson_id, block_index),
            ).fetchone()

        if row is None:
            raise LessonConflict("Bu quiz zaten doğru cevaplandı.")

        # Seçilen yanlış şık da dahil olmak üzere denemeyi öğrenci günlüğüne ekle.
        log_event(conn, learner_id, "quiz_attempt", {
            "block_index": block_index, "question": block.question, "chosen_option": chosen_option,
            "chosen_text": block.options[chosen_option].text, "is_correct": is_correct,
            "attempt_no": row["attempt_no"], "concepts": block.concepts,
        }, course_id=lesson["course_id"], lesson_id=lesson_id, cipher=cipher)

    # Yalnız seçilen seçeneğin açıklamasını ve doğruysa cevap indeksini ver.
    result = {
        "is_correct": is_correct,
        "attempt_no": row["attempt_no"],
        "explanation": block.options[chosen_option].explanation,
    }
    if is_correct:
        result["correct_option"] = block.correct_option
    return result


def add_exercise_submission(conn: Connection, learner_id: int, lesson_id: int, block_index: int, answer: str, *, cipher: LearnerCipher | None = None) -> int:
    """Alıştırma cevabını değerlendirme öncesinde kaydeder.

    Blok türü doğrulanır ki quiz veya anlatım bloklarına açık uçlu cevap
    bağlanmasın ve değerlendirici yalnız alıştırma cevaplarını alsın.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: Alıştırma içeren dersin kimliği.
        block_index: Alıştırma bloğunun sıfırdan başlayan indeksi.
        answer: Öğrencinin açık uçlu cevabı.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Returns:
        Kaydedilen cevabın kimliği.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValueError: Belirtilen blok geçerli bir alıştırma değilse veya şifreleyici öğrenciye uygun değilse.
        DecryptError: Ziyaretçi içeriği açılamazsa.
    """
    with (conn.transaction() if conn.autocommit else nullcontext()), conn.cursor(row_factory=dict_row) as cursor:
        # Ders içeriği kilitliyken bloğun alıştırma olduğunu doğrula.
        lesson = _owned_lesson(conn, learner_id, lesson_id, lock=True)
        require_cipher(lesson["learner_kind"], learner_id, cipher, writing=True)
        if not isinstance(_lesson_block(lesson["content"], block_index, cipher), ExerciseBlock):
            raise ValueError("Belirtilen blok bir alıştırma olmalı.")

        # Değerlendirme alanları daha sonra doldurulmak üzere boş bırakılır.
        row = cursor.execute(
            """
            INSERT INTO exercise_submissions (lesson_id, block_index, answer)
            VALUES (%s, %s, %s) RETURNING id
            """,
            (lesson_id, block_index, _seal_text(answer, cipher, "exercise_submissions.answer")),
        ).fetchone()
        return row["id"]


def get_exercise_evaluations(
    conn: Connection, learner_id: int, lesson_id: int, *, cipher: LearnerCipher | None = None,
) -> dict[int, dict]:
    """Her bloğun son cevabından yalnız öğrenciye gösterilecek değerlendirme alanlarını okur."""
    lesson = _owned_lesson(conn, learner_id, lesson_id)
    require_cipher(lesson["learner_kind"], learner_id, cipher, writing=False)
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT DISTINCT ON (block_index) block_index, evaluation_status AS evaluation, verdict, feedback
            FROM exercise_submissions WHERE lesson_id = %s ORDER BY block_index, id DESC
            """, (lesson_id,),
        ).fetchall()
    return {
        row["block_index"]: {
            "submitted": True, "evaluation": row["evaluation"], "verdict": row["verdict"],
            "feedback": cipher.open_text(row["feedback"], "exercise_submissions.feedback")
            if cipher and row["feedback"] is not None else row["feedback"],
        }
        for row in rows
    }


def get_exercise_submission(
    conn: Connection, learner_id: int, lesson_id: int, block_index: int, *, cipher: LearnerCipher | None = None,
) -> dict | None:
    """Son cevabı ve yalnız tamamlanmış değerlendirme sonucunu sohbet için okur."""
    lesson = _owned_lesson(conn, learner_id, lesson_id)
    require_cipher(lesson["learner_kind"], learner_id, cipher, writing=False)
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """
            SELECT answer, evaluation_status AS evaluation, verdict, feedback FROM exercise_submissions
            WHERE lesson_id = %s AND block_index = %s ORDER BY id DESC LIMIT 1
            """, (lesson_id, block_index),
        ).fetchone()
    if row is None:
        return None
    answer = cipher.open_text(row["answer"], "exercise_submissions.answer") if cipher else row["answer"]
    if row["evaluation"] != "done":
        return {"answer": answer, "verdict": None, "feedback": None, "evaluation": row["evaluation"]}
    feedback = row["feedback"]
    if cipher and feedback is not None:
        feedback = cipher.open_text(feedback, "exercise_submissions.feedback")
    return {"answer": answer, "verdict": row["verdict"], "feedback": feedback, "evaluation": row["evaluation"]}


def get_pending_exercise_answer(
    conn: Connection, learner_id: int, lesson_id: int, block_index: int, *, cipher: LearnerCipher | None = None,
) -> tuple[int, str] | None:
    """Son gönderim değerlendirme bekliyorsa kimliğini ve açılmış cevabını döndürür."""
    lesson = _owned_lesson(conn, learner_id, lesson_id)
    require_cipher(lesson["learner_kind"], learner_id, cipher, writing=False)
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """
            SELECT id, answer, evaluation_status FROM exercise_submissions
            WHERE lesson_id = %s AND block_index = %s ORDER BY id DESC LIMIT 1
            """, (lesson_id, block_index),
        ).fetchone()
    if row is None or row["evaluation_status"] != "pending":
        return None
    answer = row["answer"]
    return row["id"], cipher.open_text(answer, "exercise_submissions.answer") if cipher else answer


def set_exercise_evaluation(
    conn: Connection, learner_id: int, lesson_id: int, block_index: int, status: Literal["pending", "failed"],
    *, cipher: LearnerCipher | None = None,
) -> bool:
    """Kilitli ders işleminde son cevabı bekleyen ve başarısız durumları arasında geçirir."""
    lesson = _owned_lesson(conn, learner_id, lesson_id, lock=True)
    require_cipher(lesson["learner_kind"], learner_id, cipher, writing=True)
    previous = {"pending": "failed", "failed": "pending"}[status]
    return conn.execute(
        """
        UPDATE exercise_submissions SET evaluation_status = %s
        WHERE id = (SELECT max(id) FROM exercise_submissions WHERE lesson_id = %s AND block_index = %s)
          AND evaluation_status = %s
        """, (status, lesson_id, block_index, previous),
    ).rowcount == 1


def _touch_submission_course(conn: Connection, learner_id: int, submission_id: int) -> None:
    """Cevabın kursunu aynı yazıda öğrenciye göre doğrular ve kilitler.

    Son etkinlik zamanını yalnız yetkili kurs için güncellemek, başka bir
    öğrencinin cevabını okumadan ve değiştirmeden erişimi reddeder.

    Args:
        conn: Olay kilidi alınmış PostgreSQL bağlantısı.
        learner_id: Kursun ait olması gereken öğrencinin kimliği.
        submission_id: Değerlendirilen cevabın kimliği.

    Raises:
        LookupError: Cevap öğrenciye ait değilse veya bulunamazsa.
    """
    # Kursu kilitleyen güncellemeyi sahiplikle sınırla.
    result = conn.execute(
        """
        UPDATE courses SET updated_at = clock_timestamp()
        FROM modules
        JOIN lessons ON lessons.module_id = modules.id
        JOIN exercise_submissions ON exercise_submissions.lesson_id = lessons.id
        WHERE courses.id = modules.course_id AND exercise_submissions.id = %s
          AND courses.learner_id = %s
        """,
        (submission_id, learner_id),
    )
    if result.rowcount == 0:
        raise LookupError(f"Alıştırma cevabı bulunamadı: {submission_id}")


def save_exercise_feedback(
    conn: Connection, learner_id: int, submission_id: int, verdict: str, feedback: str, *,
    misconception: str | None = None, cipher: LearnerCipher | None = None,
) -> None:
    """Alıştırmanın değerlendirme sonucunu, geri bildirimini ve zamanını kaydeder.

    Sonuç var olan cevaba eklenir. Bu sayede değerlendirme tamamlanmadan da
    öğrenci cevabı saklanabilir.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        submission_id: Değerlendirilen cevabın kimliği.
        verdict: Değerlendiricinin sonucu.
        feedback: Öğrenciye yönelik geri bildirim.
        misconception: Yalnız öğrenme olayına yazılan somut yanılgı.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        psycopg.errors.CheckViolation: Sonuç şemada tanımlı değilse.
        ValueError: Sonuç ziyaretçi için geçersizse veya şifreleyici öğrenciye uygun değilse.
        DecryptError: Ziyaretçi içeriği açılamazsa.
    """
    with _event_transaction(conn, learner_id, cipher):
        # Geçersiz ziyaretçi metni PostgreSQL hata kaydına girmesin.
        if cipher and verdict not in ("correct", "partial", "incorrect"):
            raise ValueError("Alıştırma sonucu geçersiz.")
        # Olay kilidinden sonra kursu kilitle ve etkinlik zamanını güncelle.
        _touch_submission_course(conn, learner_id, submission_id)
        # Blok etiketlerini mevcut cevabın bağlı olduğu ders içeriğinden oku.
        with conn.cursor(row_factory=dict_row) as cursor:
            row = cursor.execute(
                """
                UPDATE exercise_submissions
                SET verdict = %s, feedback = %s, evaluated_at = clock_timestamp(), evaluation_status = 'done'
                FROM lessons JOIN modules ON modules.id = lessons.module_id
                WHERE exercise_submissions.id = %s AND lessons.id = exercise_submissions.lesson_id
                  AND exercise_submissions.evaluation_status <> 'done'
                RETURNING lesson_id, block_index, modules.course_id, lessons.content
                """,
                (verdict, _seal_text(feedback, cipher, "exercise_submissions.feedback"), submission_id),
            ).fetchone()
        if row is None:
            raise LookupError(f"Alıştırma cevabı bulunamadı: {submission_id}")
        block = _lesson_block(row["content"], row["block_index"], cipher)
        if not isinstance(block, ExerciseBlock):
            raise ValueError("Belirtilen blok bir alıştırma olmalı.")

        # Değerlendirme ve ona dayanan olay birlikte commit edilir.
        log_event(conn, learner_id, "exercise_feedback", {
            "block_index": row["block_index"], "verdict": verdict, "concepts": block.concepts, "submission_id": submission_id,
            "misconception": misconception,
        }, course_id=row["course_id"], lesson_id=row["lesson_id"], cipher=cipher)


def set_progress(conn: Connection, learner_id: int, lesson_id: int, status: str, *, cipher: LearnerCipher | None = None) -> None:
    """Öğrencinin ders durumunu ve ilgili zamanları ekler veya günceller.

    İlk başlangıç, sonraki durum geçişlerinde de saklanır. Tamamlanma
    zamanı tamamlanma durumu yazıldığında kaydedilir, diğer durumlarda
    temizlenir. Her değişiklik kursa yansıtılır.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: İlerlemesi güncellenecek dersin kimliği.
        status: Öğrencinin yeni ders durumu.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        psycopg.errors.CheckViolation: İlerleme durumu şemada tanımlı değilse.
        ValueError: İlerleme durumu ziyaretçi için geçersizse veya şifreleyici öğrenciye uygun değilse.
    """
    with _event_transaction(conn, learner_id, cipher):
        # Geçersiz ziyaretçi metni PostgreSQL hata kaydına girmesin.
        if cipher and status not in ("not_started", "in_progress", "completed"):
            raise ValueError("Ders ilerleme durumu geçersiz.")
        # Onayla aynı sırada önce kursu kilitle ve zamanını güncelle.
        lesson = _owned_lesson(conn, learner_id, lesson_id, lock=True)
        course_id = lesson["course_id"]
        _touch_course(conn, course_id)

        previous = None
        if status == "completed":
            with conn.cursor(row_factory=dict_row) as cursor:
                previous = cursor.execute("SELECT status FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()

        # İlk başlangıcı koru, tamamlanma ve güncelleme zamanlarını yaz.
        conn.execute(
            """
            INSERT INTO progress (lesson_id, status, started_at, completed_at, updated_at)
            VALUES (%s, %s, CASE WHEN %s = 'in_progress' THEN clock_timestamp() END,
                           CASE WHEN %s = 'completed' THEN clock_timestamp() END, clock_timestamp())
            ON CONFLICT (lesson_id) DO UPDATE SET
                status = EXCLUDED.status,
                started_at = COALESCE(progress.started_at, EXCLUDED.started_at),
                completed_at = EXCLUDED.completed_at,
                updated_at = EXCLUDED.updated_at
            """,
            (lesson_id, status, status, status),
        )

        # Tekrarlanan tamamlanma yazıları olay üretmez, yeniden bitirme üretir.
        if status == "completed" and (previous is None or previous["status"] != "completed"):
            log_event(conn, learner_id, "lesson_completed", {}, course_id=course_id, lesson_id=lesson_id, cipher=cipher)
        # Dersi geri açmak da rotayı yeniden etkin yapabilir; karar ders yazısıyla birlikte commit edilir.
        path_id = lesson["path_id"]
        if path_id is not None:
            path = get_learning_paths(conn, learner_id, path_id, cipher=cipher)[0]
            links = path_course_states(conn, learner_id, path_id).get(path_id, {})
            done = all(stage["skip"] or links.get(index, {}).get("done")
                       for index, stage in enumerate(path["path"]["stages"]))
            status = "done" if done else "active"
            if status != path["status"]:
                save_path_state(conn, learner_id, path_id, status, cipher=cipher)


def learner_course_history(
    conn: Connection,
    learner_id: int,
    *,
    cipher: LearnerCipher | None = None,
    exclude_course_id: int | None = None,
) -> list[dict]:
    """İlk görüşme için öğrencinin en yeni on kursunun kısa özetini okur.

    Kurslar oluşturulma zamanına, eşitlikte kimliğe göre sıralanır. Ders
    sayıları tüm modülleri kapsar. Tamamlanma yalnız progress kaydındaki
    completed durumundan gelir. Modül ve ertelenen konu başlıklarının
    ilk sekizi müfredat sırasını korur. Ziyaretçi metni yalnız bellekte açılır.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Geçmişin sahibi olan öğrenci.
        cipher: Ziyaretçinin isteğe bağlı şifreleyicisi.
        exclude_course_id: İlk görüşmesi hazırlanan kursun kimliği.

    Returns:
        Başlık, kaynak, durum, ders sayıları ve konu başlıklarını içeren kurs özetleri.
    """
    require_cipher(get_learner_kind(conn, learner_id), learner_id, cipher, writing=False)
    with conn.cursor(row_factory=dict_row) as cursor:
        courses = cursor.execute(
            """
            WITH recent AS (
                SELECT id, title, source_id, status, deferred_topics, created_at
                FROM courses
                WHERE learner_id = %s AND id IS DISTINCT FROM %s
                ORDER BY created_at DESC, id DESC
                LIMIT 10
            )
            SELECT recent.title, sources.slug AS source_slug, recent.status, recent.deferred_topics,
                counts.lesson_count, counts.completed_lesson_count,
                ARRAY(
                    SELECT title FROM modules WHERE course_id = recent.id ORDER BY position LIMIT 8
                ) AS module_titles
            FROM recent
            LEFT JOIN sources ON sources.id = recent.source_id
            CROSS JOIN LATERAL (
                SELECT count(lessons.id) AS lesson_count,
                    count(*) FILTER (WHERE progress.status = 'completed') AS completed_lesson_count
                FROM modules
                JOIN lessons ON lessons.module_id = modules.id
                LEFT JOIN progress ON progress.lesson_id = lessons.id
                WHERE modules.course_id = recent.id
            ) AS counts
            ORDER BY recent.created_at DESC, recent.id DESC
            """,
            (learner_id, exclude_course_id),
        ).fetchall()
    for course in courses:
        deferred = course.pop("deferred_topics")
        if cipher:
            course["title"] = cipher.open_text(course["title"], "courses.title")
            course["module_titles"] = [cipher.open_text(title, "modules.title") for title in course["module_titles"]]
            if deferred is not None:
                deferred = cipher.open_json(deferred, "courses.deferred_topics")
        course["deferred_titles"] = [item["topic"] for item in (deferred or [])[:8]]
    return courses


def get_course_tree(conn: Connection, learner_id: int, course_id: int, *, cipher: LearnerCipher | None = None) -> dict:
    """Kurs satırını, sıralı müfredatı, ilerlemeyi, sözlüğü ve ertelenen konuları döndürür.

    Özet görünümü ders içeriğinden ayrı okumak, kurs ağacının büyük JSON
    alanlarını taşımadan kullanılmasını sağlar. Eski kurslarda erteleme
    sütunu boşsa kurs ağacı boş bir liste döndürür.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        course_id: Okunacak kursun kimliği.
        cipher: Ziyaretçinin istek için türetilmiş şifreleyicisi.

    Returns:
        Kurs alanları, modül ve ders listeleri, sözlük ve gerekçeli ertelemeler.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValueError: Şifreleyici öğrenciye uygun değilse.
        DecryptError: Ziyaretçi içeriği açılamazsa.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        # Kursun üst bilgilerini öğrenciye göre sınırla.
        course = _owned_course(conn, learner_id, course_id)
        require_cipher(course.pop("learner_kind"), learner_id, cipher, writing=False)

        # Onaysız dersleri de göster. Modül ve dersleri aynı sorguda okuyarak
        # eşzamanlı taslak değişikliğinde iki farklı müfredat sürümünü karıştırma.
        modules = cursor.execute(
            """
            SELECT modules.*, COALESCE(
                jsonb_agg(jsonb_build_object(
                    'id', lessons.id,
                    'title', lessons.title,
                    'objective', lessons.objective,
                    'position', lessons.position,
                    'generation_error', lessons.generation_error,
                    'adaptation_note', lessons.adaptation_note,
                    'reflection_claimed', lessons.reflection_claimed,
                    'reflection_finished', lessons.reflection_finished,
                    'status', lessons.status,
                    'progress_status', progress.status
                ) ORDER BY lessons.position) FILTER (WHERE lessons.id IS NOT NULL),
                '[]'::jsonb
            ) AS lessons
            FROM modules JOIN courses ON courses.id = modules.course_id
            LEFT JOIN lessons ON lessons.module_id = modules.id
            LEFT JOIN progress ON progress.lesson_id = lessons.id
            WHERE modules.course_id = %s AND courses.learner_id = %s
            GROUP BY modules.id
            ORDER BY modules.position
            """,
            (course_id, learner_id),
        ).fetchall()

        # Sözlüğü terim sırasıyla ağaç sonucuna ekle.
        glossary = cursor.execute(
            """
            SELECT glossary.* FROM glossary JOIN courses ON courses.id = glossary.course_id
            WHERE glossary.course_id = %s AND courses.learner_id = %s ORDER BY lower(glossary.term)
            """,
            (course_id, learner_id),
        ).fetchall()
    deferred = course.pop("deferred_topics")
    # Şifreli alanları bellekte aç ve sözlüğü gerçek terimlerle sırala.
    if cipher:
        for field in ("title", "goal", "level"):
            if course[field] is not None:
                course[field] = cipher.open_text(course[field], f"courses.{field}")
        if course["scope_report"] is not None:
            course["scope_report"] = cipher.open_json(course["scope_report"], "courses.scope_report")
        if deferred is not None:
            deferred = cipher.open_json(deferred, "courses.deferred_topics")
        for module in modules:
            module["title"] = cipher.open_text(module["title"], "modules.title")
            module["summary"] = cipher.open_text(module["summary"], "modules.summary")
            module["page_urls"] = [cipher.open_text(url, "modules.page_urls") for url in module["page_urls"]]
            for lesson in module["lessons"]:
                lesson["title"] = cipher.open_text(lesson["title"], "lessons.title")
                lesson["objective"] = cipher.open_text(lesson["objective"], "lessons.objective")
                for field in ("generation_error", "adaptation_note"):
                    if lesson[field] is not None:
                        lesson[field] = cipher.open_text(lesson[field], f"lessons.{field}")
        for entry in glossary:
            for field in ("term", "explanation", "source_url"):
                if entry[field] is not None:
                    entry[field] = cipher.open_text(entry[field], f"glossary.{field}")
        glossary.sort(key=lambda entry: entry["term"].lower())
    course["brief"] = _read_course_brief(course, cipher)
    return {**course, "modules": modules, "glossary": glossary, "deferred": deferred if deferred is not None else []}


def set_showcase(conn: Connection, learner_id: int, course_id: int, flag: bool) -> None:
    """Sahip kursunun vitrin durumunu günceller.

    Kurs kilidi, sahiplik denetimini ve vitrin değişikliğini aynı işlemde tutar.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Kursu yöneten öğrencinin kimliği.
        course_id: Vitrin durumu değişecek kursun kimliği.
        flag: Kurs herkese gösterilecekse doğru.

    Raises:
        LookupError: Kurs öğrenciye ait değilse veya bulunamazsa.
        ValueError: Öğrenci sitenin sahibi değilse.
    """
    # Kurs sahibi ve öğrenci türünü aynı kilit sorgusunda doğrula.
    with (conn.transaction() if conn.autocommit else nullcontext()):
        course = _owned_course(conn, learner_id, course_id, lock=True)
        if course["learner_kind"] != "owner":
            raise ValueError("Vitrine yalnız sahip kursları eklenebilir.")
        conn.execute("UPDATE courses SET is_showcase = %s WHERE id = %s", (flag, course_id))


def list_showcase_courses(conn: Connection, *, course_id: int | None = None) -> list[dict]:
    """Sahibin vitrin kurslarının başlıklarını, hedeflerini ve ders ağacını döndürür.

    Sahibin yazdığı kurs hedefi (`goal`) olduğu gibi yayımlanır. Vitrine hangi
    içeriğin gireceğine sahip karar verir (F12 kalite kontrolü).
    Tek kurs istendiğinde aynı yayın denetiminden geçen sözlük ve
    ertelenen konular da eklenir.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT courses.id, courses.title, courses.goal, ARRAY(
                SELECT jsonb_build_object('title', modules.title, 'lessons', ARRAY(
                    SELECT jsonb_build_object('id', lessons.id, 'title', lessons.title)
                    FROM lessons WHERE lessons.module_id = modules.id
                    ORDER BY lessons.position
                ))
                FROM modules WHERE modules.course_id = courses.id
                ORDER BY modules.position
            ) AS modules,
            CASE WHEN %s::bigint IS NOT NULL THEN ARRAY(
                SELECT jsonb_build_object(
                    'term', glossary.term, 'explanation', glossary.explanation, 'source_url', glossary.source_url
                )
                FROM glossary WHERE glossary.course_id = courses.id
                ORDER BY lower(glossary.term)
            ) END AS glossary,
            CASE WHEN %s::bigint IS NOT NULL THEN COALESCE(courses.deferred_topics, '[]'::jsonb) END AS deferred
            FROM courses JOIN learners ON learners.id = courses.learner_id
            WHERE courses.is_showcase AND learners.kind = 'owner'
              AND (%s::bigint IS NULL OR courses.id = %s)
            ORDER BY courses.id
            """,
            (course_id, course_id, course_id, course_id),
        ).fetchall()
    if course_id is None:
        for row in rows:
            del row["glossary"]
            del row["deferred"]
    return rows


def get_showcase_lesson(conn: Connection, lesson_id: int, *, course_id: int | None = None) -> dict:
    """Hazır bir vitrin dersini açık içerik görünümüne dönüştürür.

    Yalnız içerik alanı okunur, böylece uyarlama notu ve öğrenciye ait
    ilerleme verileri açık görünüme girmez.
    Açık alanda kalan, sahibin yazdığı ders metni olduğu gibi yayımlanır.
    Vitrine hangi içeriğin gireceğine sahip karar verir (F12 kalite kontrolü).

    Args:
        conn: Açık PostgreSQL bağlantısı.
        lesson_id: Herkese açık dersin kimliği.
        course_id: Dersin ait olması gereken vitrin kursu, verilmişse.

    Returns:
        Cevap alanları çıkarılmış ders içeriği.

    Raises:
        LookupError: Hazır ve yayınlanmış bir sahip dersi bulunamazsa.
    """
    # Yayın durumunu ve içeriği aynı sorguda oku.
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """
            SELECT lessons.content FROM lessons
            JOIN modules ON modules.id = lessons.module_id
            JOIN courses ON courses.id = modules.course_id
            JOIN learners ON learners.id = courses.learner_id
            WHERE lessons.id = %s AND lessons.status = 'ready' AND lessons.content IS NOT NULL
              AND courses.is_showcase AND learners.kind = 'owner'
              AND (%s::bigint IS NULL OR courses.id = %s)
            """,
            (lesson_id, course_id, course_id),
        ).fetchone()
    if row is None:
        raise LookupError(f"Vitrin dersi bulunamadı: {lesson_id}")
    return public_view(_read_lesson_content(row["content"], None))


def delete_learner(conn: Connection, learner_id: int, *, older_than: timedelta | None = None) -> list[str]:
    """Ziyaretçiyi ve PostgreSQL'deki bağlı kayıtlarını silip kurs ve rota thread kimliklerini döndürür.

    Olay yazısı ve model yenilemesi öğrenci satırını koruduğu için cascade
    bu yazılar tamamlanana kadar bekler. Çağıran commit sonrası Store modelini
    ve döndürülen thread kimliklerine ait checkpoint kayıtlarını siler.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Silinecek ziyaretçinin kimliği.
        older_than: Varsa son görülme zamanı kilit altında bu eşiğe karşı yeniden denetlenir.

    Returns:
        Silinen kurs ve rotaların checkpoint temizliği için gereken thread kimlikleri.

    Raises:
        LookupError: Ziyaretçi bulunamazsa veya son görülme zamanı eşikten yeniyse.
        ValueError: Silinmek istenen öğrenci sitenin sahibiyse.
    """
    with (conn.transaction() if conn.autocommit else nullcontext()), conn.cursor(row_factory=dict_row) as cursor:
        # Kursları toplamadan önce öğrenciyi kilitle ki araya yeni bir kurs eklenemesin.
        learner = cursor.execute(
            """SELECT id FROM learners WHERE id = %s AND kind = 'visitor'
               AND (%s::interval IS NULL OR last_seen_at < statement_timestamp() - %s::interval)
               FOR UPDATE""",
            (learner_id, older_than, older_than),
        ).fetchone()
        if learner is None:
            if learner_id == get_owner_id(conn):
                raise ValueError("Sahip öğrenci silinemez.")
            raise LookupError("Öğrenci bulunamadı.")
        rows = cursor.execute("SELECT thread_id, design_attempt FROM courses WHERE learner_id = %s", (learner_id,)).fetchall()
        # shortcut: Sohbet thread'leri öğrenci silinirken temizlenir. save_curriculum etkin ve tamamlanmış
        # kursları reddettiği için yeniden tasarım onaylı dersleri silip sohbetleri sahipsiz bırakamaz.
        chats = cursor.execute(
            """
            SELECT courses.thread_id, lessons.id AS lesson_id
            FROM courses JOIN modules ON modules.course_id = courses.id
            JOIN lessons ON lessons.module_id = modules.id
            WHERE courses.learner_id = %s
            """, (learner_id,),
        ).fetchall()
        routes = cursor.execute("SELECT thread_id FROM learning_paths WHERE learner_id = %s", (learner_id,)).fetchall()
        cursor.execute("DELETE FROM learners WHERE id = %s AND kind = 'visitor'", (learner_id,))
    return [row["thread_id"] for row in routes] + [row["thread_id"] for row in rows] + [
        design_thread_id(row["thread_id"], row["design_attempt"]) for row in rows if row["design_attempt"]
    ] + [
        chat_thread_id(row["thread_id"], row["lesson_id"]) for row in chats
    ]


def stale_visitor_ids(conn: Connection, older_than: timedelta = timedelta(days=VISITOR_TTL_DAYS)) -> list[int]:
    """Son görülmesi verilen süreden eski olan ziyaretçi kimliklerini döndürür.

    Temizleyici adayları seçtikten sonra her silmede yaş eşiğini satır kilidi
    altında yeniden uygular. Bu sırada dönen ziyaretçinin verisi korunur.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        older_than: Son görülmeden beri geçmiş olması gereken süre.

    Returns:
        Temizlemeye uygun ziyaretçi kimlikleri.

    """
    # Veritabanı saatini kullan ve sahibin kaydını seçim dışında tut.
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT id FROM learners
            WHERE kind = 'visitor' AND last_seen_at < statement_timestamp() - %s
            ORDER BY id
            """,
            (older_than,),
        ).fetchall()
    return [row["id"] for row in rows]


def create_learning_path(
    conn: Connection, learner_id: int, goal: str, thread_id: str, *, cipher: LearnerCipher | None = None,
) -> int:
    """Görüşme satırını açar ve ziyaretçi metnini SQL'e vermeden şifreler.

    Öğrenci satırı, silme işlemi bütün thread kimliklerini toplarken yeni
    bir rotanın araya girmesini önler.
    """
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cursor:
        kind = get_learner_kind(conn, learner_id, key_share=True)
        require_cipher(kind, learner_id, cipher, writing=True)
        row = cursor.execute(
            "INSERT INTO learning_paths (learner_id, title, goal, thread_id) VALUES (%s, %s, %s, %s) RETURNING id",
            (learner_id, _seal_text("Yeni rota", cipher, "learning_paths.title"),
             _seal_text(goal, cipher, "learning_paths.goal"), thread_id),
        ).fetchone()
        return row["id"]


def get_learning_paths(
    conn: Connection, learner_id: int, path_id: int | None = None, *, cipher: LearnerCipher | None = None,
) -> list[dict]:
    """Öğrenci rotalarını veya sahipliği denetlenmiş tek rotayı açar.

    Taslaklar checkpoint'te kalır. Bu sorgu yalnız onaylı rota gövdesini
    ve görüşmenin SQL üst bilgisini okur.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT learning_paths.*, learners.kind AS learner_kind
            FROM learning_paths JOIN learners ON learners.id = learning_paths.learner_id
            WHERE learner_id = %s AND (%s::numeric IS NULL OR learning_paths.id = %s)
            ORDER BY learning_paths.id DESC
            """,
            (learner_id, path_id, path_id),
        ).fetchall()
    if path_id is not None and not rows:
        raise LookupError("Öğrenme rotası bulunamadı.")
    for row in rows:
        require_cipher(row.pop("learner_kind"), learner_id, cipher, writing=False)
        if cipher:
            for field in ("title", "goal"):
                row[field] = cipher.open_text(row[field], f"learning_paths.{field}")
            if row["path"] is not None:
                row["path"] = cipher.open_json(row["path"], "learning_paths.path")
    return rows


def save_path_state(
    conn: Connection, learner_id: int, path_id: int, status: str, *,
    path: LearningPath | None = None, cipher: LearnerCipher | None = None,
) -> None:
    """Durumu günceller ve onayda rota gövdesiyle başlığını aynı yazıda kaydeder."""
    if status not in {"grilling", "proposal", "active", "done", "error"}:
        raise ValueError("Rota durumu geçersiz.")
    with conn.transaction():
        kind = get_learner_kind(conn, learner_id, key_share=True)
        require_cipher(kind, learner_id, cipher, writing=True)
        title = _seal_text(path.title, cipher, "learning_paths.title") if path is not None else None
        data = path.model_dump(mode="json") if path is not None else None
        if cipher and data is not None:
            data = cipher.seal_json(data, "learning_paths.path")
        updated = conn.execute(
            """
            UPDATE learning_paths SET status = %s, title = COALESCE(%s, title), path = COALESCE(%s, path),
                updated_at = clock_timestamp()
            WHERE learner_id = %s AND id = %s
            """,
            (status, title, Jsonb(data) if data is not None else None, learner_id, path_id),
        )
        if not updated.rowcount:
            raise LookupError("Öğrenme rotası bulunamadı.")


def path_course_states(conn: Connection, learner_id: int, path_id: int | None = None) -> dict[int, dict[int, dict]]:
    """Rota kurslarını ve derslerin tamamlanma durumunu tek sorguda toplar.

    Henüz dersi oluşmamış kurs da başlamış sayılır. Eksik progress satırı
    tamamlanma olarak sayılmaz. Sonuç rota ve aşama indeksine göre erişilir.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT courses.id, courses.path_id, courses.path_stage, courses.status,
                count(lessons.id) > 0 AND
                count(lessons.id) = count(*) FILTER (WHERE progress.status = 'completed') AS done
            FROM courses
            LEFT JOIN modules ON modules.course_id = courses.id
            LEFT JOIN lessons ON lessons.module_id = modules.id
            LEFT JOIN progress ON progress.lesson_id = lessons.id
            WHERE courses.learner_id = %s AND courses.path_id IS NOT NULL
                AND (%s::numeric IS NULL OR courses.path_id = %s)
            GROUP BY courses.id
            """,
            (learner_id, path_id, path_id),
        ).fetchall()
    links = {}
    for row in rows:
        links.setdefault(row["path_id"], {})[row["path_stage"]] = row
    return links
