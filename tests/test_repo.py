"""Repository işlemlerini gerçek PostgreSQL üzerinde rollback ile sınar."""

import os
from contextlib import nullcontext
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.rows import dict_row

from dokuders import db
from dokuders.db import repo
from dokuders.lessons.schemas import Curriculum, LessonContent


@pytest.fixture
def conn(monkeypatch):
    """Şema dahil her testin yazılarını tek transaction içinde geri alır.

    apply_schema normalde kendi bağlantısını açıp commit eder. Testte bağlantıyı
    ödünç vererek aynı SQL'i canlı sunucuda çalıştırır ve test yalıtımını korur.

    Args:
        monkeypatch: Şema kurulumunun bağlantısını geçici olarak değiştirir.

    Yields:
        Kurulu şemaya erişen açık PostgreSQL bağlantısı.
    """
    dsn = os.getenv("TEST_PG_DSN")
    if not dsn:
        pytest.skip("TEST_PG_DSN tanımlı değil")

    # Şema kurulumu ve test aynı transaction'ı kullanır.
    with psycopg.connect(dsn, connect_timeout=2, row_factory=dict_row) as connection:
        def borrow_connection(*args, **kwargs):
            """Şema işlemlerine test bağlantısını commit etmeden verir."""
            return nullcontext(connection)

        monkeypatch.setattr(db, "psycopg", SimpleNamespace(connect=borrow_connection))
        try:
            db.apply_schema(dsn)
            yield connection
        finally:
            # Başarılı testte de PostgreSQL satırlarını ve şema değişikliklerini geri al.
            connection.rollback()


@pytest.fixture
def curriculum():
    """Alfabetik sıradan farklı bir sırada modüller ve dersler döndürür."""
    return Curriculum.model_validate({
        "modules": [
            {
                "title": "Z modülü", "summary": "", "page_urls": ["https://docs.example.org/z"],
                "lessons": [{"title": "Z dersi", "objective": ""}, {"title": "A dersi", "objective": ""}],
            },
            {"title": "A modülü", "summary": "", "page_urls": [], "lessons": [{"title": "B dersi", "objective": ""}]},
        ],
        "glossary": [{"term": "Fixture", "explanation": "Testin başlangıç verisi.", "source_url": None}],
    })


@pytest.fixture
def course_id(conn, curriculum):
    """Müfredatı kaydedilmiş tek bir test kursu döndürür."""
    course_id = repo.create_course(
        conn, title="Test kursu", goal="Birim testleri", source_slug="dbt",
        thread_id="f06-test-thread", embedding_model="test-model",
    )
    repo.save_curriculum(conn, course_id, curriculum)
    return course_id


@pytest.fixture
def lesson_id(conn, course_id):
    """Onaylanmış kursun ilk dersine anlatım, quiz ve alıştırma kaydeder.

    Deneme ve değerlendirme testleri aynı doğrulanmış blok sırasını kullanır.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        course_id: Müfredatı hazırlanmış kursun kimliği.

    Returns:
        İçeriği kaydedilmiş ilk dersin kimliği.
    """
    # İlk dersi onaylanan kurs ağacından bul.
    repo.approve_course(conn, course_id)
    lesson_id = repo.get_course_tree(conn, course_id)["modules"][0]["lessons"][0]["id"]
    sources = [{"url": "https://docs.example.org", "heading": "Testler"}]
    content = LessonContent.model_validate({
        "title": "Test dersi", "summary": "Testler",
        "blocks": [
            {"type": "explanation", "markdown": "Test yaz.", "sources": sources},
            {
                "type": "quiz", "question": "Girdi hangisi?", "correct_option": 0, "sources": sources,
                "options": [
                    {"text": "Girdi", "explanation": "Doğru."},
                    {"text": "Çıktı", "explanation": "Çıktı girdiden elde edilir."},
                ],
            },
            {"type": "exercise", "prompt": "Bir test yaz.", "rubric": "Girdi ver.", "sources": sources},
        ],
    })
    # Doğrulanmış JSON içeriğinin tekrar okunabildiğini kontrol et.
    repo.save_lesson_content(conn, lesson_id, content, "Önceki denemede girdi karıştırıldı.")
    assert repo.get_lesson_content(conn, lesson_id) == content
    return lesson_id


def test_save_and_replace_curriculum(conn, course_id, curriculum):
    """Kurs ağacının müfredat sırasını koruduğunu ve taslağın yenilenebildiğini doğrular.

    Alfabetik sıradan farklı başlıklar, sıralamanın pozisyonlardan geldiğini gösterir.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        course_id: İlk taslağın yazıldığı kursun kimliği.
        curriculum: Onaya gönderilen ilk müfredat.
    """
    # İlk taslağı okuyup liste sırasını ve kurs alanlarını kontrol et.
    tree = repo.get_course_tree(conn, course_id)
    assert tree["status"] == "awaiting_approval"
    assert tree["embedding_model"] == "test-model"
    assert [module["title"] for module in tree["modules"]] == ["Z modülü", "A modülü"]
    assert [lesson["title"] for lesson in tree["modules"][0]["lessons"]] == ["Z dersi", "A dersi"]
    assert tree["glossary"][0]["term"] == "Fixture"

    # Yeni taslak eski modül, ders ve sözlük satırlarını değiştirmeli.
    curriculum.modules.pop(0)
    curriculum.glossary.clear()
    repo.save_curriculum(conn, course_id, curriculum)
    tree = repo.get_course_tree(conn, course_id)
    assert [module["title"] for module in tree["modules"]] == ["A modülü"]
    assert tree["glossary"] == []


def test_approve_creates_progress_and_preserves_curriculum(conn, course_id, curriculum):
    """Onayın ilerleme satırları açtığını ve sonraki müfredat yazısını reddettiğini doğrular.

    Onaydan sonra eski planı silmek, öğrenciye ait ilerleme kayıtlarını da siler.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        course_id: Onaylanacak kursun kimliği.
        curriculum: Onaydan sonra tekrar yazılması denenecek müfredat.
    """
    # Onaydan hemen sonra her dersin başlangıç durumunu doğrula.
    repo.approve_course(conn, course_id)
    tree = repo.get_course_tree(conn, course_id)
    assert tree["status"] == "active"
    assert [
        lesson["progress_status"] for module in tree["modules"] for lesson in module["lessons"]
    ] == ["not_started"] * 3

    # Reddedilen güncelleme onaylanmış dersleri silmemeli.
    with pytest.raises(ValueError):
        repo.save_curriculum(conn, course_id, curriculum)
    assert repo.get_course_tree(conn, course_id) == tree


def test_approve_rejects_grilling_course(conn):
    """Müfredatı onaya sunulmamış kursun etkinleştirilemediğini doğrular."""
    course_id = repo.create_course(
        conn, title="Test kursu", goal="Birim testleri", source_slug="dbt",
        thread_id="f06-grilling-test-thread", embedding_model="test-model",
    )
    with pytest.raises(ValueError):
        repo.approve_course(conn, course_id)
    assert repo.get_course_tree(conn, course_id)["status"] == "grilling"


def test_quiz_attempts(conn, lesson_id):
    """Quiz doğruluğunun hesaplandığını ve her denemenin sırayla kaydedildiğini doğrular."""
    wrong = {"is_correct": False, "attempt_no": 1, "explanation": "Çıktı girdiden elde edilir."}
    assert repo.record_quiz_attempt(conn, lesson_id, 1, 1) == wrong
    assert repo.record_quiz_attempt(conn, lesson_id, 1, 1) == {**wrong, "attempt_no": 2}
    assert repo.record_quiz_attempt(conn, lesson_id, 1, 0) == {
        "is_correct": True, "attempt_no": 3, "explanation": "Doğru.", "correct_option": 0,
    }


@pytest.mark.parametrize(
    ("block_index", "chosen_option"), [(0, 0), (-1, 0), (3, 0), (1.5, 0), (1, -1), (1, 2), (1, True)]
)
def test_invalid_quiz_attempt(conn, lesson_id, block_index, chosen_option):
    """Quiz dışı blokların ve aralık dışı indekslerin reddedildiğini doğrular."""
    with pytest.raises(ValueError):
        repo.record_quiz_attempt(conn, lesson_id, block_index, chosen_option)


def test_exercise_submission_and_feedback(conn, lesson_id):
    """Alıştırma cevabının, sonucu ve geri bildirimiyle saklandığını doğrular.

    Cevap ve değerlendirme ayrı çağrılarda gerçekleşebildiği için ikisi de
    aynı kayıt üzerinde kalmalıdır.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        lesson_id: Alıştırma içeren dersin kimliği.
    """
    # Quiz bloğuna alıştırma cevabı yazılamadığını doğrula.
    with pytest.raises(ValueError):
        repo.add_exercise_submission(conn, lesson_id, 1, "Bir cevap")

    # Alıştırma cevabını ve sonradan yazılan değerlendirmeyi birlikte oku.
    submission_id = repo.add_exercise_submission(conn, lesson_id, 2, "Bir test")
    repo.save_exercise_feedback(conn, submission_id, "partial", "Girdi ekle.")
    row = conn.execute("SELECT * FROM exercise_submissions WHERE id = %s", (submission_id,)).fetchone()
    assert (row["answer"], row["verdict"], row["feedback"]) == ("Bir test", "partial", "Girdi ekle.")
    assert row["evaluated_at"] is not None


def test_feedback_rejects_unknown_submission(conn):
    """Olmayan alıştırma cevabına geri bildirim yazılmasını reddeder."""
    with pytest.raises(ValueError):
        repo.save_exercise_feedback(conn, -1, "partial", "Girdi ekle.")


@pytest.mark.parametrize("response_type", ["quiz", "exercise"])
def test_lesson_content_with_responses_cannot_be_replaced(conn, lesson_id, response_type):
    """Quiz denemesi veya alıştırma cevabı olan dersin içeriğini korur."""
    content = repo.get_lesson_content(conn, lesson_id)
    if response_type == "quiz":
        repo.record_quiz_attempt(conn, lesson_id, 1, 0)
    else:
        repo.add_exercise_submission(conn, lesson_id, 2, "Bir test")

    replacement = content.model_copy(update={"blocks": content.blocks[:1]})
    with pytest.raises(ValueError):
        repo.save_lesson_content(conn, lesson_id, replacement)
    assert repo.get_lesson_content(conn, lesson_id) == content


def test_progress_timestamps_and_reapproval(conn, course_id, lesson_id):
    """İlerleme zamanlarının ve tekrar onayda mevcut durumun korunduğunu doğrular.

    Yeniden onay öğrencinin bitirdiği dersi başlangıç durumuna düşürmemelidir.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        course_id: Tekrar onaylanacak kursun kimliği.
        lesson_id: Tamamlanacak dersin kimliği.
    """
    # Başlangıç ve güncelleme zamanını ilk yazıda kontrol et.
    repo.set_progress(conn, lesson_id, "in_progress")
    started = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert started["started_at"] is not None
    assert started["completed_at"] is None
    assert started["updated_at"] is not None

    repo.set_progress(conn, lesson_id, "completed")
    completed = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert completed["status"] == "completed"
    assert completed["started_at"] == started["started_at"]
    assert completed["started_at"] < completed["completed_at"]

    # Ders yeniden açıldığında ilk başlangıç korunur ve tamamlanma zamanı temizlenir.
    repo.set_progress(conn, lesson_id, "in_progress")
    resumed = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert resumed["started_at"] == started["started_at"]
    assert resumed["completed_at"] is None

    repo.set_progress(conn, lesson_id, "completed")
    completed_again = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert completed_again["started_at"] == started["started_at"]
    assert completed_again["completed_at"] > completed["completed_at"]

    # Tekrar onay kursu ve bitirilen dersin ilerlemesini değiştirmez.
    tree = repo.get_course_tree(conn, course_id)
    repo.approve_course(conn, course_id)
    assert repo.get_course_tree(conn, course_id) == tree
    assert conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone() == completed_again


def test_set_lesson_status_without_content(conn, course_id):
    """Üretilmemiş bir dersin durumunu içerik olmadan güncelleyebildiğini doğrular."""
    lesson_id = repo.get_course_tree(conn, course_id)["modules"][0]["lessons"][0]["id"]
    repo.set_lesson_status(conn, lesson_id, "generating")
    lesson = repo.get_course_tree(conn, course_id)["modules"][0]["lessons"][0]
    assert lesson["status"] == "generating"
    assert "content" not in lesson
    assert repo.get_lesson_content(conn, lesson_id) is None


def test_unknown_source(conn):
    """Kaynak kataloğunda olmayan bir slug ile kurs açılmasını reddeder."""
    with pytest.raises(ValueError):
        repo.create_course(
            conn, title="Test", goal="Test", source_slug="f06-unknown-source",
            thread_id="f06-unknown-thread", embedding_model="test-model",
        )


def test_apply_schema_is_idempotent(conn):
    """Aynı PostgreSQL şemasının art arda yeniden uygulanabildiğini doğrular."""
    dsn = os.environ["TEST_PG_DSN"]
    db.apply_schema(dsn)
    db.apply_schema(dsn)
    assert conn.execute("SELECT 1 FROM sources WHERE slug = %s", ("dbt",)).fetchone() is not None
