"""Kurs ve olay verisini öğrenciye göre sınırlar.

Public site için erişim denetimi sınırı bu repository'dir. Özel işlemler
çağıranın learner_id değerini kullanır. Vitrin sorguları yalnız yayınlanan
sahip kurslarının açık alanlarını döndürür.
"""

import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from hashlib import sha256

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from dokuders.learners import BackgroundSummary
from dokuders.lessons.schemas import Block, Curriculum, ExerciseBlock, LessonContent, QuizBlock, public_view


logger = logging.getLogger(__name__)
_EVENT_KINDS = frozenset({
    "course_requested", "grilling_answer", "quiz_attempt", "exercise_feedback",
    "chat_question", "lesson_completed", "learner_correction", "background_imported",
})
_SECRET_KEY = re.compile(r"api[_-]?key|token|secret|passw|authorization|bearer|openrouter[_-]?key|credential", re.IGNORECASE)
_SECRET_VALUE = re.compile(r"sk-or-[A-Za-z0-9_-]{10,}|sk-[A-Za-z0-9_-]{20,}|Bearer\s+\S{10,}")
# Bu sabit olay kimliklerinin farklı transaction'larda ters sırayla commit edilmesini önler.
_EVENT_WRITE_LOCK = 0x444F4B01


@contextmanager
def _event_transaction(conn: Connection, learner_id: int) -> Iterator[None]:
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

    Yields:
        Yazı kilidi alınmış transaction kapsamı.

    Raises:
        LookupError: Öğrenci bulunamazsa.
    """
    # Normal bağlantıda transaction'ı çağırana bırak, autocommit'te kendimiz aç.
    if not conn.autocommit:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_EVENT_WRITE_LOCK,))
    with conn.transaction():
        if conn.autocommit:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_EVENT_WRITE_LOCK,))
        # Olay yazılırken öğrenci silinemez, son görülme zamanı güncellenebilir.
        if conn.execute("SELECT id FROM learners WHERE id = %s FOR KEY SHARE", (learner_id,)).fetchone() is None:
            raise LookupError("Öğrenci bulunamadı.")
        yield


def get_owner_id(conn: Connection) -> int:
    """Şemada oluşturulan sahip öğrencinin kimliğini döndürür."""
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute("SELECT id FROM learners WHERE kind = 'owner'").fetchone()
    if row is None:
        raise LookupError("Sahip öğrenci bulunamadı.")
    return row["id"]


def get_or_create_visitor(conn: Connection, session_token: str) -> int:
    """Oturumun ziyaretçisini açar veya son görülme zamanını yeniler.

    Tek sorguda eklemek veya güncellemek, aynı oturumun eşzamanlı
    isteklerinin aynı öğrenci kimliğini almasını sağlar.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        session_token: Tarayıcı için üretilmiş rastgele oturum anahtarı.

    Returns:
        Ziyaretçinin öğrenci kimliği.

    Raises:
        ValueError: Oturum anahtarı 32 karakterden kısaysa.
        LookupError: Oturum özeti bir ziyaretçi satırına bağlı değilse.
    """
    # Saklamadan önce anahtarı doğrula ve yalnız SHA-256 özetini gönder.
    if not isinstance(session_token, str) or len(session_token) < 32:
        raise ValueError("Oturum anahtarı en az 32 karakter olmalı.")
    session_hash = sha256(session_token.encode()).hexdigest()
    # shortcut: Ziyaretçi oluşturma sıklığı burada sınırlanmıyor, sınırı F14'te ekle.
    # Çakışmada aynı satırı kullan ve etkinlik zamanını yenile.
    with conn.cursor(row_factory=dict_row) as cursor:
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
    conn: Connection, learner_id: int, kind: str, payload: dict | None, *, course_id: int | None = None, lesson_id: int | None = None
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

    Returns:
        Eklenen olayın kimliği.

    Raises:
        ValueError: Olay türü tanımsızsa, gizli bilgi anahtarı varsa veya ders belirtilen kursa ait değilse.
        LookupError: Öğrenci yoksa ya da referans verilen kurs veya ders ona ait değilse.
    """
    # Veritabanına gitmeden önce bilinmeyen türe açık bir hata ver.
    if not isinstance(kind, str) or kind not in _EVENT_KINDS:
        raise ValueError(f"Bilinmeyen öğrenme olayı: {kind}")
    sanitized_payload = _sanitize_event_payload(payload)

    # Kilidi ve yazıyı autocommit bağlantıda da aynı transaction'da tut.
    with _event_transaction(conn, learner_id), conn.cursor(row_factory=dict_row) as cursor:
        # Dersin kursu zaten doğrulanmışsa aynı satırı tekrar sorgulama.
        lesson_course_id = None
        if lesson_id is not None:
            lesson_course_id = _owned_lesson(conn, learner_id, lesson_id, lock=True)["course_id"]
        if course_id is not None:
            if lesson_course_id is None:
                _owned_course(conn, learner_id, course_id, lock=True)
            elif course_id != lesson_course_id:
                raise ValueError("Ders belirtilen kursa ait değil.")
        row = cursor.execute(
            """
            INSERT INTO learning_events (learner_id, kind, payload, course_id, lesson_id)
            VALUES (%s, %s, %s, %s, %s) RETURNING id
            """,
            (learner_id, kind, Jsonb(sanitized_payload), course_id, lesson_id),
        ).fetchone()
    return row["id"]


def events_since(conn: Connection, learner_id: int, after_id: int, limit: int = 500) -> list[dict]:
    """Verilen kimlikten sonraki olayları kimlik sırasıyla ve sınırlı sayıda döndürür."""
    with conn.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            "SELECT * FROM learning_events WHERE learner_id = %s AND id > %s ORDER BY id LIMIT %s",
            (learner_id, after_id, limit),
        ).fetchall()


def record_background_import(conn: Connection, learner_id: int, summary: BackgroundSummary) -> int:
    """Ham özgeçmiş yerine yalnız yapılandırılmış öğrenci beyanını günlüğe ekler."""
    return log_event(conn, learner_id, "background_imported", summary.model_dump(mode="json"))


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
            "SELECT * FROM courses WHERE id = %s AND learner_id = %s" + (" FOR UPDATE" if lock else ""),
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
            SELECT courses.id AS course_id, lessons.content
            FROM courses JOIN modules ON modules.course_id = courses.id
            JOIN lessons ON lessons.module_id = modules.id
            WHERE courses.learner_id = %s AND lessons.id = %s
            """ + (" FOR UPDATE OF courses, lessons" if lock else ""),
            (learner_id, lesson_id),
        ).fetchone()
    if row is None:
        raise LookupError(f"Ders bulunamadı: {lesson_id}")
    return row


def record_grilling_answer(conn: Connection, learner_id: int, course_id: int, question: str, answer: str) -> int:
    """Grilling sorusunu ve öğrencinin cevabını kursa bağlı bir olay olarak kaydeder."""
    return log_event(conn, learner_id, "grilling_answer", {"question": question, "answer": answer}, course_id=course_id)


def record_chat_question(conn: Connection, learner_id: int, lesson_id: int, question: str) -> int:
    """Öğrencinin sohbet sorusunu dersine ve kursuna bağlı bir olay olarak kaydeder.

    Kurs bağlantısı dersten çözülür ki aynı soru kurs dökümünde de bulunabilsin.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: Sorunun sorulduğu dersin kimliği.
        question: Öğrencinin sorduğu soru.

    Returns:
        Eklenen olayın kimliği.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
    """
    # Kursu çözmeden önce diğer olay yazılarıyla aynı kilit sırasını kullan.
    with _event_transaction(conn, learner_id):
        course_id = _owned_lesson(conn, learner_id, lesson_id, lock=True)["course_id"]
        return log_event(conn, learner_id, "chat_question", {"question": question}, course_id=course_id, lesson_id=lesson_id)


def create_course(
    conn: Connection,
    learner_id: int,
    *,
    title: str,
    goal: str,
    source_slug: str,
    thread_id: str,
    embedding_model: str,
    llm_model: str | None = None,
    level: str | None = None,
) -> int:
    """Kaynak kataloğundaki slug ile bir kurs açar ve kurs kimliğini döndürür.

    Katalog kimliği kaynak bağlantısını, embedding modeli de sonraki
    aramaların doğru koleksiyona gitmesini sağlar.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        title: Kursun başlığı.
        goal: Öğrencinin kendi sözleriyle hedefi.
        source_slug: Kayıtlı doküman kaynağının slug değeri.
        thread_id: Kurs ajanının LangGraph thread kimliği.
        embedding_model: Kursun arayacağı koleksiyonun embedding modeli.
        llm_model: Öğrencinin kurs için seçtiği LLM modeli.
        level: Öğrencinin biliniyorsa seviyesi.

    Returns:
        Oluşturulan kursun kimliği.

    Raises:
        ValueError: Kaynak slug değeri katalogda yoksa.
        LookupError: Öğrenci bulunamazsa.
    """
    with _event_transaction(conn, learner_id):
        # Kaynağı aynı sorguda çözerek yalnız var olan kaynağa kurs bağla.
        with conn.cursor(row_factory=dict_row) as cursor:
            row = cursor.execute(
                """
                INSERT INTO courses (learner_id, title, goal, source_id, thread_id, embedding_model, llm_model, level, updated_at)
                SELECT %s, %s, %s, id, %s, %s, %s, %s, clock_timestamp() FROM sources WHERE slug = %s
                RETURNING id
                """,
                (learner_id, title, goal, thread_id, embedding_model, llm_model, level, source_slug),
            ).fetchone()

        # Kaynak bulunmadığında INSERT hiçbir satır oluşturmaz.
        if row is None:
            raise ValueError(f"Bilinmeyen kaynak: {source_slug}")
        # Kurs isteğini kurs kaydıyla birlikte sakla.
        log_event(conn, learner_id, "course_requested", {"goal": goal, "level": level, "source_slug": source_slug}, course_id=row["id"])
    return row["id"]


def save_curriculum(conn: Connection, learner_id: int, course_id: int, curriculum: Curriculum) -> None:
    """Kursun onay öncesi müfredatını ve sözlüğünü değiştirir.

    Kurs satırını kilitlemek, eski taslak silinirken onayın araya girmesini
    ve öğrenci verilerinin silinmesini önler.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        course_id: Taslağı güncellenecek kursun kimliği.
        curriculum: Öğrenme sırasındaki modüller, dersler ve sözlük.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValueError: Kurs öğrenciye açılmışsa.
    """
    # Müfredat değişikliğini ve onayı aynı kurs satırı üzerinde sırala.
    with (conn.transaction() if conn.autocommit else nullcontext()), conn.cursor(row_factory=dict_row) as cursor:
        course = _owned_course(conn, learner_id, course_id, lock=True)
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
                (course_id, position, module.title, module.summary, module.page_urls),
            ).fetchone()
            cursor.executemany(
                "INSERT INTO lessons (module_id, position, title, objective) VALUES (%s, %s, %s, %s)",
                (
                    (row["id"], lesson_position, lesson.title, lesson.objective)
                    for lesson_position, lesson in enumerate(module.lessons, start=1)
                ),
            )
        cursor.executemany(
            "INSERT INTO glossary (course_id, term, explanation, source_url) VALUES (%s, %s, %s, %s)",
            ((course_id, entry.term, entry.explanation, entry.source_url) for entry in curriculum.glossary),
        )

        # Bütün taslak yazılınca yeniden öğrenci onayına aç.
        cursor.execute(
            "UPDATE courses SET status = 'awaiting_approval', updated_at = clock_timestamp() WHERE id = %s",
            (course_id,),
        )


def approve_course(conn: Connection, learner_id: int, course_id: int) -> None:
    """Kursu etkinleştirir ve derslerin ilk ilerleme kayıtlarını açar.

    Tekrar onay geldiğinde var olan ilerlemeyi korumak, aynı isteğin
    yeniden işlenmesiyle öğrenci durumunun sıfırlanmasını önler.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        course_id: Onaylanacak kursun kimliği.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValueError: Kursun durumu onay bekleyen ya da etkin değilse.
    """
    # Durumu müfredat yazılarıyla aynı kurs kilidi altında denetle.
    with (conn.transaction() if conn.autocommit else nullcontext()):
        course = _owned_course(conn, learner_id, course_id, lock=True)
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
    conn: Connection, learner_id: int, lesson_id: int, content: LessonContent, adaptation_note: str | None = None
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

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValueError: Derse ait quiz denemesi veya alıştırma cevabı varsa.
    """
    # Müfredat işlemleriyle aynı kilit sırasını koru, sonra yanıt yazılarını bekle.
    with (conn.transaction() if conn.autocommit else nullcontext()):
        course_id = _owned_lesson(conn, learner_id, lesson_id, lock=True)["course_id"]
        # Yanıtlar blok indeksine bağlıdır. Denetimi ders kilidini aldıktan sonra yap.
        updated = conn.execute(
            """
            UPDATE lessons SET content = %s, status = 'ready', adaptation_note = %s, generated_at = clock_timestamp()
            WHERE id = %s
              AND NOT EXISTS (SELECT 1 FROM quiz_attempts WHERE lesson_id = lessons.id)
              AND NOT EXISTS (SELECT 1 FROM exercise_submissions WHERE lesson_id = lessons.id)
            """,
            (Jsonb(content.model_dump(mode="json")), adaptation_note, lesson_id),
        )
        if updated.rowcount == 0:
            raise ValueError("Quiz denemesi veya alıştırma cevabı olan dersin içeriği değiştirilemez.")
        _touch_course(conn, course_id)


def set_lesson_status(conn: Connection, learner_id: int, lesson_id: int, status: str) -> None:
    """Dersin üretim durumunu ve bağlı kursun güncelleme zamanını değiştirir.

    Üretim başarısız olsa da durumun kaydedilebilmesi için bu işlem
    ders içeriğinden bağımsızdır.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: Güncellenecek dersin kimliği.
        status: Yeni üretim durumu.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        psycopg.errors.CheckViolation: Üretim durumu şemada tanımlı değilse.
    """
    # Onay ve müfredat işlemleriyle aynı kilit sırasını kullan.
    with (conn.transaction() if conn.autocommit else nullcontext()):
        course_id = _owned_lesson(conn, learner_id, lesson_id, lock=True)["course_id"]
        _touch_course(conn, course_id)
        # Üretim durumunu ders içeriğine dokunmadan yaz.
        conn.execute("UPDATE lessons SET status = %s WHERE id = %s", (status, lesson_id))


def _read_lesson_content(data: dict) -> LessonContent:
    """Eski dersleri eksik kavram alanlarıyla birlikte doğrular.

    F06'nın ilk sürümü kavram eşlemesi kaydetmiyordu. Aynı bloklar
    okunabilir ve cevaplanabilir, ancak terim kanıtı üretilmez.

    Args:
        data: PostgreSQL'de saklanan ders JSON değeri.

    Returns:
        Doğrulanmış ders içeriği.

    Raises:
        ValidationError: Saklanmış içerik ders şemasına uymuyorsa.
    """
    # shortcut: Eski bloklar hakimiyet sinyali üretmez, terimler ancak kaynaklı eşleme yapılınca eklenebilir.
    if isinstance(data, dict) and isinstance(data.get("blocks"), list):
        blocks = [
            {"concepts": [], **block}
            if isinstance(block, dict) and block.get("type") in ("quiz", "exercise") else block
            for block in data["blocks"]
        ]
        return LessonContent.model_validate({**data, "blocks": blocks}, context={"legacy_concepts": True})
    return LessonContent.model_validate(data)


def get_lesson_content(conn: Connection, learner_id: int, lesson_id: int) -> LessonContent | None:
    """Saklanmış ders içeriğini tekrar doğrulayarak döndürür.

    Veritabanındaki JSON, mevcut blok sözleşmesiyle uyumluysa ders olarak
    kullanılabilir.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: Okunacak dersin kimliği.

    Returns:
        Doğrulanmış içerik veya içerik yoksa None.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValidationError: Saklanmış içerik ders şemasına uymuyorsa.
    """
    # Yalnız istenen dersin içeriğini oku.
    row = _owned_lesson(conn, learner_id, lesson_id)
    # İçeriği üretilmemiş dersin JSON alanı boş kalır.
    return None if row["content"] is None else _read_lesson_content(row["content"])


def _lesson_block(content: dict | None, block_index: int) -> Block:
    """Kilitli dersten kayıt sırasında kullanılacak bloğu doğrulayarak döndürür.

    Yanıt yazılırken dersin içeriğinin değişmesini engeller. Quiz için
    aynı kilit deneme numaralarının da sırayla verilmesini sağlar.

    Args:
        content: Kilitli dersin veritabanında saklanan içeriği.
        block_index: Bloğun sıfırdan başlayan indeksi.

    Returns:
        Doğrulanmış ders bloğu.

    Raises:
        ValueError: İçerik yoksa, geçersizse veya indeks aralık dışındaysa.
    """
    if content is None:
        raise ValueError("Ders içeriği bulunamadı.")

    # Negatif indeksin Python'da listenin sonuna erişmesini engelle.
    blocks = _read_lesson_content(content).blocks
    if type(block_index) is not int or not 0 <= block_index < len(blocks):
        raise ValueError("Blok indeksi dersin aralığında olmalı.")
    return blocks[block_index]


def record_quiz_attempt(conn: Connection, learner_id: int, lesson_id: int, block_index: int, chosen_option: int) -> dict:
    """Quiz cevabını değerlendirir ve sıradaki denemeyi kaydeder.

    Doğruluk dersin cevap anahtarından hesaplanır. Ders kilidi iki isteğin
    aynı deneme numarasını almasını önler.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: Quiz içeren dersin kimliği.
        block_index: Quiz bloğunun sıfırdan başlayan indeksi.
        chosen_option: Seçilen seçeneğin sıfırdan başlayan indeksi.

    Returns:
        Doğruluk, deneme numarası ve seçilen seçeneğin açıklaması. Doğru
        seçeneğin indeksi yalnız başarılı denemeye eklenir.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValueError: Ders içeriği, quiz bloğu veya seçenek indeksi geçersizse.
    """
    with _event_transaction(conn, learner_id):
        lesson = _owned_lesson(conn, learner_id, lesson_id, lock=True)
        # Blok ve seçenek aralığını denetle, doğruluğu kayıtlı cevaptan hesapla.
        block = _lesson_block(lesson["content"], block_index)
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
                RETURNING attempt_no
                """,
                (lesson_id, block_index, chosen_option, is_correct, lesson_id, block_index),
            ).fetchone()

        # Seçilen yanlış şık da dahil olmak üzere denemeyi öğrenci günlüğüne ekle.
        log_event(conn, learner_id, "quiz_attempt", {
            "block_index": block_index, "question": block.question, "chosen_option": chosen_option,
            "chosen_text": block.options[chosen_option].text, "is_correct": is_correct,
            "attempt_no": row["attempt_no"], "concepts": block.concepts,
        }, course_id=lesson["course_id"], lesson_id=lesson_id)

    # Yalnız seçilen seçeneğin açıklamasını ve doğruysa cevap indeksini ver.
    result = {
        "is_correct": is_correct,
        "attempt_no": row["attempt_no"],
        "explanation": block.options[chosen_option].explanation,
    }
    if is_correct:
        result["correct_option"] = block.correct_option
    return result


def add_exercise_submission(conn: Connection, learner_id: int, lesson_id: int, block_index: int, answer: str) -> int:
    """Alıştırma cevabını değerlendirme öncesinde kaydeder.

    Blok türü doğrulanır ki quiz veya anlatım bloklarına açık uçlu cevap
    bağlanmasın ve değerlendirici yalnız alıştırma cevaplarını alsın.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: Alıştırma içeren dersin kimliği.
        block_index: Alıştırma bloğunun sıfırdan başlayan indeksi.
        answer: Öğrencinin açık uçlu cevabı.

    Returns:
        Kaydedilen cevabın kimliği.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        ValueError: Belirtilen blok geçerli bir alıştırma değilse.
    """
    with (conn.transaction() if conn.autocommit else nullcontext()), conn.cursor(row_factory=dict_row) as cursor:
        # Ders içeriği kilitliyken bloğun alıştırma olduğunu doğrula.
        lesson = _owned_lesson(conn, learner_id, lesson_id, lock=True)
        if not isinstance(_lesson_block(lesson["content"], block_index), ExerciseBlock):
            raise ValueError("Belirtilen blok bir alıştırma olmalı.")

        # Değerlendirme alanları daha sonra doldurulmak üzere boş bırakılır.
        row = cursor.execute(
            """
            INSERT INTO exercise_submissions (lesson_id, block_index, answer)
            VALUES (%s, %s, %s) RETURNING id
            """,
            (lesson_id, block_index, answer),
        ).fetchone()
        return row["id"]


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


def save_exercise_feedback(conn: Connection, learner_id: int, submission_id: int, verdict: str, feedback: str) -> None:
    """Alıştırmanın değerlendirme sonucunu, geri bildirimini ve zamanını kaydeder.

    Sonuç var olan cevaba eklenir. Bu sayede değerlendirme tamamlanmadan da
    öğrenci cevabı saklanabilir.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        submission_id: Değerlendirilen cevabın kimliği.
        verdict: Değerlendiricinin sonucu.
        feedback: Öğrenciye yönelik geri bildirim.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        psycopg.errors.CheckViolation: Sonuç şemada tanımlı değilse.
    """
    with _event_transaction(conn, learner_id):
        # Olay kilidinden sonra kursu kilitle ve etkinlik zamanını güncelle.
        _touch_submission_course(conn, learner_id, submission_id)
        # Blok etiketlerini mevcut cevabın bağlı olduğu ders içeriğinden oku.
        with conn.cursor(row_factory=dict_row) as cursor:
            row = cursor.execute(
                """
                UPDATE exercise_submissions SET verdict = %s, feedback = %s, evaluated_at = clock_timestamp()
                FROM lessons JOIN modules ON modules.id = lessons.module_id
                WHERE exercise_submissions.id = %s AND lessons.id = exercise_submissions.lesson_id
                RETURNING lesson_id, block_index, modules.course_id, lessons.content
                """,
                (verdict, feedback, submission_id),
            ).fetchone()
        if row is None:
            raise LookupError(f"Alıştırma cevabı bulunamadı: {submission_id}")
        block = _read_lesson_content(row["content"]).blocks[row["block_index"]]
        if not isinstance(block, ExerciseBlock):
            raise ValueError("Belirtilen blok bir alıştırma olmalı.")

        # Değerlendirme ve ona dayanan olay birlikte commit edilir.
        log_event(conn, learner_id, "exercise_feedback", {
            "block_index": row["block_index"], "verdict": verdict, "concepts": block.concepts, "submission_id": submission_id,
        }, course_id=row["course_id"], lesson_id=row["lesson_id"])


def set_progress(conn: Connection, learner_id: int, lesson_id: int, status: str) -> None:
    """Öğrencinin ders durumunu ve ilgili zamanları ekler veya günceller.

    İlk başlangıç, sonraki durum geçişlerinde de saklanır. Tamamlanma
    zamanı tamamlanma durumu yazıldığında kaydedilir, diğer durumlarda
    temizlenir. Her değişiklik kursa yansıtılır.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        lesson_id: İlerlemesi güncellenecek dersin kimliği.
        status: Öğrencinin yeni ders durumu.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
        psycopg.errors.CheckViolation: İlerleme durumu şemada tanımlı değilse.
    """
    with _event_transaction(conn, learner_id):
        # Onayla aynı sırada önce kursu kilitle ve zamanını güncelle.
        course_id = _owned_lesson(conn, learner_id, lesson_id, lock=True)["course_id"]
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
            log_event(conn, learner_id, "lesson_completed", {}, course_id=course_id, lesson_id=lesson_id)


def get_course_tree(conn: Connection, learner_id: int, course_id: int) -> dict:
    """Kurs satırını, sıralı müfredatı, ilerleme durumlarını ve sözlüğü döndürür.

    Özet görünümü ders içeriğinden ayrı okumak, kurs ağacının büyük JSON
    alanlarını taşımadan kullanılmasını sağlar.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        learner_id: Verinin ait olduğu öğrencinin kimliği.
        course_id: Okunacak kursun kimliği.

    Returns:
        Kurs alanları, modül ve ders listeleri, sözlük.

    Raises:
        LookupError: İstenen kayıt öğrenciye ait değilse veya bulunamazsa.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        # Kursun üst bilgilerini öğrenciye göre sınırla.
        course = _owned_course(conn, learner_id, course_id)

        # Onaysız dersleri de göster. Modül ve dersleri aynı sorguda okuyarak
        # eşzamanlı taslak değişikliğinde iki farklı müfredat sürümünü karıştırma.
        modules = cursor.execute(
            """
            SELECT modules.*, COALESCE(
                jsonb_agg(jsonb_build_object(
                    'id', lessons.id,
                    'title', lessons.title,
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
    return {**course, "modules": modules, "glossary": glossary}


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
    # Önce kursu çağırana göre doğrula, ardından vitrin yetkisini denetle.
    with (conn.transaction() if conn.autocommit else nullcontext()):
        _owned_course(conn, learner_id, course_id, lock=True)
        if learner_id != get_owner_id(conn):
            raise ValueError("Vitrine yalnız sahip kursları eklenebilir.")
        conn.execute("UPDATE courses SET is_showcase = %s WHERE id = %s", (flag, course_id))


def list_showcase_courses(conn: Connection) -> list[dict]:
    """Sahibin vitrin kurslarının başlıklarını, hedeflerini ve ders ağacını döndürür.

    Sahibin yazdığı kurs hedefi (`goal`) olduğu gibi yayımlanır. Vitrine hangi
    içeriğin gireceğine sahip karar verir (F12 kalite kontrolü).
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            """
            SELECT courses.id, courses.title, courses.goal, ARRAY(
                SELECT jsonb_build_object('title', modules.title, 'lessons', ARRAY(
                    SELECT jsonb_build_object('id', lessons.id, 'title', lessons.title)
                    FROM lessons WHERE lessons.module_id = modules.id
                    ORDER BY lessons.position
                ))
                FROM modules WHERE modules.course_id = courses.id
                ORDER BY modules.position
            ) AS modules
            FROM courses JOIN learners ON learners.id = courses.learner_id
            WHERE courses.is_showcase AND learners.kind = 'owner'
            ORDER BY courses.id
            """
        ).fetchall()


def get_showcase_lesson(conn: Connection, lesson_id: int) -> dict:
    """Hazır bir vitrin dersini açık içerik görünümüne dönüştürür.

    Yalnız içerik alanı okunur, böylece uyarlama notu ve öğrenciye ait
    ilerleme verileri açık görünüme girmez.
    Açık alanda kalan, sahibin yazdığı ders metni olduğu gibi yayımlanır.
    Vitrine hangi içeriğin gireceğine sahip karar verir (F12 kalite kontrolü).

    Args:
        conn: Açık PostgreSQL bağlantısı.
        lesson_id: Herkese açık dersin kimliği.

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
            """,
            (lesson_id,),
        ).fetchone()
    if row is None:
        raise LookupError(f"Vitrin dersi bulunamadı: {lesson_id}")
    return public_view(_read_lesson_content(row["content"]))


def delete_learner(conn: Connection, learner_id: int) -> list[str]:
    """Ziyaretçiyi ve PostgreSQL'deki bağlı kayıtlarını silip kurs thread kimliklerini döndürür.

    Olay yazısı ve model yenilemesi öğrenci satırını koruduğu için cascade
    bu yazılar tamamlanana kadar bekler. Çağıran commit sonrası Store modelini
    ve döndürülen thread kimliklerine ait checkpoint kayıtlarını siler.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Silinecek ziyaretçinin kimliği.

    Returns:
        Silinen kursların checkpoint temizliği için gereken thread kimlikleri.

    Raises:
        LookupError: Öğrenci bulunamazsa.
        ValueError: Silinmek istenen öğrenci sitenin sahibiyse.
    """
    with (conn.transaction() if conn.autocommit else nullcontext()), conn.cursor(row_factory=dict_row) as cursor:
        # Kursları toplamadan önce öğrenciyi kilitle ki araya yeni bir kurs eklenemesin.
        learner = cursor.execute(
            "SELECT id FROM learners WHERE id = %s AND kind = 'visitor' FOR UPDATE", (learner_id,)
        ).fetchone()
        if learner is None:
            if learner_id == get_owner_id(conn):
                raise ValueError("Sahip öğrenci silinemez.")
            raise LookupError("Öğrenci bulunamadı.")
        rows = cursor.execute("SELECT thread_id FROM courses WHERE learner_id = %s", (learner_id,)).fetchall()
        cursor.execute("DELETE FROM learners WHERE id = %s AND kind = 'visitor'", (learner_id,))
    return [row["thread_id"] for row in rows]


def stale_visitor_ids(conn: Connection, older_than: timedelta) -> list[int]:
    """Son görülmesi verilen süreden eski olan ziyaretçi kimliklerini döndürür.

    F14 temizliği her veritabanı silmesini commit ettikten sonra aynı
    öğrencinin Store kaydını ve kurs checkpoint kayıtlarını siler.
    Örnekte bağlantı autocommit kullanır.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        older_than: Son görülmeden beri geçmiş olması gereken süre.

    Returns:
        Temizlemeye uygun ziyaretçi kimlikleri.

    Example:
        for learner_id in stale_visitor_ids(conn, timedelta(days=30)):
            thread_ids = delete_learner(conn, learner_id)
            delete_learner_memory(store, learner_id)
            delete_learner_threads(checkpointer, thread_ids)
    """
    # shortcut: Listelemeden sonra ziyaretçi dönebilir, F14 temizliği silerken yaş eşiğini yeniden denetlemeli.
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
