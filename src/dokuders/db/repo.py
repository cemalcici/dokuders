"""Kurs verisini psycopg ile okur ve çağıranın transaction'ı içinde yazar."""

from collections.abc import Iterator
from contextlib import contextmanager

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from dokuders.lessons.schemas import Block, Curriculum, ExerciseBlock, LessonContent, QuizBlock


_EVENT_KINDS = frozenset({
    "course_requested", "grilling_answer", "quiz_attempt", "exercise_feedback",
    "chat_question", "lesson_completed", "learner_correction",
})
# Bu sabit olay kimliklerinin farklı transaction'larda ters sırayla commit edilmesini önler.
_EVENT_WRITE_LOCK = 0x444F4B01


@contextmanager
def _event_transaction(conn: Connection) -> Iterator[None]:
    """Olay yazısını sıralar, ilişkili değişikliklerin birlikte kalmasını sağlar.

    Olay yazan her işlev önce global olay kilidini, sonra satır kilitlerini
    alır. Çağıranlar bu işlevlere kurs veya ders satırı kilidi tutarken
    girmemeli. Olaylar kimlik sırasıyla commit edilmeli, yoksa watermark
    bir olayı atlayabilir. Tek kullanıcıda yazıları sıraya almanın maliyeti azdır.

    Normal bağlantıda ilk sorgu çağıranın transaction'ını açar. Savepoint
    bir hata halinde bu işlemi geri alır, dış transaction çağıranda kalır.

    Args:
        conn: Açık PostgreSQL bağlantısı.

    Yields:
        Yazı kilidi alınmış transaction kapsamı.
    """
    # Normal bağlantıda transaction'ı çağırana bırak, autocommit'te kendimiz aç.
    if not conn.autocommit:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_EVENT_WRITE_LOCK,))
    with conn.transaction():
        if conn.autocommit:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_EVENT_WRITE_LOCK,))
        yield


def log_event(
    conn: Connection, kind: str, payload: dict, *, course_id: int | None = None, lesson_id: int | None = None
) -> int:
    """Öğrenme günlüğüne değiştirilemez bir olay ekler.

    Olay yazan her işlev global olay kilidini satır kilitlerinden önce alır.
    Çağıranlar kurs veya ders satırı kilidi tutarken olay yazan işlevleri
    çağırmamalı. Olaylar kimlik sırasıyla commit edilmeli, yoksa watermark
    bir olayı atlayabilir. Tek kullanıcıda yazıları sıraya almanın maliyeti azdır.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        kind: Olayın türü.
        payload: Olayın JSON olarak saklanan içeriği.
        course_id: Varsa olayın ait olduğu kursun kimliği.
        lesson_id: Varsa olayın ait olduğu dersin kimliği.

    Returns:
        Eklenen olayın kimliği.

    Raises:
        ValueError: Olay türü tanımlı değilse.
        psycopg.errors.ForeignKeyViolation: Verilen kurs veya ders yoksa
            ertelenen yabancı anahtar denetimi çağıranın COMMIT'inde hata verir.
            Autocommit'te işlev kendi transaction'ını commit edebilir.
    """
    # Veritabanına gitmeden önce bilinmeyen türe açık bir hata ver.
    if not isinstance(kind, str) or kind not in _EVENT_KINDS:
        raise ValueError(f"Bilinmeyen öğrenme olayı: {kind}")

    # Kilidi ve yazıyı autocommit bağlantıda da aynı transaction'da tut.
    with _event_transaction(conn), conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """
            INSERT INTO learning_events (kind, payload, course_id, lesson_id)
            VALUES (%s, %s, %s, %s) RETURNING id
            """,
            (kind, Jsonb(payload), course_id, lesson_id),
        ).fetchone()
    return row["id"]


def events_since(conn: Connection, after_id: int, limit: int = 500) -> list[dict]:
    """Verilen kimlikten sonraki olayları kimlik sırasıyla ve sınırlı sayıda döndürür."""
    with conn.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            "SELECT * FROM learning_events WHERE id > %s ORDER BY id LIMIT %s", (after_id, limit)
        ).fetchall()


def _lesson_course_id(conn: Connection, lesson_id: int) -> int:
    """Dersin modülünden kursu çözer ve kursun silinmesini transaction bitimine dek engeller.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        lesson_id: Kursu bulunacak dersin kimliği.

    Returns:
        Bağlı kursun kimliği.

    Raises:
        ValueError: Ders bulunamazsa.
    """
    # Quiz ve içerik yazıları kurs kilidini ders kilidinden önce alır.
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """
            SELECT courses.id FROM lessons
            JOIN modules ON modules.id = lessons.module_id
            JOIN courses ON courses.id = modules.course_id
            WHERE lessons.id = %s FOR KEY SHARE OF courses
            """,
            (lesson_id,),
        ).fetchone()
    if row is None:
        raise ValueError(f"Ders bulunamadı: {lesson_id}")
    return row["id"]


def record_grilling_answer(conn: Connection, course_id: int, question: str, answer: str) -> int:
    """Grilling sorusunu ve öğrencinin cevabını kursa bağlı bir olay olarak kaydeder."""
    return log_event(conn, "grilling_answer", {"question": question, "answer": answer}, course_id=course_id)


def record_chat_question(conn: Connection, lesson_id: int, question: str) -> int:
    """Öğrencinin sohbet sorusunu dersine ve kursuna bağlı bir olay olarak kaydeder.

    Kurs bağlantısı dersten çözülür ki aynı soru kurs dökümünde de bulunabilsin.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        lesson_id: Sorunun sorulduğu dersin kimliği.
        question: Öğrencinin sorduğu soru.

    Returns:
        Eklenen olayın kimliği.

    Raises:
        ValueError: Ders bulunamazsa.
    """
    # Kursu çözmeden önce diğer olay yazılarıyla aynı kilit sırasını kullan.
    with _event_transaction(conn):
        course_id = _lesson_course_id(conn, lesson_id)
        return log_event(conn, "chat_question", {"question": question}, course_id=course_id, lesson_id=lesson_id)


def create_course(
    conn: Connection,
    *,
    title: str,
    goal: str,
    source_slug: str,
    thread_id: str,
    embedding_model: str,
    level: str | None = None,
) -> int:
    """Kaynak kataloğundaki slug ile bir kurs açar ve kurs kimliğini döndürür.

    Katalog kimliği kaynak bağlantısını, embedding modeli de sonraki
    aramaların doğru koleksiyona gitmesini sağlar.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        title: Kursun başlığı.
        goal: Öğrencinin kendi sözleriyle hedefi.
        source_slug: Kayıtlı doküman kaynağının slug değeri.
        thread_id: Kurs ajanının LangGraph thread kimliği.
        embedding_model: Kursun arayacağı koleksiyonun embedding modeli.
        level: Öğrencinin biliniyorsa seviyesi.

    Returns:
        Oluşturulan kursun kimliği.

    Raises:
        ValueError: Kaynak slug değeri katalogda yoksa.
    """
    with _event_transaction(conn):
        # Kaynağı aynı sorguda çözerek yalnız var olan kaynağa kurs bağla.
        with conn.cursor(row_factory=dict_row) as cursor:
            row = cursor.execute(
                """
                INSERT INTO courses (title, goal, source_id, thread_id, embedding_model, level, updated_at)
                SELECT %s, %s, id, %s, %s, %s, clock_timestamp() FROM sources WHERE slug = %s
                RETURNING id
                """,
                (title, goal, thread_id, embedding_model, level, source_slug),
            ).fetchone()

        # Kaynak bulunmadığında INSERT hiçbir satır oluşturmaz.
        if row is None:
            raise ValueError(f"Bilinmeyen kaynak: {source_slug}")
        # Kurs isteğini kurs kaydıyla birlikte sakla.
        log_event(conn, "course_requested", {"goal": goal, "level": level, "source_slug": source_slug}, course_id=row["id"])
    return row["id"]


def save_curriculum(conn: Connection, course_id: int, curriculum: Curriculum) -> None:
    """Kursun onay öncesi müfredatını ve sözlüğünü değiştirir.

    Kurs satırını kilitlemek, eski taslak silinirken onayın araya girmesini
    ve öğrenci verilerinin silinmesini önler.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        course_id: Taslağı güncellenecek kursun kimliği.
        curriculum: Öğrenme sırasındaki modüller, dersler ve sözlük.

    Raises:
        ValueError: Kurs yoksa veya öğrenciye açılmışsa.
    """
    # Müfredat değişikliğini ve onayı aynı kurs satırı üzerinde sırala.
    with conn.cursor(row_factory=dict_row) as cursor:
        course = cursor.execute(
            "SELECT status FROM courses WHERE id = %s FOR UPDATE", (course_id,)
        ).fetchone()
        if course is None or course["status"] in ("active", "completed"):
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


def approve_course(conn: Connection, course_id: int) -> None:
    """Kursu etkinleştirir ve derslerin ilk ilerleme kayıtlarını açar.

    Tekrar onay geldiğinde var olan ilerlemeyi korumak, aynı isteğin
    yeniden işlenmesiyle öğrenci durumunun sıfırlanmasını önler.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        course_id: Onaylanacak kursun kimliği.

    Raises:
        ValueError: Kurs bulunamazsa veya durumu onay bekleyen ya da etkin değilse.
    """
    # Durumu müfredat yazılarıyla aynı kurs kilidi altında denetle.
    with conn.cursor(row_factory=dict_row) as cursor:
        course = cursor.execute(
            "SELECT status FROM courses WHERE id = %s FOR UPDATE", (course_id,)
        ).fetchone()
    if course is None or course["status"] not in ("awaiting_approval", "active"):
        raise ValueError("Kurs bulunamadı veya onaya uygun durumda değil.")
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


def _touch_lesson_course(conn: Connection, lesson_id: int) -> None:
    """Ders durumunu yazmadan önce kursun zamanını günceller ve satırını kilitler."""
    conn.execute(
        """
        UPDATE courses SET updated_at = clock_timestamp()
        FROM modules JOIN lessons ON lessons.module_id = modules.id
        WHERE courses.id = modules.course_id AND lessons.id = %s
        """,
        (lesson_id,),
    )


def save_lesson_content(
    conn: Connection, lesson_id: int, content: LessonContent, adaptation_note: str | None = None
) -> None:
    """Doğrulanmış içeriği dersin üretim bilgileriyle birlikte kaydeder.

    İçerik, üretim zamanı ve hazır durumu birlikte yazılır. Böylece hazır
    görünen dersin içeriği aynı transaction içinde kullanılabilir olur.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        lesson_id: İçeriğin yazılacağı dersin kimliği.
        content: Doğrulanmış ders blokları.
        adaptation_note: Önceki sonuçların dersi nasıl değiştirdiği.

    Raises:
        ValueError: Derse ait quiz denemesi veya alıştırma cevabı varsa.
    """
    conn.execute(
        """
        SELECT courses.id FROM courses
        JOIN modules ON modules.course_id = courses.id
        JOIN lessons ON lessons.module_id = modules.id
        WHERE lessons.id = %s
        FOR UPDATE OF courses
        """,
        (lesson_id,),
    )
    # Müfredat işlemleriyle aynı kilit sırasını koru, sonra yanıt yazılarını bekle.
    if conn.execute("SELECT id FROM lessons WHERE id = %s FOR UPDATE", (lesson_id,)).fetchone() is None:
        return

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
    _touch_lesson_course(conn, lesson_id)


def set_lesson_status(conn: Connection, lesson_id: int, status: str) -> None:
    """Dersin üretim durumunu ve bağlı kursun güncelleme zamanını değiştirir.

    Üretim başarısız olsa da durumun kaydedilebilmesi için bu işlem
    ders içeriğinden bağımsızdır.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        lesson_id: Güncellenecek dersin kimliği.
        status: Yeni üretim durumu.

    Raises:
        psycopg.errors.CheckViolation: Üretim durumu şemada tanımlı değilse.
    """
    # Onay ve müfredat işlemleriyle aynı kilit sırasını kullan.
    _touch_lesson_course(conn, lesson_id)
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


def get_lesson_content(conn: Connection, lesson_id: int) -> LessonContent | None:
    """Saklanmış ders içeriğini tekrar doğrulayarak döndürür.

    Veritabanındaki JSON, mevcut blok sözleşmesiyle uyumluysa ders olarak
    kullanılabilir.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        lesson_id: Okunacak dersin kimliği.

    Returns:
        Doğrulanmış içerik veya içerik yoksa None.

    Raises:
        ValidationError: Saklanmış içerik ders şemasına uymuyorsa.
    """
    # Yalnız istenen dersin içeriğini oku.
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute("SELECT content FROM lessons WHERE id = %s", (lesson_id,)).fetchone()
    # İçeriği üretilmemiş dersin JSON alanı boş kalır.
    return None if row is None or row["content"] is None else _read_lesson_content(row["content"])


def _lock_lesson_block(conn: Connection, lesson_id: int, block_index: int) -> Block:
    """Dersi kilitler ve kayıt sırasında kullanılacak bloğu doğrulayarak döndürür.

    Yanıt yazılırken dersin içeriğinin değişmesini engeller. Quiz için
    aynı kilit deneme numaralarının da sırayla verilmesini sağlar.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        lesson_id: Blok içeren dersin kimliği.
        block_index: Bloğun sıfırdan başlayan indeksi.

    Returns:
        Doğrulanmış ders bloğu.

    Raises:
        ValueError: İçerik yoksa, geçersizse veya indeks aralık dışındaysa.
    """
    # İçeriği yazı tamamlanana kadar değişmeyecek biçimde oku.
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            "SELECT content FROM lessons WHERE id = %s FOR UPDATE", (lesson_id,)
        ).fetchone()
    if row is None or row["content"] is None:
        raise ValueError("Ders içeriği bulunamadı.")

    # Negatif indeksin Python'da listenin sonuna erişmesini engelle.
    blocks = _read_lesson_content(row["content"]).blocks
    if type(block_index) is not int or not 0 <= block_index < len(blocks):
        raise ValueError("Blok indeksi dersin aralığında olmalı.")
    return blocks[block_index]


def record_quiz_attempt(conn: Connection, lesson_id: int, block_index: int, chosen_option: int) -> dict:
    """Quiz cevabını değerlendirir ve sıradaki denemeyi kaydeder.

    Doğruluk dersin cevap anahtarından hesaplanır. Ders kilidi iki isteğin
    aynı deneme numarasını almasını önler.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        lesson_id: Quiz içeren dersin kimliği.
        block_index: Quiz bloğunun sıfırdan başlayan indeksi.
        chosen_option: Seçilen seçeneğin sıfırdan başlayan indeksi.

    Returns:
        Doğruluk, deneme numarası ve seçilen seçeneğin açıklaması. Doğru
        seçeneğin indeksi yalnız başarılı denemeye eklenir.

    Raises:
        ValueError: Ders, quiz bloğu veya seçenek indeksi geçersizse.
    """
    with _event_transaction(conn):
        course_id = _lesson_course_id(conn, lesson_id)
        # Blok ve seçenek aralığını denetle, doğruluğu kayıtlı cevaptan hesapla.
        block = _lock_lesson_block(conn, lesson_id, block_index)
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
        log_event(conn, "quiz_attempt", {
            "block_index": block_index, "question": block.question, "chosen_option": chosen_option,
            "chosen_text": block.options[chosen_option].text, "is_correct": is_correct,
            "attempt_no": row["attempt_no"], "concepts": block.concepts,
        }, course_id=course_id, lesson_id=lesson_id)

    # Yalnız seçilen seçeneğin açıklamasını ve doğruysa cevap indeksini ver.
    result = {
        "is_correct": is_correct,
        "attempt_no": row["attempt_no"],
        "explanation": block.options[chosen_option].explanation,
    }
    if is_correct:
        result["correct_option"] = block.correct_option
    return result


def add_exercise_submission(conn: Connection, lesson_id: int, block_index: int, answer: str) -> int:
    """Alıştırma cevabını değerlendirme öncesinde kaydeder.

    Blok türü doğrulanır ki quiz veya anlatım bloklarına açık uçlu cevap
    bağlanmasın ve değerlendirici yalnız alıştırma cevaplarını alsın.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        lesson_id: Alıştırma içeren dersin kimliği.
        block_index: Alıştırma bloğunun sıfırdan başlayan indeksi.
        answer: Öğrencinin açık uçlu cevabı.

    Returns:
        Kaydedilen cevabın kimliği.

    Raises:
        ValueError: Belirtilen blok geçerli bir alıştırma değilse.
    """
    # Ders içeriği kilitliyken bloğun alıştırma olduğunu doğrula.
    if not isinstance(_lock_lesson_block(conn, lesson_id, block_index), ExerciseBlock):
        raise ValueError("Belirtilen blok bir alıştırma olmalı.")

    # Değerlendirme alanları daha sonra doldurulmak üzere boş bırakılır.
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """
            INSERT INTO exercise_submissions (lesson_id, block_index, answer)
            VALUES (%s, %s, %s) RETURNING id
            """,
            (lesson_id, block_index, answer),
        ).fetchone()
    return row["id"]


def save_exercise_feedback(conn: Connection, submission_id: int, verdict: str, feedback: str) -> None:
    """Alıştırmanın değerlendirme sonucunu, geri bildirimini ve zamanını kaydeder.

    Sonuç var olan cevaba eklenir. Bu sayede değerlendirme tamamlanmadan da
    öğrenci cevabı saklanabilir.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        submission_id: Değerlendirilen cevabın kimliği.
        verdict: Değerlendiricinin sonucu.
        feedback: Öğrenciye yönelik geri bildirim.

    Raises:
        ValueError: Alıştırma cevabı bulunamazsa.
        psycopg.errors.CheckViolation: Sonuç şemada tanımlı değilse.
    """
    with _event_transaction(conn):
        # Kurstaki son etkinliği önce işaretle ve kilit sırasını koru.
        conn.execute(
            """
            UPDATE courses SET updated_at = clock_timestamp()
            FROM modules
            JOIN lessons ON lessons.module_id = modules.id
            JOIN exercise_submissions ON exercise_submissions.lesson_id = lessons.id
            WHERE courses.id = modules.course_id AND exercise_submissions.id = %s
            """,
            (submission_id,),
        )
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
            raise ValueError(f"Alıştırma cevabı bulunamadı: {submission_id}")
        block = _read_lesson_content(row["content"]).blocks[row["block_index"]]
        if not isinstance(block, ExerciseBlock):
            raise ValueError("Belirtilen blok bir alıştırma olmalı.")

        # Değerlendirme ve ona dayanan olay birlikte commit edilir.
        log_event(conn, "exercise_feedback", {
            "block_index": row["block_index"], "verdict": verdict, "concepts": block.concepts, "submission_id": submission_id,
        }, course_id=row["course_id"], lesson_id=row["lesson_id"])


def set_progress(conn: Connection, lesson_id: int, status: str) -> None:
    """Öğrencinin ders durumunu ve ilgili zamanları ekler veya günceller.

    İlk başlangıç, sonraki durum geçişlerinde de saklanır. Tamamlanma
    zamanı tamamlanma durumu yazıldığında kaydedilir, diğer durumlarda
    temizlenir. Her değişiklik kursa yansıtılır.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        lesson_id: İlerlemesi güncellenecek dersin kimliği.
        status: Öğrencinin yeni ders durumu.

    Raises:
        psycopg.errors.CheckViolation: İlerleme durumu şemada tanımlı değilse.
        psycopg.errors.ForeignKeyViolation: Ders yoksa.
    """
    with _event_transaction(conn):
        # Onayla aynı sırada önce kursu kilitle ve zamanını güncelle.
        _touch_lesson_course(conn, lesson_id)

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
            course_id = _lesson_course_id(conn, lesson_id)
            log_event(conn, "lesson_completed", {}, course_id=course_id, lesson_id=lesson_id)


def get_course_tree(conn: Connection, course_id: int) -> dict:
    """Kurs satırını, sıralı müfredatı, ilerleme durumlarını ve sözlüğü döndürür.

    Özet görünümü ders içeriğinden ayrı okumak, kurs ağacının büyük JSON
    alanlarını taşımadan kullanılmasını sağlar.

    Args:
        conn: Çağıranın açık PostgreSQL bağlantısı.
        course_id: Okunacak kursun kimliği.

    Returns:
        Kurs alanları, modül ve ders listeleri, sözlük.

    Raises:
        ValueError: Kurs bulunamazsa.
    """
    with conn.cursor(row_factory=dict_row) as cursor:
        # Kursun üst bilgilerini al.
        course = cursor.execute("SELECT * FROM courses WHERE id = %s", (course_id,)).fetchone()
        if course is None:
            raise ValueError(f"Kurs bulunamadı: {course_id}")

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
            FROM modules
            LEFT JOIN lessons ON lessons.module_id = modules.id
            LEFT JOIN progress ON progress.lesson_id = lessons.id
            WHERE modules.course_id = %s
            GROUP BY modules.id
            ORDER BY modules.position
            """,
            (course_id,),
        ).fetchall()

        # Sözlüğü terim sırasıyla ağaç sonucuna ekle.
        glossary = cursor.execute(
            "SELECT * FROM glossary WHERE course_id = %s ORDER BY lower(term)", (course_id,)
        ).fetchall()
    return {**course, "modules": modules, "glossary": glossary}
