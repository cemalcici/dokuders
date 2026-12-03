"""Repository işlemlerini gerçek PostgreSQL üzerinde sınar."""

import os
from contextlib import nullcontext
from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from dokuders import db
from dokuders.crypto import DecryptError, LearnerCipher, derive_keys, is_sealed, new_session_token
from dokuders.db import repo
from dokuders.learners import BackgroundSummary
from dokuders.lessons.schemas import CourseBrief, Curriculum, DeferredTopic, LessonContent, ModulePlan
from dokuders.memory import (
    LearnerModel, ProfileUpdate, checkpointer_for, context_for_prompt, delete_learner_memory,
    get_learner_model, put_learner_model, refresh_learner_model,
)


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
        "glossary": [
            {"term": term, "explanation": "Test terimi.", "source_url": None}
            for term in ("Fixture", "Mock", "Setup")
        ],
    })


@pytest.fixture
def visitor_token():
    """Bir test ziyaretçisinin tarayıcı oturum anahtarını üretir."""
    return new_session_token()


@pytest.fixture
def learner_id(conn, visitor_token):
    """Testin geri alınan transaction'ında yeni bir ziyaretçi döndürür."""
    return repo.get_or_create_visitor(conn, visitor_token)


@pytest.fixture
def cipher(learner_id, visitor_token):
    """Test ziyaretçisinin oturumuna ve öğrenci kimliğine bağlı şifreleyiciyi kurar."""
    return LearnerCipher(derive_keys(visitor_token)[1], learner_id)


@pytest.fixture
def course_id(conn, learner_id, curriculum, cipher):
    """Müfredatı kaydedilmiş tek bir test kursu döndürür."""
    return make_course(conn, learner_id, curriculum, cipher=cipher)


def make_course(conn, learner_id, curriculum, *, cipher=None):
    """Verilen öğrenciye test kursu açar ve müfredatını kaydeder."""
    course_id = repo.create_course(
        conn, learner_id, title="Test kursu", goal="Birim testleri", source_slug="dbt",
        thread_id=f"f06-test-{uuid4()}", embedding_model="test-model", llm_model="test-llm",
        cipher=cipher,
    )
    repo.save_curriculum(conn, learner_id, course_id, curriculum, cipher=cipher)
    return course_id


@pytest.fixture
def lesson_id(conn, learner_id, course_id, cipher):
    """Test kursunun hazır ilk dersini döndürür."""
    return make_lesson(conn, learner_id, course_id, cipher=cipher)


def make_lesson(conn, learner_id, course_id, *, cipher=None):
    """Onaylanmış kursun ilk dersine anlatım, quiz ve alıştırma kaydeder.

    Deneme ve değerlendirme testleri aynı doğrulanmış blok sırasını kullanır.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        learner_id: Kursun ait olduğu öğrencinin kimliği.
        course_id: Müfredatı hazırlanmış kursun kimliği.

    Returns:
        İçeriği kaydedilmiş ilk dersin kimliği.
    """
    # İlk dersi onaylanan kurs ağacından bul.
    repo.approve_course(conn, learner_id, course_id, cipher=cipher)
    lesson_id = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)["modules"][0]["lessons"][0]["id"]
    sources = [{"url": "https://docs.example.org", "heading": "Testler"}]
    content = LessonContent.model_validate({
        "title": "Test dersi", "summary": "Testler",
        "blocks": [
            {"type": "explanation", "markdown": "Test yaz.", "sources": sources},
            {
                "type": "quiz", "question": "Girdi hangisi?", "correct_option": 0, "concepts": ["Fixture"], "sources": sources,
                "options": [
                    {"text": "Girdi", "explanation": "Doğru."},
                    {"text": "Çıktı", "explanation": "Çıktı girdiden elde edilir."},
                ],
            },
            {"type": "exercise", "prompt": "Bir test yaz.", "rubric": "Girdi ver.", "concepts": ["Fixture"], "sources": sources},
        ],
    })
    # Doğrulanmış JSON içeriğinin tekrar okunabildiğini kontrol et.
    repo.save_lesson_content(conn, learner_id, lesson_id, content, "Önceki denemede girdi karıştırıldı.", cipher=cipher)
    assert repo.get_lesson_content(conn, learner_id, lesson_id, cipher=cipher) == content
    return lesson_id


def test_learner_course_history(conn, learner_id, curriculum, cipher):
    """Geçmişi öğrenciye, en yeni on kursa ve her başlık listesinin ilk sekizine sınırlar.

    Hazır ders durumu ve eksik ilerleme satırı tamamlanan ders sayısını
    artırmaz. Ziyaretçinin modül ve erteleme başlıkları açılmış olarak okunur.
    """
    owner = repo.get_owner_id(conn)
    make_course(conn, learner_id, curriculum, cipher=cipher)
    for index in range(9):
        repo.create_course(
            conn, learner_id, title=f"Önceki {index}", goal="dbt", source_slug=None,
            thread_id=f"history-older-{index}", embedding_model="test", cipher=cipher,
        )
    # Depodaki geçmiş, güncel müfredat sınırlarından önce yazılan kursları da okuyabilir.
    large_curriculum = curriculum.model_copy(update={
        "modules": [ModulePlan.model_validate({
            "title": f"Modül {index}", "summary": "", "page_urls": [],
            "lessons": [{"title": f"Ders {index}", "objective": ""}],
        }) for index in range(9)],
        "deferred": [
            DeferredTopic(topic=f"Konu {index}", reason="Sonraki adımda ele alınacak.") for index in range(9)
        ],
    })
    latest = make_course(conn, learner_id, large_curriculum, cipher=cipher)
    make_course(conn, owner, curriculum)
    lesson = make_lesson(conn, learner_id, latest, cipher=cipher)
    repo.set_progress(conn, learner_id, lesson, "completed", cipher=cipher)
    tree = repo.get_course_tree(conn, learner_id, latest, cipher=cipher)
    unfinished = tree["modules"][1]["lessons"][0]["id"]
    repo.set_lesson_status(conn, learner_id, unfinished, "ready", cipher=cipher)
    conn.execute("DELETE FROM progress WHERE lesson_id = %s", (unfinished,))
    history = repo.learner_course_history(conn, learner_id, cipher=cipher)
    assert history[0] == {
        "title": "Test kursu", "source_slug": "dbt", "status": "active",
        "lesson_count": 9, "completed_lesson_count": 1,
        "module_titles": [f"Modül {index}" for index in range(8)],
        "deferred_titles": [f"Konu {index}" for index in range(8)],
    }
    assert [row["title"] for row in history[1:]] == [f"Önceki {index}" for index in reversed(range(9))]
    assert history[1]["lesson_count"] == history[1]["completed_lesson_count"] == 0


def test_save_and_replace_curriculum(conn, learner_id, course_id, curriculum, cipher):
    """Kurs ağacının müfredat sırasını koruduğunu ve taslağın yenilenebildiğini doğrular.

    Alfabetik sıradan farklı başlıklar, sıralamanın pozisyonlardan geldiğini gösterir.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        course_id: İlk taslağın yazıldığı kursun kimliği.
        curriculum: Onaya gönderilen ilk müfredat.
    """
    # İlk taslağı okuyup liste sırasını ve kurs alanlarını kontrol et.
    tree = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)
    assert tree["status"] == "awaiting_approval"
    assert tree["embedding_model"] == "test-model"
    assert [module["title"] for module in tree["modules"]] == ["Z modülü", "A modülü"]
    assert [lesson["title"] for lesson in tree["modules"][0]["lessons"]] == ["Z dersi", "A dersi"]
    assert tree["glossary"][0]["term"] == "Fixture"

    # Yeni taslak eski modül, ders ve sözlük satırlarını değiştirmeli.
    curriculum.modules.pop(0)
    curriculum.glossary = [
        entry.model_copy(update={"term": term})
        for entry, term in zip(curriculum.glossary, ("Assertion", "Input", "Output"), strict=True)
    ]
    repo.save_curriculum(conn, learner_id, course_id, curriculum, cipher=cipher)
    tree = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)
    assert [module["title"] for module in tree["modules"]] == ["A modülü"]
    assert [entry["term"] for entry in tree["glossary"]] == ["Assertion", "Input", "Output"]


def test_approve_creates_progress_and_preserves_curriculum(conn, learner_id, course_id, curriculum, cipher):
    """Onayın ilerleme satırları açtığını ve sonraki müfredat yazısını reddettiğini doğrular.

    Onaydan sonra eski planı silmek, öğrenciye ait ilerleme kayıtlarını da siler.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        course_id: Onaylanacak kursun kimliği.
        curriculum: Onaydan sonra tekrar yazılması denenecek müfredat.
    """
    # Onaydan hemen sonra her dersin başlangıç durumunu doğrula.
    repo.approve_course(conn, learner_id, course_id, cipher=cipher)
    tree = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)
    assert tree["status"] == "active"
    assert [
        lesson["progress_status"] for module in tree["modules"] for lesson in module["lessons"]
    ] == ["not_started"] * 3

    # Reddedilen güncelleme onaylanmış dersleri silmemeli.
    with pytest.raises(ValueError):
        repo.save_curriculum(conn, learner_id, course_id, curriculum, cipher=cipher)
    assert repo.get_course_tree(conn, learner_id, course_id, cipher=cipher) == tree


def test_approve_rejects_grilling_course(conn, learner_id, cipher):
    """Müfredatı onaya sunulmamış kursun etkinleştirilemediğini doğrular."""
    course_id = repo.create_course(
        conn, learner_id, title="Test kursu", goal="Birim testleri", source_slug="dbt",
        thread_id="f06-grilling-test-thread", embedding_model="test-model",
        cipher=cipher,
    )
    with pytest.raises(ValueError):
        repo.approve_course(conn, learner_id, course_id, cipher=cipher)
    assert repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)["status"] == "grilling"


def test_quiz_attempts(conn, learner_id, lesson_id, cipher):
    """Quiz doğruluğunun hesaplandığını ve her denemenin sırayla kaydedildiğini doğrular."""
    wrong = {"is_correct": False, "attempt_no": 1, "explanation": "Çıktı girdiden elde edilir."}
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 1, cipher=cipher) == wrong
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 1, cipher=cipher) == {**wrong, "attempt_no": 2}
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0, cipher=cipher) == {
        "is_correct": True, "attempt_no": 3, "explanation": "Doğru.", "correct_option": 0,
    }


@pytest.mark.parametrize(
    ("block_index", "chosen_option"), [(0, 0), (-1, 0), (3, 0), (1.5, 0), (1, -1), (1, 2), (1, True)]
)
def test_invalid_quiz_attempt(conn, learner_id, lesson_id, block_index, chosen_option, cipher):
    """Quiz dışı blokların ve aralık dışı indekslerin reddedildiğini doğrular."""
    with pytest.raises(ValueError):
        repo.record_quiz_attempt(conn, learner_id, lesson_id, block_index, chosen_option, cipher=cipher)


def test_exercise_submission_and_feedback(conn, learner_id, lesson_id, cipher):
    """Alıştırma cevabının, sonucu ve geri bildirimiyle saklandığını doğrular.

    Cevap ve değerlendirme ayrı çağrılarda gerçekleşebildiği için ikisi de
    aynı kayıt üzerinde kalmalıdır.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        lesson_id: Alıştırma içeren dersin kimliği.
    """
    # Quiz bloğuna alıştırma cevabı yazılamadığını doğrula.
    with pytest.raises(ValueError):
        repo.add_exercise_submission(conn, learner_id, lesson_id, 1, "Bir cevap", cipher=cipher)

    # Alıştırma cevabını ve sonradan yazılan değerlendirmeyi birlikte oku.
    submission_id = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Bir test", cipher=cipher)
    repo.save_exercise_feedback(conn, learner_id, submission_id, "partial", "Girdi ekle.", cipher=cipher)
    row = conn.execute("SELECT * FROM exercise_submissions WHERE id = %s", (submission_id,)).fetchone()
    assert cipher.open_text(row["answer"], "exercise_submissions.answer") == "Bir test"
    assert row["verdict"] == "partial"
    assert cipher.open_text(row["feedback"], "exercise_submissions.feedback") == "Girdi ekle."
    assert row["evaluated_at"] is not None


def test_feedback_rejects_unknown_submission(conn, learner_id, cipher):
    """Olmayan alıştırma cevabına geri bildirim yazılmasını reddeder."""
    with pytest.raises(LookupError):
        repo.save_exercise_feedback(conn, learner_id, -1, "partial", "Girdi ekle.", cipher=cipher)


@pytest.mark.parametrize("response_type", ["quiz", "exercise"])
def test_lesson_content_with_responses_cannot_be_replaced(conn, learner_id, lesson_id, response_type, cipher):
    """Quiz denemesi veya alıştırma cevabı olan dersin içeriğini korur."""
    content = repo.get_lesson_content(conn, learner_id, lesson_id, cipher=cipher)
    if response_type == "quiz":
        repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0, cipher=cipher)
    else:
        repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Bir test", cipher=cipher)

    replacement = content.model_copy(update={"blocks": content.blocks[:1]})
    with pytest.raises(ValueError):
        repo.save_lesson_content(conn, learner_id, lesson_id, replacement, cipher=cipher)
    assert repo.get_lesson_content(conn, learner_id, lesson_id, cipher=cipher) == content


def test_progress_timestamps_and_reapproval(conn, learner_id, course_id, lesson_id, cipher):
    """İlerleme zamanlarının ve tekrar onayda mevcut durumun korunduğunu doğrular.

    Yeniden onay öğrencinin bitirdiği dersi başlangıç durumuna düşürmemelidir.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        course_id: Tekrar onaylanacak kursun kimliği.
        lesson_id: Tamamlanacak dersin kimliği.
    """
    # Başlangıç ve güncelleme zamanını ilk yazıda kontrol et.
    repo.set_progress(conn, learner_id, lesson_id, "in_progress", cipher=cipher)
    started = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert started["started_at"] is not None
    assert started["completed_at"] is None
    assert started["updated_at"] is not None

    repo.set_progress(conn, learner_id, lesson_id, "completed", cipher=cipher)
    completed = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert completed["status"] == "completed"
    assert completed["started_at"] == started["started_at"]
    assert completed["started_at"] < completed["completed_at"]

    # Ders yeniden açıldığında ilk başlangıç korunur ve tamamlanma zamanı temizlenir.
    repo.set_progress(conn, learner_id, lesson_id, "in_progress", cipher=cipher)
    resumed = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert resumed["started_at"] == started["started_at"]
    assert resumed["completed_at"] is None

    repo.set_progress(conn, learner_id, lesson_id, "completed", cipher=cipher)
    completed_again = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert completed_again["started_at"] == started["started_at"]
    assert completed_again["completed_at"] > completed["completed_at"]

    # Tekrar onay kursu ve bitirilen dersin ilerlemesini değiştirmez.
    tree = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)
    repo.approve_course(conn, learner_id, course_id, cipher=cipher)
    assert repo.get_course_tree(conn, learner_id, course_id, cipher=cipher) == tree
    assert conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone() == completed_again


def test_set_lesson_status_without_content(conn, learner_id, course_id, cipher):
    """Üretilmemiş bir dersin durumunu içerik olmadan güncelleyebildiğini doğrular."""
    lesson_id = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)["modules"][0]["lessons"][0]["id"]
    repo.set_lesson_status(conn, learner_id, lesson_id, "generating", cipher=cipher)
    lesson = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)["modules"][0]["lessons"][0]
    assert lesson["status"] == "generating"
    assert "content" not in lesson
    assert repo.get_lesson_content(conn, learner_id, lesson_id, cipher=cipher) is None


def test_unknown_source(conn, learner_id, cipher):
    """Kaynak kataloğunda olmayan bir slug ile kurs açılmasını reddeder."""
    with pytest.raises(ValueError):
        repo.create_course(
            conn, learner_id, title="Test", goal="Test", source_slug="f06-unknown-source",
            thread_id="f06-unknown-thread", embedding_model="test-model",
            cipher=cipher,
        )


def test_apply_schema_is_idempotent(conn):
    """Art arda şema uygulamaları kısıtları yeniden oluşturmadan korur."""
    constraints = """
        SELECT oid, conname, pg_get_constraintdef(oid) AS definition
        FROM pg_constraint
        WHERE conrelid IN (
            'sources'::regclass, 'learners'::regclass, 'courses'::regclass, 'learning_events'::regclass
        )
        ORDER BY oid
    """
    before = conn.execute(constraints).fetchall()
    dsn = os.environ["TEST_PG_DSN"]
    db.apply_schema(dsn)
    db.apply_schema(dsn)
    assert conn.execute(constraints).fetchall() == before
    assert conn.execute("SELECT 1 FROM sources WHERE slug = %s", ("dbt",)).fetchone() is not None


def test_schema_requires_visitor_session_hash(conn):
    """Veritabanı, oturum özeti eksik bir ziyaretçinin eklenmesini reddeder."""
    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        conn.execute("INSERT INTO learners (kind) VALUES ('visitor')")


def test_apply_schema_backfills_existing_courses_and_events(conn, learner_id, cipher, curriculum):
    """Öğrenci sütunlarından önceki kurs ve olayları site sahibine bağlar."""
    owner_id = repo.get_owner_id(conn)
    course_id = make_course(conn, owner_id, curriculum)
    lesson_id = make_lesson(conn, owner_id, course_id)
    event_id = repo.record_chat_question(conn, owner_id, lesson_id, "Fixture nedir?")

    # Geri alınacak test transaction'ında F06 öncesi sütun düzenini canlandır.
    conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
    conn.execute("ALTER TABLE learning_events DROP COLUMN learner_id")
    conn.execute("ALTER TABLE courses DROP COLUMN learner_id")
    conn.execute("ALTER TABLE courses DROP COLUMN IF EXISTS deferred_topics")

    db.apply_schema(os.environ["TEST_PG_DSN"])
    tree = repo.get_course_tree(conn, owner_id, course_id)
    assert tree["learner_id"] == owner_id and tree["deferred"] == []
    events = repo.events_since(conn, owner_id, event_id - 1)
    [event] = [event for event in events if event["id"] == event_id]
    assert (event["learner_id"], event["course_id"], event["lesson_id"]) == (owner_id, course_id, lesson_id)
    with pytest.raises(LookupError):
        repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)


def test_log_event_rejects_unknown_kind_without_db():
    """Bilinmeyen olay türü için bağlantıya erişmeden açık hata verir."""
    with pytest.raises(ValueError, match="Bilinmeyen öğrenme olayı"):
        repo.log_event(None, 1, "unknown", {})


def test_event_payloads_and_ordering(conn, learner_id, course_id, lesson_id, cipher):
    """Her yazının doğru bağlam ve yükle tam bir olay oluşturduğunu doğrular."""
    created = conn.execute("SELECT id FROM learning_events WHERE course_id = %s", (course_id,)).fetchall()
    assert len(created) == 1
    course_event = created[0]["id"]

    # Kurs, ders ve blok düzeyinde günlüğe olay yazan yolları çalıştır.
    grilling = repo.record_grilling_answer(conn, learner_id, course_id, "Amacın ne?", "Test yazmak", cipher=cipher)
    repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 1, cipher=cipher)
    submission_id = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Bir test", cipher=cipher)
    repo.save_exercise_feedback(conn, learner_id, submission_id, "partial", "Girdi ekle.", cipher=cipher)
    chat = repo.record_chat_question(conn, learner_id, lesson_id, "Fixture ne işe yarar?", cipher=cipher)
    repo.set_progress(conn, learner_id, lesson_id, "completed", cipher=cipher)

    # Tam kayıtları, başlangıç kimliğinin hariç tutulduğunu ve sayfa sınırını denetle.
    events = repo.events_since(conn, learner_id, course_event - 1, cipher=cipher)
    assert [event["id"] for event in events] == sorted({event["id"] for event in events})
    assert all(event["course_id"] == course_id and event["created_at"] is not None for event in events)
    assert [(event["kind"], event["lesson_id"], event["payload"]) for event in events] == [
        ("course_requested", None, {"goal": "Birim testleri", "level": None, "source_slug": "dbt"}),
        ("grilling_answer", None, {"question": "Amacın ne?", "answer": "Test yazmak"}),
        ("quiz_attempt", lesson_id, {
            "block_index": 1, "question": "Girdi hangisi?", "chosen_option": 1, "chosen_text": "Çıktı",
            "is_correct": False, "attempt_no": 1, "concepts": ["Fixture"],
        }),
        ("exercise_feedback", lesson_id, {
            "block_index": 2, "verdict": "partial", "concepts": ["Fixture"], "submission_id": submission_id,
            "misconception": None,
        }),
        ("chat_question", lesson_id, {"question": "Fixture ne işe yarar?"}),
        ("lesson_completed", lesson_id, {}),
    ]
    assert events[1]["id"] == grilling and events[4]["id"] == chat
    assert repo.events_since(conn, learner_id, course_event, limit=2, cipher=cipher) == events[1:3]


def test_completion_event_requires_transition(conn, learner_id, lesson_id, cipher):
    """Yalnız tamamlanmaya girişte olay yazıldığını doğrular."""
    initial_watermark = conn.execute(
        "SELECT max(id) AS id FROM learning_events WHERE learner_id = %s", (learner_id,),
    ).fetchone()["id"]
    for status in ("in_progress", "completed", "completed", "in_progress", "completed", "completed"):
        repo.set_progress(conn, learner_id, lesson_id, status, cipher=cipher)
    assert [event["kind"] for event in repo.events_since(conn, learner_id, initial_watermark, cipher=cipher)] == ["lesson_completed"] * 2


def test_event_survives_course_deletion(conn, learner_id, course_id, lesson_id, cipher):
    """Kurs ve ders silinince öğrencinin olay kanıtı silinmez."""
    event_id = repo.record_chat_question(conn, learner_id, lesson_id, "Fixture nedir?", cipher=cipher)
    conn.execute("DELETE FROM courses WHERE id = %s", (course_id,))
    [event] = repo.events_since(conn, learner_id, event_id - 1, cipher=cipher)
    assert (event["id"], event["course_id"], event["lesson_id"]) == (event_id, None, None)
    assert event["payload"] == {"question": "Fixture nedir?"}


def test_old_lesson_without_concepts_can_still_be_answered(conn, learner_id, lesson_id, cipher):
    """Kavram alanı eklenmeden kaydedilmiş derslerin cevap anahtarını korur."""
    old_content = repo.get_lesson_content(conn, learner_id, lesson_id, cipher=cipher).model_dump()
    for index in (1, 2):
        del old_content["blocks"][index]["concepts"]
    conn.execute("UPDATE lessons SET content = %s WHERE id = %s", (Jsonb(cipher.seal_json(old_content, "lessons.content")), lesson_id))
    assert repo.get_lesson_content(conn, learner_id, lesson_id, cipher=cipher).blocks[1].concepts == []
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0, cipher=cipher)["is_correct"]
    submission_id = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Bir test", cipher=cipher)
    repo.save_exercise_feedback(conn, learner_id, submission_id, "correct", "Girdi var.", cipher=cipher)
    events = conn.execute("SELECT payload FROM learning_events WHERE lesson_id = %s ORDER BY id", (lesson_id,)).fetchall()
    assert [cipher.open_json(event["payload"], "learning_events.payload")["concepts"] for event in events] == [[], []]


@pytest.fixture
def committed_learner_events():
    """Yenilemeye commit edilmiş olaylar sağlar ve yalnız kendi kayıtlarını siler."""
    dsn = os.getenv("TEST_PG_DSN")
    if not dsn:
        pytest.skip("TEST_PG_DSN tanımlı değil")

    db.apply_schema(dsn)
    with psycopg.connect(dsn, autocommit=True, connect_timeout=2, row_factory=dict_row) as conn:
        token = new_session_token()
        learner_id = repo.get_or_create_visitor(conn, token)
        cipher = LearnerCipher(derive_keys(token)[1], learner_id)
        try:
            # Her test için yalnız bu ziyaretçiye ait olaylar ve boş bir Store kullan.
            course_id = repo.create_course(
                conn, learner_id, title="Öğrenci modeli testi", goal="Birim testleri", source_slug="dbt",
                thread_id=f"f06-refresh-{uuid4()}", embedding_model="test-model",
                cipher=cipher,
            )
            yield conn, learner_id, course_id, InMemoryStore(), cipher
        finally:
            repo.delete_learner(conn, learner_id)


def test_lesson_generation_claim_excludes_second_session(committed_learner_events, curriculum):
    """Yalnız bir bağlantı dersi başlatır ve bağlantı kapanınca ders kurtarılabilir."""
    contender, learner_id, course_id, _, cipher = committed_learner_events
    repo.save_curriculum(contender, learner_id, course_id, curriculum, cipher=cipher)
    lesson_id = repo.get_course_tree(contender, learner_id, course_id, cipher=cipher)["modules"][0]["lessons"][0]["id"]
    with psycopg.connect(os.environ["TEST_PG_DSN"], autocommit=True, connect_timeout=2) as writer:
        assert repo.claim_lesson_generation(writer, learner_id, lesson_id, cipher=cipher)
        assert not repo.claim_lesson_generation(contender, learner_id, lesson_id, cipher=cipher)
        assert not repo.recover_lesson_generation(contender, learner_id, lesson_id, cipher=cipher, error="Yarım kaldı.")
        repo.set_lesson_status(writer, learner_id, lesson_id, "failed", cipher=cipher)
        assert not repo.claim_lesson_generation(contender, learner_id, lesson_id, cipher=cipher)
        repo.set_lesson_status(writer, learner_id, lesson_id, "generating", cipher=cipher)

    assert repo.recover_lesson_generation(contender, learner_id, lesson_id, cipher=cipher, error="Yarım kaldı.")
    assert repo.claim_lesson_generation(contender, learner_id, lesson_id, cipher=cipher)


@pytest.mark.parametrize("failure", ["malformed_quiz", "missing_evidence", "invalid_schema"])
def test_refresh_saves_mastery_despite_invalid_input(committed_learner_events, failure, caplog):
    """Bozuk deneme veya yansıtma çıktısı geçerli denemeleri ve watermark'ı durdurmaz."""
    conn, learner_id, course_id, store, cipher = committed_learner_events
    first = repo.log_event(conn, learner_id, "quiz_attempt", {
        "is_correct": False, "attempt_no": 1, "concepts": ["Fixture"],
    }, course_id=course_id, cipher=cipher)
    if failure == "malformed_quiz":
        bad = repo.log_event(conn, learner_id, "quiz_attempt", {"is_correct": True, "concepts": ["Fixture"]}, course_id=course_id, cipher=cipher)
    elif failure == "missing_evidence":
        # Watermark altında günlükte karşılığı olmayan bir kimlik ayır.
        bad = conn.execute("SELECT nextval(pg_get_serial_sequence('learning_events', 'id')) AS id").fetchone()["id"]
    last = repo.log_event(conn, learner_id, "quiz_attempt", {
        "is_correct": True, "attempt_no": 2, "concepts": ["Fixture"],
    }, course_id=course_id, cipher=cipher)

    def reflect(model, events):
        """Günlükte olmayan kanıtı veya tükenmiş şema denemelerini taklit eder."""
        from dokuders.memory import ReflectionOutputError

        if failure == "missing_evidence":
            return ProfileUpdate(add=[{
                "kind": "goal", "text": "Test yazmak.", "confidence": 0.8, "evidence": [bad],
            }])
        raise ReflectionOutputError("İkinci çıktı da geçersiz.")

    initial = repo.events_since(conn, learner_id, 0, cipher=cipher)[0]["id"]
    model = refresh_learner_model(conn, store, learner_id, None if failure == "malformed_quiz" else reflect, cipher=cipher)
    mastery = model.concepts["fixture"]
    assert (mastery.attempts, mastery.credit, mastery.score) == (2, 0.5, 1.5 / 4)
    assert mastery.evidence == [first, last]
    assert model.last_event_id == last
    assert model.observations == []
    assert get_learner_model(conn, store, learner_id, cipher=cipher) == model
    expected_warning = f"{bad} kimlikli" if failure == "malformed_quiz" else f"{initial}–{last} kimlik aralığı"
    assert expected_warning in caplog.text


def test_refresh_rejects_open_transaction(committed_learner_events):
    """Yenileme açık transaction'da başlamaz ve Store'a yazmaz."""
    conn, learner_id, _, store, cipher = committed_learner_events
    before = get_learner_model(conn, store, learner_id, cipher=cipher)
    with conn.transaction(), pytest.raises(ValueError, match="commit"):
        refresh_learner_model(conn, store, learner_id, cipher=cipher)
    assert get_learner_model(conn, store, learner_id, cipher=cipher) == before


def test_refresh_keeps_learner_corrections_across_batches(committed_learner_events, caplog):
    """Öğrencinin kilitlediği gözlemi korur ve diğer yansıtma işlemlerini uygular."""
    conn, learner_id, course_id, store, cipher = committed_learner_events
    first = repo.log_event(conn, learner_id, "chat_question", {"question": "Fixture nedir?"}, course_id=course_id, cipher=cipher)

    def reflect(model, events):
        """İlk sohbet olayına dayanarak bir gözlem ekler."""
        return ProfileUpdate(add=[{
            "kind": "misconception", "text": "Fixture kavramında zorlanıyor.",
            "confidence": 0.8, "evidence": [first],
        }])

    reflected = refresh_learner_model(conn, store, learner_id, reflect, cipher=cipher)
    [observation] = reflected.observations
    saved = store.get(("learner", str(learner_id)), "model")

    def unexpected_reflection(model, events):
        """Yeni olay yokken yansıtmanın çağrılmadığını denetler."""
        pytest.fail("Boş grupta yansıtma çalıştı.")

    assert refresh_learner_model(conn, store, learner_id, unexpected_reflection, cipher=cipher) == reflected
    assert store.get(("learner", str(learner_id)), "model") == saved

    malformed = repo.log_event(conn, learner_id, "learner_correction", None, course_id=course_id, cipher=cipher)
    missing = repo.log_event(conn, learner_id, "learner_correction", {
        "observation_id": "missing", "action": "retire",
    }, course_id=course_id, cipher=cipher)
    edit = repo.log_event(conn, learner_id, "learner_correction", {
        "observation_id": observation.id, "action": "edit", "text": "Fixture biliyorum.",
    }, course_id=course_id, cipher=cipher)
    edited = refresh_learner_model(conn, store, learner_id, cipher=cipher)
    assert edited.observations[0].locked_by_learner
    assert edited.observations[0].text == "Fixture biliyorum."
    assert edited.observations[0].evidence == [first, edit]
    assert f"{malformed} kimlikli" in caplog.text
    assert f"{missing} kimlikli" in caplog.text

    chat = repo.log_event(conn, learner_id, "chat_question", {"question": "Mock nedir?"}, course_id=course_id, cipher=cipher)

    def competing_reflect(model, events):
        """Önceki grupta kilitlenen gözleme iki işlem ve bağımsız bir ekleme önerir."""
        return ProfileUpdate(
            update=[{"id": observation.id, "text": "Yanılgı sürüyor.", "evidence": [chat]}],
            retire=[{"id": observation.id, "reason": "Artık geçerli değil.", "evidence": [chat]}],
            add=[{"kind": "goal", "text": "Mock öğrenmek.", "confidence": 0.8, "evidence": [first, chat]}],
        )

    competing = refresh_learner_model(conn, store, learner_id, competing_reflect, cipher=cipher)
    locked, added = competing.observations
    assert locked == edited.observations[0]
    assert added.text == "Mock öğrenmek."
    assert added.evidence == [first, chat]
    assert "Öğrencinin kilitlediği gözlem" in caplog.text

    repo.log_event(conn, learner_id, "exercise_feedback", {
        "verdict": "correct", "concepts": ["Fixture"],
    }, course_id=course_id, cipher=cipher)
    retirement = repo.log_event(conn, learner_id, "learner_correction", {
        "observation_id": added.id, "action": "retire",
    }, course_id=course_id, cipher=cipher)

    def broken_reflect(model, events):
        """Çağrı hata verse de hesaplamanın ve öğrenci düzeltmesinin korunduğunu sınar."""
        model.observations.clear()
        raise RuntimeError("GIZLI_ISARET_42")

    with pytest.raises(RuntimeError, match="GIZLI_ISARET_42"):
        refresh_learner_model(conn, store, learner_id, broken_reflect, cipher=cipher)
    retired = get_learner_model(conn, store, learner_id, cipher=cipher)
    assert retired.last_event_id == retirement
    assert retired.last_reflected_event_id == competing.last_reflected_event_id
    assert retired.concepts["fixture"].score == 2 / 3
    assert retired.observations[1].status == "retired"
    assert retired.observations[1].locked_by_learner
    assert retired.observations[1].evidence == [first, chat, retirement]
    assert retired.observations[1].last_seen == retirement
    assert "GIZLI_ISARET_42" not in caplog.text
    assert get_learner_model(conn, store, learner_id, cipher=cipher) == retired


def test_quiz_attempt_rolls_back_when_event_write_fails(conn, learner_id, lesson_id, monkeypatch, cipher):
    """Olay yazılamadığında denemenin de aynı işlemle geri alındığını doğrular."""
    original = repo.log_event

    def fail_after_insert(*args, **kwargs):
        """Yarım kalan bir işlem için olay eklendikten sonra hata üretir."""
        original(*args, **kwargs)
        raise RuntimeError("Olay yazısı tamamlanamadı.")

    # Yazı hatasından sonra hem deneme satırı hem olay geri alınmalı.
    with monkeypatch.context() as patch:
        patch.setattr(repo, "log_event", fail_after_insert)
        with pytest.raises(RuntimeError, match="Olay yazısı tamamlanamadı"):
            repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 1, cipher=cipher)
    assert conn.execute("SELECT id FROM learning_events WHERE lesson_id = %s", (lesson_id,)).fetchall() == []
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0, cipher=cipher)["attempt_no"] == 1


def test_foreign_learner_cannot_use_course_data(conn, learner_id, course_id, lesson_id, curriculum, cipher):
    """İkinci ziyaretçi, kimlikleri bilse de ilk ziyaretçinin kayıtlarına erişemez."""
    other_token = new_session_token()
    other_id = repo.get_or_create_visitor(conn, other_token)
    other_cipher = LearnerCipher(derive_keys(other_token)[1], other_id)
    content = repo.get_lesson_content(conn, learner_id, lesson_id, cipher=cipher)
    submission = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Bir test", cipher=cipher)
    before = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)

    # Okuma, yazma ve doğrudan olay girişlerini aynı mülkiyet sınırından geçir.
    for method, args in [
        (repo.get_lesson_content, (lesson_id,)),
        (repo.save_lesson_content, (lesson_id, content)),
        (repo.set_lesson_status, (lesson_id, "failed")),
        (repo.record_quiz_attempt, (lesson_id, 1, 0)),
        (repo.add_exercise_submission, (lesson_id, 2, "Başka cevap")),
        (repo.save_exercise_feedback, (submission, "correct", "Sonuç")),
        (repo.set_progress, (lesson_id, "completed")),
        (repo.get_course_tree, (course_id,)),
        (repo.save_curriculum, (course_id, curriculum)),
        (repo.approve_course, (course_id,)),
        (repo.record_grilling_answer, (course_id, "Soru", "Cevap")),
        (repo.record_chat_question, (lesson_id, "Soru")),
    ]:
        with pytest.raises(LookupError):
            method(conn, other_id, *args, cipher=other_cipher)
    for references in ({"course_id": course_id}, {"lesson_id": lesson_id}):
        with pytest.raises(LookupError):
            repo.log_event(conn, other_id, "chat_question", {}, cipher=other_cipher, **references)
    assert repo.events_since(conn, other_id, 0, cipher=other_cipher) == []
    assert repo.get_course_tree(conn, learner_id, course_id, cipher=cipher) == before
    assert before["llm_model"] == "test-llm"
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0, cipher=cipher)["attempt_no"] == 1


def test_visitor_session_is_stable_and_hashed(conn):
    """Aynı oturum kimliği korur ve veritabanında yalnız özeti bulunur."""
    token = new_session_token()
    learner_id = repo.get_or_create_visitor(conn, token)
    conn.execute(
        "UPDATE learners SET last_seen_at = created_at - interval '1 day' WHERE id = %s",
        (learner_id,),
    )
    assert repo.get_or_create_visitor(conn, token) == learner_id
    row = conn.execute("SELECT * FROM learners WHERE id = %s", (learner_id,)).fetchone()
    assert row["session_hash"] == sha256(token.encode()).hexdigest()
    assert token not in str(row)
    assert row["last_seen_at"] >= row["created_at"]


def test_short_session_is_rejected_without_db():
    """Yetersiz uzunluktaki oturum anahtarını bağlantı kullanmadan reddeder."""
    with pytest.raises(ValueError):
        repo.get_or_create_visitor(None, "a" * 32)


def test_showcase_exposes_only_public_ready_owner_lessons(conn, learner_id, course_id, lesson_id, curriculum):
    """Vitrin dersini cevap ve uyarlama alanları olmadan sunar."""
    owner_id = repo.get_owner_id(conn)
    owner_course = make_course(conn, owner_id, curriculum)
    owner_lesson = make_lesson(conn, owner_id, owner_course)

    # Hazır içerik, kurs vitrine eklenene kadar özel kalır.
    with pytest.raises(LookupError):
        repo.get_showcase_lesson(conn, owner_lesson)
    with pytest.raises(ValueError):
        repo.set_showcase(conn, learner_id, course_id, True)
    # Doğrudan SQL ile bayrak yazılsa bile açık sorgular ziyaretçiyi dışarıda tutar.
    conn.execute("UPDATE courses SET is_showcase = true WHERE id = %s", (course_id,))
    with pytest.raises(LookupError):
        repo.get_showcase_lesson(conn, lesson_id)

    repo.set_showcase(conn, owner_id, owner_course, True)
    courses = {item["id"]: item for item in repo.list_showcase_courses(conn)}
    assert course_id not in courses
    item = courses[owner_course]
    assert set(item) == {"id", "title", "goal", "modules"}
    assert set(item["modules"][0]) == {"title", "lessons"}
    assert item["modules"][0]["lessons"][0] == {
        "id": owner_lesson, "title": curriculum.modules[0].lessons[0].title,
    }
    view = repo.get_showcase_lesson(conn, owner_lesson)
    assert set(view) == {"title", "summary", "blocks"}
    assert "correct_option" not in view["blocks"][1]
    assert all("explanation" not in option for option in view["blocks"][1]["options"])
    assert "rubric" not in view["blocks"][2]

    # Kurs yayında kalsa bile üretim durumuna göre dersin içeriğini gizle.
    repo.set_lesson_status(conn, owner_id, owner_lesson, "failed")
    with pytest.raises(LookupError):
        repo.get_showcase_lesson(conn, owner_lesson)
    repo.set_showcase(conn, owner_id, owner_course, False)
    assert owner_course not in {item["id"] for item in repo.list_showcase_courses(conn)}


def test_showcase_http_and_service_share_public_fields(conn, learner_id, course_id, lesson_id, curriculum, monkeypatch):
    """Vitrin kimlik istemez ve erteleme gerekçelerini yalnız yayındaki sahip kurslarında açar.

    Özel kursun ertelemesi kaydedilmiş ve dersi hazır olsa da yayın bayrağı
    kapalıyken kurs ve ders uçları 404 döndürür.
    """
    from fastapi.testclient import TestClient

    from dokuders.api import showcase
    from dokuders.api.main import create_api

    monkeypatch.setattr(showcase, "psycopg", SimpleNamespace(connect=lambda *args: nullcontext(conn)))
    monkeypatch.setattr(showcase, "get_pg_dsn", lambda: "test")
    monkeypatch.setattr(showcase, "_public_cache", {})
    owner = repo.get_owner_id(conn)
    deferred = [{"topic": "Kaynak tazeliği", "reason": "Bu konuyu sonraki adımda ele alacağız."}]
    public_course = make_course(conn, owner, Curriculum.model_validate(curriculum.model_dump() | {"deferred": deferred}))
    raw = conn.execute("SELECT deferred_topics FROM courses WHERE id = %s", (public_course,)).fetchone()
    assert raw["deferred_topics"] == deferred
    private_deferred = [{"topic": "Özel kaynak", "reason": "Sonraki çalışmaya bırakıldı."}]
    private_course = make_course(
        conn, owner, Curriculum.model_validate(curriculum.model_dump() | {"deferred": private_deferred}),
    )
    assert repo.get_course_tree(conn, owner, private_course)["deferred"] == private_deferred
    public_lesson = make_lesson(conn, owner, public_course)
    private_lesson = make_lesson(conn, owner, private_course)
    repo.set_showcase(conn, owner, public_course, True)
    repo.set_progress(conn, owner, public_lesson, "completed")
    conn.execute("UPDATE modules SET summary = 'Revizyon: iç not' WHERE course_id = %s", (public_course,))
    conn.execute("UPDATE courses SET is_showcase = true WHERE id = %s", (course_id,))

    client = TestClient(create_api("/dokuders/_api"))
    root = "/dokuders/_api/showcase"
    listed = {course["id"]: course for course in client.get(root).json()}
    assert public_course in listed and private_course not in listed and course_id not in listed
    assert "deferred" not in listed[public_course]
    private_response = client.get(f"{root}/{private_course}")
    assert private_response.status_code == 404
    assert private_response.json() == {"detail": "Vitrin kursu bulunamadı."}
    assert client.get(f"{root}/{private_course}/lessons/{private_lesson}").status_code == 404
    assert client.get(f"{root}/{course_id}").status_code == 404
    assert client.get(f"{root}/{public_course}/lessons/{private_lesson}").status_code == 404
    assert client.get(f"{root}/{public_course}/lessons/{lesson_id}").status_code == 404
    assert client.get(f"{root}/{private_course}/lessons/{public_lesson}").status_code == 404

    curriculum_view = client.get(f"{root}/{public_course}").json()
    assert curriculum_view == showcase.get_showcase_curriculum(public_course)
    assert set(curriculum_view) == {"id", "title", "goal", "glossary", "modules", "deferred"}
    assert curriculum_view["deferred"] == deferred
    assert curriculum_view["glossary"][0]["term"] == "Fixture"
    assert set(curriculum_view["modules"][0]) == {"title", "lessons"}
    assert "Revizyon" not in repr(curriculum_view)

    lesson_view = client.get(f"{root}/{public_course}/lessons/{public_lesson}").json()
    assert lesson_view == showcase.get_showcase_lesson(public_course, public_lesson)
    assert set(lesson_view) == {"title", "summary", "blocks"}
    assert "correct_option" not in lesson_view["blocks"][1]
    assert all(set(option) == {"text"} for option in lesson_view["blocks"][1]["options"])
    assert "rubric" not in lesson_view["blocks"][2]
    assert "Önceki denemede girdi karıştırıldı." not in repr(lesson_view)


def test_delete_learner_cascades_and_refuses_owner(conn, learner_id, course_id, lesson_id, curriculum, cipher):
    """Ziyaretçinin kayıtlarını siler ve yalnız onun kurslarının thread kimliklerini döndürür."""
    owner_id = repo.get_owner_id(conn)
    make_course(conn, owner_id, curriculum)
    make_course(conn, learner_id, curriculum, cipher=cipher)
    with pytest.raises(ValueError):
        repo.delete_learner(conn, owner_id)
    repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0, cipher=cipher)
    repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Bir test", cipher=cipher)

    # Olayın hem kurs hem ders yabancı anahtarı doluyken cascade yolunu çalıştır.
    thread_ids = conn.execute("SELECT thread_id FROM courses WHERE learner_id = %s", (learner_id,)).fetchall()
    lesson_threads = conn.execute(
        """SELECT courses.thread_id, lessons.id FROM courses JOIN modules ON modules.course_id = courses.id
           JOIN lessons ON lessons.module_id = modules.id WHERE courses.learner_id = %s""", (learner_id,),
    ).fetchall()
    assert set(repo.delete_learner(conn, learner_id)) == {row["thread_id"] for row in thread_ids} | {
        f"{row['thread_id']}:chat:{row['id']}" for row in lesson_threads
    }
    with pytest.raises(LookupError):
        repo.delete_learner(conn, learner_id)
    conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
    assert repo.events_since(conn, learner_id, 0, cipher=cipher) == []
    for query, record_id in [
        ("SELECT id FROM learners WHERE id = %s", learner_id),
        ("SELECT id FROM courses WHERE id = %s", course_id),
        ("SELECT id FROM lessons WHERE id = %s", lesson_id),
        ("SELECT id FROM quiz_attempts WHERE lesson_id = %s", lesson_id),
        ("SELECT id FROM exercise_submissions WHERE lesson_id = %s", lesson_id),
    ]:
        assert conn.execute(query, (record_id,)).fetchone() is None
    assert repo.get_owner_id(conn) == owner_id


def test_stale_visitor_ids(conn, learner_id):
    """Son görülme süresi eski ziyaretçileri bulur ve sahibi dışarıda tutar."""
    owner_id = repo.get_owner_id(conn)
    fresh = repo.get_or_create_visitor(conn, new_session_token())
    conn.execute(
        "UPDATE learners SET last_seen_at = clock_timestamp() - interval '3 days' WHERE id = ANY(%s)",
        ([learner_id, owner_id],),
    )
    threshold = timedelta(days=2)
    stale = repo.stale_visitor_ids(conn, threshold)
    assert learner_id in stale
    assert owner_id not in stale and fresh not in stale
    repo.touch_learner(conn, learner_id)
    assert learner_id not in repo.stale_visitor_ids(conn, threshold)
    with pytest.raises(LookupError):
        repo.delete_learner(conn, learner_id, older_than=threshold)


def test_retention_removes_eight_day_visitor_and_keeps_six_day_visitor_and_owner(conn, learner_id, course_id, cipher, monkeypatch):
    """TTL temizliği SQL satırlarıyla Store modelini, öğretme notunu ve checkpoint'i siler."""
    from langgraph.checkpoint.base import empty_checkpoint

    from dokuders.api import retention
    from dokuders.teaching_notes import NOTE_KEY, notes_namespace

    fresh = repo.get_or_create_visitor(conn, new_session_token())
    owner = repo.get_owner_id(conn)
    conn.execute("UPDATE learners SET last_seen_at = now() - interval '8 days' WHERE id = ANY(%s)", ([learner_id, owner],))
    conn.execute("UPDATE learners SET last_seen_at = now() - interval '6 days' WHERE id = %s", (fresh,))
    thread_id = conn.execute("SELECT thread_id FROM courses WHERE id = %s", (course_id,)).fetchone()["thread_id"]
    path_thread = f"{thread_id}:path"
    path_id = repo.create_learning_path(conn, learner_id, "Süresi dolmuş rota", path_thread, cipher=cipher)
    store, saver = InMemoryStore(), InMemorySaver()
    path_checkpoint = saver.put(
        {"configurable": {"thread_id": path_thread, "checkpoint_ns": ""}}, empty_checkpoint(), {}, {},
    )
    note_namespace = notes_namespace(learner_id)
    model_namespace = ("learner", str(learner_id))
    store.put(note_namespace, NOTE_KEY, {"content": "not"})
    store.put(model_namespace, "model", {})
    checkpoint = saver.put({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}, empty_checkpoint(), {}, {})
    monkeypatch.setattr(retention, "psycopg", SimpleNamespace(connect=lambda *args, **kwargs: nullcontext(conn)))
    monkeypatch.setattr(retention.config, "get_pg_dsn", lambda: "test")
    monkeypatch.setattr(retention.memory, "get_store", lambda: store)
    monkeypatch.setattr(retention.memory, "get_visitor_checkpointer", lambda: saver)

    retention.purge_stale_visitors()

    assert conn.execute("SELECT id FROM learners WHERE id = %s", (learner_id,)).fetchone() is None
    assert conn.execute("SELECT id FROM courses WHERE id = %s", (course_id,)).fetchone() is None
    assert repo.get_learner_kind(conn, fresh) == "visitor"
    assert repo.get_learner_kind(conn, owner) == "owner"
    assert store.get(note_namespace, NOTE_KEY) is None
    assert store.get(model_namespace, "model") is None
    assert saver.get(checkpoint) is None
    assert saver.get(path_checkpoint) is None
    assert conn.execute("SELECT id FROM learning_paths WHERE id = %s", (path_id,)).fetchone() is None


def test_visitor_creation_budget_leaves_existing_session_usable(conn, monkeypatch):
    """Yeni satır bütçesi dolduğunda mevcut ziyaretçi kimliğine erişim sürer."""
    from fastapi import HTTPException

    from dokuders.api import learner

    monkeypatch.setattr(learner, "psycopg", SimpleNamespace(connect=lambda *args: nullcontext(conn)))
    monkeypatch.setattr(learner.config, "get_pg_dsn", lambda: "test")
    monkeypatch.setattr(learner, "_limits", {})
    monkeypatch.setattr(learner, "_limit_minute", -1)
    monkeypatch.setattr(learner, "monotonic", lambda: 0)
    session = learner.start_visitor_session()
    visitor = learner.resolve_learner(session=session, visitor_key="sk-or-v1-test")
    for _ in range(29):
        learner.resolve_learner(session=learner.start_visitor_session(), visitor_key="sk-or-v1-test")
    with pytest.raises(HTTPException, match="429"):
        learner.resolve_learner(session=learner.start_visitor_session(), visitor_key="sk-or-v1-test")
    assert learner.resolve_learner(session=session, visitor_key="sk-or-v1-test").learner_id == visitor.learner_id


@pytest.mark.parametrize("key", [
    "openrouter_key", "openrouter_api_key", "access_token", "x-api-key", "Passwd",
    "bearer", "Authorization", "client_secret", "user_credential", "max_tokens",
    "api_key", "Api-Key", "TOKEN", "secret", "password", "token_count",
])
def test_log_event_rejects_secrets(key):
    """Üst düzeydeki ve iç içe nesnelerdeki gizli anahtarları bağlantı açmadan reddeder."""
    for payload in ({key: "deneme"}, {"headers": [{"data": {key: "deneme"}}]}):
        with pytest.raises(ValueError, match="gizli bilgi anahtarı"):
            repo.log_event(None, 1, "chat_question", payload)


def test_chat_question_redacts_secret(conn, learner_id, lesson_id, caplog, cipher):
    """Sohbet sorusunu korur ve anahtarı hem olay kaydından hem uyarıdan uzak tutar."""
    key = "sk-or-deneme_1234567890"
    event_id = repo.record_chat_question(conn, learner_id, lesson_id, f"{key} nasıl kullanılır?", cipher=cipher)
    [event] = repo.events_since(conn, learner_id, event_id - 1, cipher=cipher)
    assert event["payload"] == {"question": "[gizlendi] nasıl kullanılır?"}
    assert any(record.levelname == "WARNING" for record in caplog.records)
    assert key not in caplog.text


def test_payload_redacts_nested_secret_values(caplog):
    """İç içe dizilerdeki ve nesnelerdeki tüm eşleşmeleri yalnız kopyada gizler."""
    text = "Authorization nedir? Bearer deneme123456 ve sk-or-deneme_1234567890"
    payload = {"items": ({"text": text}, ["sk-deneme1234567890abcdefg"])}
    assert repo._sanitize_event_payload(payload) == {
        "items": [{"text": "Authorization nedir? [gizlendi] ve [gizlendi]"}, ["[gizlendi]"]],
    }
    assert payload["items"][0]["text"] == text
    assert any(record.levelname == "WARNING" for record in caplog.records)
    assert "deneme" not in caplog.text


def test_log_event_rejects_lesson_from_another_course(conn, learner_id, lesson_id, curriculum, cipher):
    """Aynı öğrenciye ait olsa bile başka bir kursun dersini olaya bağlamaz."""
    other_course = make_course(conn, learner_id, curriculum, cipher=cipher)
    with pytest.raises(ValueError, match="Ders"):
        repo.log_event(conn, learner_id, "chat_question", {}, course_id=other_course, lesson_id=lesson_id, cipher=cipher)


def test_refresh_scopes_watermarks_models_and_evidence(committed_learner_events):
    """Bir öğrencinin olayları diğerinin modelini veya kanıtlarını değiştirmez."""
    conn, learner_id, _, store, cipher = committed_learner_events
    other_token = new_session_token()
    other_id = repo.get_or_create_visitor(conn, other_token)
    other_cipher = LearnerCipher(derive_keys(other_token)[1], other_id)
    try:
        first = repo.log_event(conn, learner_id, "quiz_attempt", {
            "is_correct": True, "attempt_no": 1, "concepts": ["Fixture"],
        }, cipher=cipher)
        second = repo.log_event(conn, other_id, "chat_question", {"question": "Mock nedir?"}, cipher=other_cipher)

        def foreign_evidence(model, events):
            """Başka öğrencinin gerçek olayını kanıt olarak sunar."""
            assert [event["id"] for event in events] == [second]
            return ProfileUpdate(add=[{"kind": "goal", "text": "Test", "confidence": 0.8, "evidence": [first]}])

        a = refresh_learner_model(conn, store, learner_id, cipher=cipher)
        b = refresh_learner_model(conn, store, other_id, foreign_evidence, cipher=other_cipher)
        assert a.concepts["fixture"].evidence == [first]
        assert a.last_event_id == first
        assert b.concepts == {} and b.observations == [] and b.last_event_id == second

        third = repo.log_event(conn, learner_id, "chat_question", {"question": "Fixture nedir?"}, cipher=cipher)
        assert refresh_learner_model(conn, store, learner_id, cipher=cipher).last_event_id == third
        assert refresh_learner_model(conn, store, other_id, cipher=other_cipher) == b
        delete_learner_memory(store, learner_id)
        assert get_learner_model(conn, store, learner_id, cipher=cipher) == LearnerModel()
        assert get_learner_model(conn, store, other_id, cipher=other_cipher) == b
    finally:
        repo.delete_learner(conn, other_id)


def test_refresh_imports_background_claims_and_preserves_locks(committed_learner_events):
    """İkinci özgeçmiş eski beyanı emekliye ayırır ve öğrenci düzeltmesini korur."""
    conn, learner_id, _, store, cipher = committed_learner_events
    repo.log_event(conn, learner_id, "quiz_attempt", {
        "is_correct": True, "attempt_no": 1, "concepts": ["dbt"],
    }, cipher=cipher)
    def initial_reflection(model, events):
        """İlk quizin yansıtma konumunu özgeçmişten önce ilerletir."""
        return ProfileUpdate()

    baseline = refresh_learner_model(conn, store, learner_id, initial_reflection, cipher=cipher)
    old = BackgroundSummary(
        headline="Veri uzmanı", roles=[{"title": "Analist", "years": None}],
        claimed_skills=[{"name": "dbt", "years": 2, "level": None}],
        tools=["dbt"], languages=["Türkçe"],
    )

    def unexpected_reflection(model, events):
        """Yalnız özgeçmiş içeren grubun yansıtıcıya verilmediğini doğrular."""
        pytest.fail("Özgeçmiş için yansıtma çalıştı.")

    first_id = repo.record_background_import(conn, learner_id, old, cipher=cipher)
    [event] = repo.events_since(conn, learner_id, baseline.last_event_id, cipher=cipher)
    assert event["kind"] == "background_imported" and event["payload"] == old.model_dump(mode="json")
    first = refresh_learner_model(conn, store, learner_id, unexpected_reflection, cipher=cipher)
    role, skill = first.observations
    assert [role.text, skill.text] == ["Beyan: Analist", "Beyan: dbt, 2 yıl"]
    assert all(
        item.kind == "background" and item.confidence == 0.5 and item.evidence == [first_id]
        for item in first.observations
    )
    assert "Öğrencinin beyanı (doğrulanmadı)" in context_for_prompt(first)
    assert first.concepts == baseline.concepts

    # Aynı gruptaki düzeltme, onu izleyen aktarımın emekliye ayırmasından korunur.
    correction = repo.log_event(conn, learner_id, "learner_correction", {
        "action": "edit", "observation_id": role.id, "text": "Beyan: Veri analisti",
    }, cipher=cipher)
    new = BackgroundSummary(
        headline="Mühendis", roles=[], claimed_skills=[{"name": "SQL", "years": 4, "level": None}],
        tools=[], languages=[],
    )
    second_id = repo.record_background_import(conn, learner_id, new, cipher=cipher)
    second = refresh_learner_model(conn, store, learner_id, cipher=cipher)
    kept, retired, added = second.observations
    assert kept.locked_by_learner and kept.status == "active" and kept.evidence == [first_id, correction]
    assert kept.text == "Beyan: Veri analisti"
    assert retired.status == "retired" and retired.id == skill.id and retired.evidence == [first_id]
    assert added.text == "Beyan: SQL, 4 yıl" and added.evidence == [second_id]
    assert second.concepts == baseline.concepts and second.last_event_id == second_id


@pytest.mark.parametrize("operation", [
    "create_course", "save_course_brief", "save_curriculum", "approve_course", "save_lesson_content",
    "set_lesson_status", "record_quiz_attempt", "add_exercise_submission",
    "save_exercise_feedback", "record_grilling_answer", "record_chat_question",
    "record_background_import", "log_event", "set_progress",
])
def test_visitor_writes_require_cipher(conn, learner_id, course_id, lesson_id, curriculum, cipher, operation):
    """İçerik yazan veya olay üreten ziyaretçi işlemleri anahtarsız çalışmaz."""
    content = repo.get_lesson_content(conn, learner_id, lesson_id, cipher=cipher)
    submission = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Cevap", cipher=cipher)
    summary = BackgroundSummary(headline="Beyan", roles=[], claimed_skills=[], tools=[], languages=[])
    calls = {
        "create_course": ((), {
            "title": "Başlık", "goal": "Hedef", "source_slug": "dbt",
            "thread_id": f"f06-required-{uuid4()}", "embedding_model": "test-model",
        }),
        "save_course_brief": ((course_id, CourseBrief(
            title="Test", goal="Birim testleri", source_slug="dbt", level="orta", level_basis="asked",
            scope_include=[{"section": "Testler", "title": "Birim testleri", "url": "https://docs.example.org/tests"}],
            scope_exclude=[], not_in_docs=[], answers=[],
        )), {}),
        "save_curriculum": ((course_id, curriculum), {}),
        "approve_course": ((course_id,), {}),
        "save_lesson_content": ((lesson_id, content), {}),
        "set_lesson_status": ((lesson_id, "generating"), {}),
        "record_quiz_attempt": ((lesson_id, 1, 0), {}),
        "add_exercise_submission": ((lesson_id, 2, "Cevap"), {}),
        "save_exercise_feedback": ((submission, "partial", "Geri bildirim"), {}),
        "record_grilling_answer": ((course_id, "Soru", "Cevap"), {}),
        "record_chat_question": ((lesson_id, "Soru"), {}),
        "record_background_import": ((summary,), {}),
        "log_event": (("chat_question", {"question": "Soru"}), {}),
        "set_progress": ((lesson_id, "completed"), {}),
    }
    # Geçerli çağrıdaki tek eksik şifreleyici olmalı.
    args, kwargs = calls[operation]
    with pytest.raises(ValueError, match="Ziyaretçi verisi şifresiz yazılamaz"):
        getattr(repo, operation)(conn, learner_id, *args, **kwargs)


def test_cipher_policy_on_reads_and_writes(conn, learner_id, course_id, lesson_id, cipher):
    """Eksik şifreleyiciyi, sahip için şifreleyiciyi ve farklı öğrenci bağını reddeder."""
    owner_id = repo.get_owner_id(conn)
    # Olay sayfası boş olsa da öğrencinin türü denetlenir.
    for method, args in (
        (repo.get_course_tree, (course_id,)),
        (repo.learner_course_history, ()),
        (repo.get_lesson_content, (lesson_id,)),
        (repo.events_since, (0, 0)),
    ):
        with pytest.raises(ValueError, match="Ziyaretçi verisi şifresiz okunamaz"):
            method(conn, learner_id, *args)
        with pytest.raises(ValueError, match="başka bir öğrenci"):
            method(conn, learner_id, *args, cipher=LearnerCipher(bytes(32), owner_id))

    with pytest.raises(ValueError, match="başka bir öğrenci"):
        repo.record_chat_question(conn, learner_id, lesson_id, "Soru", cipher=LearnerCipher(bytes(32), owner_id))
    owner_cipher = LearnerCipher(bytes(32), owner_id)
    with pytest.raises(ValueError, match="Sahip verisi"):
        repo.log_event(conn, owner_id, "chat_question", {"question": "Soru"}, cipher=owner_cipher)
    with pytest.raises(ValueError, match="Sahip verisi"):
        repo.events_since(conn, owner_id, 0, cipher=owner_cipher)
    with pytest.raises(DecryptError):
        repo.events_since(conn, learner_id, 0, cipher=LearnerCipher(bytes(32), learner_id))
    with pytest.raises(ValueError, match="başka bir öğrenci"):
        repo.events_since(conn, -1, 0, cipher=cipher)

    # Serbest metin, geçersiz metadata değeri olarak SQL'e gönderilmemeli.
    marker = "GIZLI_ISARET_42"
    submission = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Cevap", cipher=cipher)
    for method, args in (
        (repo.set_lesson_status, (lesson_id, marker)),
        (repo.set_progress, (lesson_id, marker)),
        (repo.save_exercise_feedback, (submission, marker, "Geri bildirim")),
    ):
        with pytest.raises(ValueError, match="geçersiz") as error:
            method(conn, learner_id, *args, cipher=cipher)
        assert marker not in str(error.value)

    # Anahtar adı denetimi şifrelemeden önce çalışmalı.
    with pytest.raises(ValueError, match="gizli bilgi anahtarı"):
        repo.log_event(conn, learner_id, "chat_question", {"api_key": "sır"}, cipher=cipher)


def _learner_row_dump(conn, learner_id):
    """Öğrenciye bağlı tüm F06 satırlarını tablo adıyla ve ham JSON olarak döndürür.

    Alt tabloları gerçek yabancı anahtarlarıyla seçmek, işaretin doğrudan
    learner_id sütunu olmayan tablolarda da aranmasını sağlar.

    Args:
        conn: Açık PostgreSQL bağlantısı.
        learner_id: Satırları dökülecek öğrenci.

    Returns:
        Tablo adları ve değiştirilmemiş satır JSON metinleri.
    """
    # Her tablo için gerçek satırı row_to_json ile serileştir.
    return conn.execute(
        """
        WITH learner_courses AS (SELECT id FROM courses WHERE learner_id = %(id)s),
             learner_modules AS (SELECT id FROM modules WHERE course_id IN (SELECT id FROM learner_courses)),
             learner_lessons AS (SELECT id FROM lessons WHERE module_id IN (SELECT id FROM learner_modules))
        SELECT 'learners' AS table_name, row_to_json(t)::text AS data FROM learners AS t WHERE id = %(id)s
        UNION ALL SELECT 'courses', row_to_json(t)::text FROM courses AS t WHERE learner_id = %(id)s
        UNION ALL SELECT 'modules', row_to_json(t)::text FROM modules AS t
            WHERE id IN (SELECT id FROM learner_modules)
        UNION ALL SELECT 'lessons', row_to_json(t)::text FROM lessons AS t
            WHERE id IN (SELECT id FROM learner_lessons)
        UNION ALL SELECT 'glossary', row_to_json(t)::text FROM glossary AS t
            WHERE course_id IN (SELECT id FROM learner_courses)
        UNION ALL SELECT 'progress', row_to_json(t)::text FROM progress AS t
            WHERE lesson_id IN (SELECT id FROM learner_lessons)
        UNION ALL SELECT 'quiz_attempts', row_to_json(t)::text FROM quiz_attempts AS t
            WHERE lesson_id IN (SELECT id FROM learner_lessons)
        UNION ALL SELECT 'exercise_submissions', row_to_json(t)::text FROM exercise_submissions AS t
            WHERE lesson_id IN (SELECT id FROM learner_lessons)
        UNION ALL SELECT 'learning_events', row_to_json(t)::text FROM learning_events AS t WHERE learner_id = %(id)s
        """,
        {"id": learner_id},
    ).fetchall()


def test_encrypted_visitor_flow_matches_plaintext_owner(committed_learner_events):
    """Ziyaretçinin ham satırlarını, açık okumaları ve sahip ile hakimiyet eşitliğini sınar.

    Aynı içerik ve cevapları iki öğrenciyle çalıştırmak, şifrelemenin
    değerlendirme sonucunu değiştirmediğini gerçek commit sonrası gösterir.

    Args:
        committed_learner_events: Autocommit bağlantısı, ziyaretçi ve geçici Store.
    """
    conn, visitor_id, _, store, visitor_cipher = committed_learner_events
    owner_id = repo.get_owner_id(conn)
    marker = "GIZLI_ISARET_42"
    url = f"https://docs.example.org/{marker}"
    curriculum = Curriculum.model_validate({
        "modules": [{
            "title": marker, "summary": marker, "page_urls": [url],
            "lessons": [{"title": marker, "objective": marker}],
        }],
        "glossary": [
            {"term": term, "explanation": marker, "source_url": url}
            for term in (marker, "Input", "Output")
        ],
    })
    brief = CourseBrief(
        title=marker, goal=marker, level="orta", level_basis="asked", source_slug="dbt",
        scope_include=[{"section": marker, "title": marker, "url": url}],
        scope_exclude=[marker], not_in_docs=[marker], answers=[{"question": marker, "answer": marker}],
    )
    sources = [{"url": url, "heading": marker}]
    content = LessonContent.model_validate({
        "title": marker, "summary": marker, "blocks": [
            {"type": "explanation", "markdown": marker, "sources": sources},
            {"type": "quiz", "question": marker, "correct_option": 0, "concepts": [marker], "sources": sources,
             "options": [{"text": "Girdi", "explanation": marker}, {"text": "Çıktı", "explanation": marker}]},
            {"type": "exercise", "prompt": marker, "rubric": marker, "concepts": [marker], "sources": sources},
        ],
    })
    background = BackgroundSummary(
        headline=marker, roles=[{"title": marker, "years": None}], claimed_skills=[], tools=[], languages=[],
    )

    # Sahibin önceki olaylarını geçici modele katma ve yalnız test kursunu sil.
    baseline = conn.execute(
        "SELECT COALESCE(max(id), 0) AS id FROM learning_events WHERE learner_id = %s", (owner_id,),
    ).fetchone()["id"]
    put_learner_model(conn, store, owner_id, LearnerModel(last_event_id=baseline))
    owner_course = None
    results = []
    try:
        for learner_id, kind, cipher in ((visitor_id, "visitor", visitor_cipher), (owner_id, "owner", None)):
            course_id = repo.create_course(
                conn, learner_id, title=marker, goal=marker, level=marker, scope_report={"report": marker},
                source_slug="dbt", thread_id=f"f06-encryption-{uuid4()}", embedding_model="test-model", cipher=cipher,
            )
            if kind == "owner":
                owner_course = course_id
            # Brief ayrı bir AAD konumunda saklanır ve tamamlanma aşaması yerinde kalır.
            repo.save_course_brief(conn, learner_id, course_id, brief, cipher=cipher)
            grilling = repo.get_course_grilling(conn, learner_id, course_id, cipher=cipher)
            assert grilling["status"] == "grilling" and grilling["brief"] == brief.model_dump()
            raw_brief = conn.execute("SELECT brief FROM courses WHERE id = %s", (course_id,)).fetchone()["brief"]
            assert is_sealed(raw_brief) == (kind == "visitor")
            repo.save_curriculum(conn, learner_id, course_id, curriculum, cipher=cipher)
            repo.approve_course(conn, learner_id, course_id, cipher=cipher)
            tree = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)
            module = tree["modules"][0]
            lesson_id = module["lessons"][0]["id"]
            repo.save_lesson_content(conn, learner_id, lesson_id, content, marker, cipher=cipher)
            quiz = [repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, choice, cipher=cipher) for choice in (1, 0)]
            submission = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, marker, cipher=cipher)
            misconception = f"{marker}_YANILGI"
            repo.save_exercise_feedback(
                conn, learner_id, submission, "partial", marker, misconception=misconception, cipher=cipher,
            )
            chat = repo.record_chat_question(conn, learner_id, lesson_id, marker, cipher=cipher)
            if kind == "visitor":
                repo.record_background_import(conn, learner_id, background, cipher=cipher)
            model = refresh_learner_model(conn, store, learner_id, cipher=cipher)
            results.append((quiz, model.concepts[marker.lower()].model_dump(include={"credit", "attempts", "score"})))

            # Aynı işaret açık okumalarda ve yalnız sahibin ham içerik satırlarında görünür.
            assert (tree["title"], tree["goal"], tree["level"], tree["scope_report"]) == (
                marker, marker, "orta", {"report": marker},
            )
            assert tree["brief"] == brief.model_dump()
            assert (module["title"], module["summary"], module["page_urls"], module["lessons"][0]["title"]) == (
                marker, marker, [url], marker,
            )
            assert {field: tree["glossary"][0][field] for field in ("term", "explanation", "source_url")} == {
                "term": marker, "explanation": marker, "source_url": url,
            }
            assert repo.get_lesson_content(conn, learner_id, lesson_id, cipher=cipher) == content
            events = repo.events_since(conn, learner_id, chat - 1, cipher=cipher)
            assert events[0]["payload"] == {"question": marker}
            feedback_event = next(
                event for event in repo.events_since(conn, learner_id, baseline if kind == "owner" else 0, cipher=cipher)
                if event["kind"] == "exercise_feedback" and event["lesson_id"] == lesson_id
            )
            assert feedback_event["payload"]["misconception"] == misconception
            evaluated = repo.get_exercise_evaluations(conn, learner_id, lesson_id, cipher=cipher)
            assert evaluated[2] == {"submitted": True, "evaluation": "done", "verdict": "partial", "feedback": marker}
            assert get_learner_model(conn, store, learner_id, cipher=cipher) == model
            raw_store = store.get(("learner", str(learner_id)), "model").value
            rows = _learner_row_dump(conn, learner_id)
            marked_tables = {row["table_name"] for row in rows if marker in row["data"]}
            if kind == "visitor":
                assert events[1]["payload"] == background.model_dump(mode="json")
                assert any(marker in observation.text for observation in model.observations)
                assert marker not in repr(raw_store) and not marked_tables
                with pytest.raises(ValueError, match="şifresiz okunamaz"):
                    refresh_learner_model(conn, store, learner_id)
                assert {row["table_name"] for row in rows} == {
                    "learners", "courses", "modules", "lessons", "glossary", "progress",
                    "quiz_attempts", "exercise_submissions", "learning_events",
                }
            else:
                assert marker in repr(raw_store)
                assert marked_tables == {"courses", "modules", "lessons", "glossary", "exercise_submissions", "learning_events"}

        assert results[0] == results[1]
        quiz, mastery = results[0]
        assert [attempt["is_correct"] for attempt in quiz] == [False, True]
        assert mastery == {"credit": 1.0, "attempts": 3, "score": 0.4}
    finally:
        if owner_course is not None:
            with conn.transaction():
                conn.execute("DELETE FROM learning_events WHERE learner_id = %s AND course_id = %s", (owner_id, owner_course))
                conn.execute("DELETE FROM courses WHERE learner_id = %s AND id = %s", (owner_id, owner_course))


def test_visitor_memory_routing_uses_db_kind(conn, learner_id):
    """Ziyaretçinin Store yazısı şifre ister ve checkpoint deposu bellekte kalır."""
    store = InMemoryStore()
    model = LearnerModel()
    with pytest.raises(ValueError, match="şifresiz yazılamaz"):
        put_learner_model(conn, store, learner_id, model)
    with pytest.raises(TypeError, match="kind"):
        put_learner_model(conn, store, learner_id, model, kind="owner")
    assert store.get(("learner", str(learner_id)), "model") is None
    saver = checkpointer_for(conn, learner_id)
    assert isinstance(saver, InMemorySaver)
    assert checkpointer_for(conn, learner_id) is saver


def test_lesson_ciphertext_cannot_be_opened_as_scope_report(conn, learner_id, course_id, lesson_id, cipher):
    """Ders içeriği kapsam raporu sütununa taşınırsa şifre doğrulaması başarısız olur."""
    conn.execute(
        "UPDATE courses SET scope_report = (SELECT content FROM lessons WHERE id = %s) WHERE id = %s",
        (lesson_id, course_id),
    )
    with pytest.raises(DecryptError):
        repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)


def test_invalid_sealed_lesson_hides_content(conn, learner_id, lesson_id, cipher):
    """Şifreli ders şemaya uymadığında okuma ve quiz hataları içeriği gizler."""
    marker = "GIZLI_ISARET_42"
    invalid = Jsonb(cipher.seal_json({"blocks": [marker]}, "lessons.content"))
    conn.execute("UPDATE lessons SET content = %s WHERE id = %s", (invalid, lesson_id))
    for operation, args in ((repo.get_lesson_content, ()), (repo.record_quiz_attempt, (0, 0))):
        with pytest.raises(ValueError) as error:
            operation(conn, learner_id, lesson_id, *args, cipher=cipher)
        assert str(error.value) == "ziyaretçi içeriği doğrulanamadı"
        assert marker not in str(error.value)
        assert error.value.__suppress_context__


def test_invalid_background_event_hides_content(committed_learner_events):
    """Şifreli özgeçmiş olayı şemaya uymadığında hata içeriği gizler."""
    conn, learner_id, _, store, cipher = committed_learner_events
    marker = "GIZLI_ISARET_42"
    repo.log_event(conn, learner_id, "background_imported", {"roles": marker}, cipher=cipher)
    with pytest.raises(ValueError) as error:
        refresh_learner_model(conn, store, learner_id, cipher=cipher)
    assert str(error.value) == "ziyaretçi içeriği doğrulanamadı"
    assert marker not in str(error.value)
    assert error.value.__suppress_context__


def test_f07_discovers_source_and_reuses_recorded_answer(committed_learner_events):
    """Otomatik kaynak bağlamasını ve tekrarlanan cevabın tek olay olmasını sınar."""
    conn, learner_id, _, _, cipher = committed_learner_events
    thread_id = str(uuid4())
    course_id = repo.create_course(
        conn, learner_id, title="Yeni kurs", goal="Birim testi öğrenmek", source_slug=None,
        thread_id=thread_id, embedding_model="test", cipher=cipher,
    )

    # Aynı soru numarası aynı cevabı yeniden yazmaz, farklı cevabı reddeder.
    kwargs = {"cipher": cipher, "number": 1, "thread_id": thread_id}
    first = repo.record_grilling_answer(conn, learner_id, course_id, "Seviye?", "Orta", **kwargs)
    assert repo.record_grilling_answer(conn, learner_id, course_id, "Seviye?", "Orta", **kwargs) == first
    with pytest.raises(ValueError, match="zaten kaydedildi"):
        repo.record_grilling_answer(conn, learner_id, course_id, "Seviye?", "İleri", **kwargs)

    # Başka bir bağlantı çalışmayı görür; bağlantı kapanınca işaret kendiliğinden geçersiz olur.
    new_thread = str(uuid4())
    with psycopg.connect(os.environ["TEST_PG_DSN"], autocommit=True, connect_timeout=2) as runner:
        repo.set_grilling_runner(runner, learner_id, course_id, thread_id, running=True, restart_thread=new_thread)
        assert repo.get_course_grilling(conn, learner_id, course_id, cipher=cipher)["running"]
    restarted = repo.get_course_grilling(conn, learner_id, course_id, cipher=cipher)
    assert restarted["thread_id"] == new_thread and not restarted["running"]
    assert repo.grilling_answers(conn, learner_id, course_id, new_thread, cipher=cipher) == []
    assert repo.grilling_answers(conn, learner_id, course_id, thread_id, cipher=cipher)[0]["id"] == first
    assert repo.record_grilling_answer(
        conn, learner_id, course_id, "Seviye?", "İleri", **(kwargs | {"thread_id": new_thread}),
    ) != first

    # Kaynaksız başlayan kurs, yalnız kayıtlı kaynak içeren brief ile bağlanır.
    assert repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)["source_id"] is None
    brief = CourseBrief(
        title="Birim testi", goal="Birim testi öğrenmek", source_slug="dbt", level="orta", level_basis="asked",
        scope_include=[{"section": "Testler", "title": "Birim testleri", "url": "https://docs.example.org/tests"}],
        scope_exclude=[], not_in_docs=[], answers=[{"question": "Seviye?", "answer": "İleri"}],
    )
    repo.save_course_brief(conn, learner_id, course_id, brief, cipher=cipher)
    tree = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)
    assert tree["source_id"] == conn.execute("SELECT id FROM sources WHERE slug = 'dbt'").fetchone()["id"]
    assert tree["status"] == "grilling" and tree["brief"] == brief.model_dump()


def test_background_endpoint_only_persists_sealed_summary(monkeypatch, committed_learner_events, caplog):
    """Özgeçmiş yüklemesinde gerçek DB satırları ve Store'da ham metin bulunmadığını sınar."""
    from fastapi.testclient import TestClient

    from dokuders.api import background, courses, learner, main
    from dokuders.config import ALLOWED_LLMS

    conn, learner_id, _, store, cipher = committed_learner_events
    ctx = learner.LearnerContext(learner_id, "visitor", cipher, ALLOWED_LLMS[0], "test-byo")
    raw_marker = "HAM_OZGECMIS_ISARETI"
    summary_marker = "BEYAN_OZET_ISARETI"
    summary = BackgroundSummary(
        headline=summary_marker, roles=[{"title": summary_marker, "years": 2}],
        claimed_skills=[], tools=[], languages=[],
    )

    class FakeModel:
        """Gerçek özet şemasıyla çağrılan çevrimdışı modeldir."""

        def with_structured_output(self, schema, method):
            """İsteğin sağlayıcıya yapılandırılmış çıktı istediğini doğrular."""
            assert schema is BackgroundSummary and method == "json_schema"
            return self

        def invoke(self, messages):
            """Ham işareti okuyup yalnız ayrı özet işaretini döndürür."""
            assert raw_marker in messages[-1][1]
            return summary

    # HTTP ve bellek akışı gerçek, yalnız LLM ve bağlantı edinimi sahtedir.
    monkeypatch.setitem(main.app.dependency_overrides, learner.get_learner_context, lambda: ctx)
    monkeypatch.setattr(courses, "learner_connection", lambda ctx: nullcontext(conn))
    monkeypatch.setattr(courses.memory, "get_store", lambda: store)
    monkeypatch.setattr(background, "make_llm", lambda ctx: FakeModel())
    response = TestClient(main.app).post("/learner/background", json={"text": raw_marker})
    assert response.status_code == 200 and response.json() == summary.model_dump()
    assert raw_marker not in response.text and raw_marker not in caplog.text

    # Ham satırlar yalnız şifreli özet taşır; doğru anahtarla özet geri okunur.
    rows = _learner_row_dump(conn, learner_id)
    assert all(raw_marker not in row["data"] and summary_marker not in row["data"] for row in rows)
    event = conn.execute(
        "SELECT payload FROM learning_events WHERE learner_id = %s AND kind = 'background_imported'", (learner_id,),
    ).fetchone()
    assert is_sealed(event["payload"])
    assert cipher.open_json(event["payload"], "learning_events.payload") == summary.model_dump()
    item = store.get(("learner", str(learner_id)), "model")
    assert is_sealed(item.value) and raw_marker not in repr(item.value)
    model = get_learner_model(conn, store, learner_id, cipher=cipher)
    assert any(summary_marker in value.text for value in model.observations)
    assert raw_marker not in model.model_dump_json()


@pytest.mark.parametrize("fail_approval", [False, True])
def test_f08_approval_transaction_and_sealing(monkeypatch, committed_learner_events, fail_approval):
    """HITL onayı, kapsam ve müfredatı birlikte açar ve ziyaretçi olayını şifreler."""
    from fastapi.testclient import TestClient
    from test_f08 import CURRICULUM, OTHER, REPORT, ScriptedDesign, calls

    from dokuders.agents.course import design
    from dokuders.agents.course.progress import ProgressBoard
    from dokuders.api import courses, learner, main
    from dokuders.lessons.schemas import ScopeReport

    conn, learner_id, course_id, _, cipher = committed_learner_events
    monkeypatch.setenv("PG_DSN", os.environ["TEST_PG_DSN"])
    monkeypatch.setattr(design, "DESIGN_SYSTEM_PROMPT", "Müfredatı öner.")
    monkeypatch.setattr(design, "load_skill_prompt", lambda path: "Tek bir tasarım görevi.")
    monkeypatch.setattr(courses, "design_progress", ProgressBoard())
    model = ScriptedDesign(messages=iter(()), custom_script=[("main", calls("propose_curriculum", "approve"))],
                           custom_seen=[])
    monkeypatch.setattr(courses, "make_llm", lambda ctx: model)
    ctx = learner.LearnerContext(learner_id, "visitor", cipher, "offline", "GİZLİ_API_ANAHTARI")
    deferred = [{"topic": "GIZLI_ERTELENEN_KONU_42", "reason": "Bu konuyu GIZLI_GEREKCE_42 nedeniyle sonraya bıraktım."}]
    report = ScopeReport.model_validate(REPORT | {"covered": [
        *REPORT["covered"], {"topic": deferred[0]["topic"], "pages": [OTHER], "evidence": [OTHER["title"]]},
    ]})
    api = main.create_api()
    api.dependency_overrides[learner.get_learner_context] = lambda: ctx
    client = TestClient(api)
    brief = CourseBrief(
        title="Birim testi", goal="Birim testi öğrenmek", source_slug="dbt", level="orta", level_basis="asked",
        scope_include=[REPORT["covered"][0]["pages"][0]], scope_exclude=[], not_in_docs=[], answers=[],
    )
    repo.save_course_brief(conn, learner_id, course_id, brief, cipher=cipher)
    with pytest.raises(ValueError, match="şifresiz yazılamaz"):
        repo.save_scope_report(conn, learner_id, course_id, report)

    workers = []
    real_thread = courses.Thread

    def start_thread(*args, **kwargs):
        """Arka plan işine test sonunda güvenle join edebilmek için referans tutar."""
        worker = real_thread(*args, **kwargs)
        workers.append(worker)
        return worker

    def reject_approval(*args, **kwargs):
        """İlk iki yazıdan sonra bir hata oluşturup dış transaction'ı sınar."""
        raise RuntimeError("GİZLİ_HATA")

    ingestions = []
    monkeypatch.setattr(courses, "Thread", start_thread)
    monkeypatch.setattr(courses, "ingest_course_pages", lambda *args: ingestions.append(args[1]) or True)
    if fail_approval:
        monkeypatch.setattr(repo, "approve_course", reject_approval)
    course = repo.get_course_grilling(conn, learner_id, course_id, cipher=cipher)
    graph, run = courses.design_graph(conn, ctx, course_id, course)
    try:
        # Taslak kanallarını doldur ve gerçek HITL kesintisinde bekle.
        graph.invoke({
            "messages": [("human", "Öner")], "scope_report": report.model_dump(),
            "curriculum": CURRICULUM | {"deferred": deferred},
        }, config=run)
        assert courses.pending_proposal(graph.get_state(run).interrupts)
        proposal = client.get(f"/courses/{course_id}/design").json()
        assert proposal["status"] == "proposal" and proposal["curriculum"]["deferred"] == deferred
        feedback = "GIZLI_KARAR_ISARETI_42"
        request = courses.DecisionRequest(decision="approve", proposal_number=1, message=feedback)
        assert courses.course_design_decision(course_id, request, ctx) == {"status": "designing"}
        workers[0].join(10)
        assert not workers[0].is_alive()

        row = conn.execute(
            "SELECT payload FROM learning_events WHERE course_id = %s AND kind = 'curriculum_decision'", (course_id,),
        ).fetchone()
        assert is_sealed(row["payload"]) and feedback not in str(row["payload"])
        assert cipher.open_json(row["payload"], "learning_events.payload") == {
            "decision": "approve", "message": feedback,
        }
        stored = conn.execute(
            "SELECT status, scope_report, deferred_topics FROM courses WHERE id = %s", (course_id,),
        ).fetchone()
        tree = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)
        if fail_approval:
            assert stored == {"status": "grilling", "scope_report": None, "deferred_topics": None}
            assert tree["modules"] == [] and tree["deferred"] == [] and not ingestions
        else:
            assert stored["status"] == "active" and is_sealed(stored["scope_report"])
            assert REPORT["covered"][0]["topic"] not in str(stored["scope_report"])
            raw_course = repr(stored)
            assert deferred[0]["topic"] not in raw_course and deferred[0]["reason"] not in raw_course
            assert cipher.open_json(stored["deferred_topics"], "courses.deferred_topics") == deferred
            assert tree["deferred"] == deferred and "deferred_topics" not in tree
            assert client.get(f"/courses/{course_id}").json()["deferred"] == deferred
            assert tree["scope_report"] == report.model_dump()
            assert tree["modules"][0]["title"] == CURRICULUM["modules"][0]["title"]
            assert tree["modules"][0]["lessons"][0]["progress_status"] == "not_started"
            assert ingestions == [course_id]
    finally:
        for worker in workers:
            worker.join(10)
        graph.checkpointer.delete_thread(run["configurable"]["thread_id"])


def test_f09_visitor_interactions_in_postgres(conn, learner_id, course_id, lesson_id, cipher, monkeypatch):
    """Şema göçünü, quiz kilidini ve ziyaretçi tahmininin gerçek DB kaydını sınar."""
    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    ctx = LearnerContext(learner_id, "visitor", cipher, "test-model", "test-key")
    monkeypatch.setattr(lessons, "learner_connection", lambda ctx: nullcontext(conn))
    # Test tek bağlantıyı paylaştırır; arka plan değerlendirme thread'i aynı bağlantıyı eşzamanlı kullanamaz.
    started_evaluations = []
    monkeypatch.setattr(lessons, "_start_evaluation", lambda *args: started_evaluations.append(args[1:]) or True)
    refreshed = []
    monkeypatch.setattr(lessons.memory, "get_store", lambda: None)
    monkeypatch.setattr(lessons.memory, "refresh_learner_model", lambda *a, **kw: refreshed.append(a[2]))
    content = repo.get_lesson_content(conn, learner_id, lesson_id, cipher=cipher).model_dump()
    marker = "TAHMİN_DB_İŞARETÇİSİ"
    source = content["blocks"][0]["sources"]
    content["blocks"].append({
        "type": "code", "language": "python", "code": "x = 1", "predict_prompt": "x nedir?",
        "explanation": "Sonuç bir.", "sources": source,
    })
    repo.save_lesson_content(conn, learner_id, lesson_id, LessonContent.model_validate(content), cipher=cipher)
    assert lessons.get_lesson(course_id, lesson_id, ctx)["progress"] == "in_progress"
    wrong = lessons.answer_quiz(course_id, lesson_id, lessons.QuizRequest(block_index=1, chosen_option=1), ctx)
    assert wrong["is_correct"] is False and "correct_option" not in wrong
    correct = lessons.answer_quiz(course_id, lesson_id, lessons.QuizRequest(block_index=1, chosen_option=0), ctx)
    assert correct["is_correct"] and correct["attempt_no"] == 2
    with pytest.raises(lessons.HTTPException) as error:
        lessons.answer_quiz(course_id, lesson_id, lessons.QuizRequest(block_index=1, chosen_option=1), ctx)
    assert error.value.status_code == 409
    for _ in range(2):
        lessons.submit_exercise(course_id, lesson_id, lessons.ExerciseRequest(block_index=2, answer="Bir test."), ctx)
    assert refreshed == [learner_id]
    assert lessons.get_lesson(course_id, lesson_id, ctx)["progress"] == "completed"
    prediction = lessons.PredictionRequest(block_index=3, prediction=marker)
    assert lessons.reveal_code(course_id, lesson_id, prediction, ctx) == {"explanation": "Sonuç bir."}
    assert lessons.reveal_code(
        course_id, lesson_id, prediction.model_copy(update={"prediction": "Sonraki tahmin"}), ctx,
    ) == {"explanation": "Sonuç bir."}
    row, = conn.execute(
        "SELECT payload FROM learning_events WHERE lesson_id = %s AND kind = 'code_prediction'", (lesson_id,),
    ).fetchall()
    assert is_sealed(row["payload"]) and marker not in str(row["payload"])
    assert cipher.open_json(row["payload"], "learning_events.payload") == prediction.model_dump()
    events = repo.events_since(conn, learner_id, 0, cipher=cipher)
    assert sum(event["kind"] == "lesson_completed" for event in events) == 1


@pytest.mark.parametrize("kind, evaluation_first, evaluation_fails", [
    ("owner", False, False), ("visitor", True, False), ("owner", True, True), ("visitor", False, True),
])
def test_f11_waits_for_evaluation_then_advances_only_owner(
    conn, learner_id, curriculum, cipher, monkeypatch, kind, evaluation_first, evaluation_fails,
):
    """Gerçek ders kilidi altında son quiz ve değerlendirme sırasının sonucu değiştirmediğini sınar."""
    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    if kind == "owner":
        learner_id, cipher = repo.get_owner_id(conn), None
    ctx = LearnerContext(learner_id, kind, cipher, "test-model", "test-key")
    course_id = make_course(conn, learner_id, curriculum, cipher=cipher)
    first = make_lesson(conn, learner_id, course_id, cipher=cipher)
    modules = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)["modules"]
    for module in modules:
        repo.mark_module_ingested(conn, learner_id, module["id"])
    next_id = modules[0]["lessons"][1]["id"]
    jobs, calls = [], []
    store = InMemoryStore()

    def refresh(connection, store_arg, owner, *, reflect=None, cipher):
        """Yansıtma çalışırken başarılı değerlendirmenin ve olayın kaydedildiğini denetler."""
        if reflect is None:
            return
        states = repo.get_exercise_evaluations(connection, owner, first, cipher=cipher)
        assert states[2]["evaluation"] == "done"
        events = repo.selected_learning_events(connection, owner, lesson_id=first, cipher=cipher)
        assert any(event["kind"] == "exercise_feedback" for event in events)
        calls.append(("reflection", first))

    def assess(*args):
        """Gerçek sağlayıcı yerine başarılı çıktı veya içerik taşımayan hata üretir."""
        if evaluation_fails:
            raise ValueError("Sahte sağlayıcı hatası")
        return SimpleNamespace(verdict="partial", feedback="Önce girdi ver.", misconception="Çıktıyı girdi sandı.")

    monkeypatch.setattr(lessons, "learner_connection", lambda ctx: nullcontext(conn))
    monkeypatch.setattr(lessons.memory, "get_store", lambda: store)
    monkeypatch.setattr(lessons.memory, "refresh_learner_model", refresh)
    monkeypatch.setattr(lessons, "exercise_sources", lambda *a: [])
    monkeypatch.setattr(lessons, "make_llm", lambda ctx: object())
    monkeypatch.setattr(lessons, "assess", assess)
    monkeypatch.setattr(lessons, "_design_workers", set())
    monkeypatch.setattr(lessons, "_reflection_queue", {})
    monkeypatch.setattr(lessons, "Thread", lambda *, target, daemon: SimpleNamespace(start=lambda: jobs.append(target)))
    monkeypatch.setattr(lessons, "generate_lesson", lambda ctx, course, lesson: calls.append(("generation", lesson)))
    quiz = lessons.QuizRequest(block_index=1, chosen_option=0)
    if not evaluation_first:
        lessons.answer_quiz(course_id, first, quiz, ctx)
    exercise = lessons.ExerciseRequest(block_index=2, answer="Bir örnek")
    lessons.submit_exercise(course_id, first, exercise, ctx)
    assert len(jobs) == 1 and calls == []
    if kind == "owner" and not evaluation_first:
        with pytest.raises(lessons.HTTPException, match="değerlendirmesi sürüyor"):
            lessons.start_generation(course_id, next_id, ctx)
    jobs.pop(0)()
    if evaluation_first:
        assert not jobs and calls == []
        lessons.answer_quiz(course_id, first, quiz, ctx)
    if evaluation_fails:
        assert not jobs and calls == []
        evaluation_fails = False
        assert lessons.retry_evaluation(ctx, course_id, first, 2) == {"status": "pending"}
        jobs.pop(0)()
    assert len(jobs) == 1 and calls == []
    if kind == "owner":
        with pytest.raises(lessons.HTTPException, match="sonuçları işleniyor"):
            lessons.start_generation(course_id, next_id, ctx)
    lessons.submit_exercise(course_id, first, exercise, ctx)
    assert len(jobs) == 1
    jobs.pop(0)()
    assert not jobs and calls == [("reflection", first)] + ([("generation", next_id)] if kind == "owner" else [])


def test_f11_adaptation_reads_visitor_results_and_keeps_note_out_of_showcase(
    conn, learner_id, course_id, lesson_id, curriculum, cipher, monkeypatch,
):
    """Yazarın önceki yöntemi ve sonucu okuyabildiğini, notun vitrinden saklandığını doğrular.

    Ziyaretçinin notu ham ders satırında şifreli kalır. Öğrencinin özel ders
    ekranı notu ayrı bir alanda görür, dersin açık içerik görünümü ise dışarıda tutar.
    """
    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    visitor = LearnerContext(learner_id, "visitor", cipher, "model", "test-key")
    monkeypatch.setattr(lessons, "learner_connection", lambda ctx: nullcontext(conn))
    repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 1, cipher=cipher)
    repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0, cipher=cipher)
    submission = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Cevap", cipher=cipher)
    repo.save_exercise_feedback(
        conn, learner_id, submission, "partial", "Girdiyi yeniden incele.", misconception="Girdi ile çıktı karıştı.", cipher=cipher,
    )
    tree = repo.get_course_tree(conn, learner_id, course_id, cipher=cipher)
    module = tree["modules"][0]
    previous = lessons._previous_lesson_results(conn, visitor, [(module, module["lessons"][0])])
    note = "Önceki denemede girdi karıştırıldı."
    assert previous == [{
        "title": "Z dersi",
        "adaptation_note": note,
        "quizzes": [{"question": "Girdi hangisi?", "wrong_choices": ["Çıktı"], "attempts": 2, "concepts": ["Fixture"]}],
        "exercises": [{"verdict": "Kısmen", "concepts": ["Fixture"], "misconception": "Girdi ile çıktı karıştı.", "feedback": "Girdiyi yeniden incele."}],
    }]
    view = lessons.get_lesson(course_id, lesson_id, visitor)
    assert view["adaptation_note"] == note
    assert "adaptation_note" not in view["content"]
    stored_note = conn.execute("SELECT adaptation_note FROM lessons WHERE id = %s", (lesson_id,)).fetchone()["adaptation_note"]
    assert is_sealed(stored_note) and note not in stored_note
    owner = repo.get_owner_id(conn)
    owner_course = make_course(conn, owner, curriculum)
    owner_lesson = make_lesson(conn, owner, owner_course)
    # Vitrin kontrolü boş geçmesin: sahibin kendi dersinde de bir uyarlama notu olsun.
    owner_note = "SAHIP-UYARLAMA-NOTU"
    conn.execute("UPDATE lessons SET adaptation_note = %s WHERE id = %s", (owner_note, owner_lesson))
    repo.set_showcase(conn, owner, owner_course, True)
    showcase = repo.get_showcase_lesson(conn, owner_lesson)
    assert "adaptation_note" not in showcase and owner_note not in repr(showcase) and note not in repr(showcase)


def test_f11_postgres_store_teaching_notes_are_sealed(committed_learner_events, monkeypatch):
    """Ziyaretçi notu ham Postgres Store satırına açık düşmez ve silmeyle gider."""
    from langgraph.store.postgres import PostgresStore

    from dokuders.api.learner import LearnerContext
    from dokuders.teaching_notes import NOTE_KEY, TeachingNotesBackend, notes_namespace

    conn, learner_id, _, _, cipher = committed_learner_events
    monkeypatch.setenv("PG_DSN", os.environ["TEST_PG_DSN"])
    store = PostgresStore(conn=conn)
    store.setup()
    ctx = LearnerContext(learner_id, "visitor", cipher, "model", "test-key")
    notes = TeachingNotesBackend(store, ctx, writable=True)
    marker = "GIZLI_OGRETME_NOTU_ISARETI"
    try:
        assert notes.write(NOTE_KEY, marker).error is None
        raw = conn.execute(
            "SELECT value FROM store WHERE prefix = %s AND key = %s",
            (".".join(notes_namespace(learner_id)), NOTE_KEY),
        ).fetchone()
        assert raw is not None and is_sealed(raw["value"]) and marker not in repr(raw["value"])
        assert notes.read_note() == marker
    finally:
        delete_learner_memory(store, learner_id)
    assert store.get(notes_namespace(learner_id), NOTE_KEY) is None


def test_f11_reflection_and_profile_corrections_on_committed_events(committed_learner_events, monkeypatch, caplog):
    """Gerçek olaylar sahte LLM ile yansıtılır, profil özetlenir ve düzeltme kilitlenir."""
    from fastapi.testclient import TestClient

    from dokuders.agents.reflector import agent
    from dokuders.api import learner, main, profile

    conn, learner_id, _, store, cipher = committed_learner_events
    ctx = learner.LearnerContext(learner_id, "visitor", cipher, "model", "test-key")
    marker = "GIZLI_RUBRIK_KOD_ACIKLAMASI"
    event = repo.log_event(conn, learner_id, "quiz_attempt", {
        "question": "Girdi hangisi?", "is_correct": True, "attempt_no": 2, "concepts": ["Fixture"],
        "rubric": marker, "correct_option": 1, "explanation": marker, "code_explanation": marker,
    }, cipher=cipher)
    # Hesaplama olayı önce tüketse bile yansıtıcının bağımsız konumu ilk denemeyi görür.
    refresh_learner_model(conn, store, learner_id, cipher=cipher)
    responses = iter([
        {"add": [{"kind": "note", "text": "Girdide ikinci deneme.", "confidence": 0.7, "evidence": [event]}]},
        {"add": [{"kind": "note", "text": "Geçersiz kanıt.", "confidence": 0.7, "evidence": [event + 10**9]}]},
    ])
    prompts = []

    def invoke(payload):
        """Ajanın gönderdiği olay ve model metnini kaydedip sağlayıcı çıktısını taklit eder."""
        prompts.append(payload["messages"][0].content)
        return {"structured_response": next(responses)}

    monkeypatch.setattr(agent, "make_llm", lambda *a, **kw: object())
    monkeypatch.setattr(agent, "create_agent", lambda **kw: SimpleNamespace(invoke=invoke))
    first = refresh_learner_model(conn, store, learner_id, agent.make_reflector(ctx), cipher=cipher)
    [observation] = first.observations
    assert f'"id": {event}' in prompts[0]
    repo.log_event(conn, learner_id, "quiz_attempt", {
        "question": "Girdi hangisi?", "is_correct": False, "attempt_no": 1, "concepts": ["Fixture"],
    }, cipher=cipher)
    second = refresh_learner_model(conn, store, learner_id, agent.make_reflector(ctx), cipher=cipher)
    assert second.observations == first.observations and second.concepts["fixture"].attempts == 2
    assert marker not in caplog.text

    monkeypatch.setattr(profile, "learner_connection", lambda context: nullcontext(conn))
    monkeypatch.setattr(profile.memory, "get_store", lambda: store)
    monkeypatch.setitem(main.app.dependency_overrides, learner.get_learner_context, lambda: ctx)
    client = TestClient(main.app)
    response = client.get("/learner/profile")
    assert response.status_code == 200
    assert marker not in response.text and "correct_option" not in response.text
    [evidence] = response.json()["observations"][0]["evidence"]
    assert evidence["summary"] == "Quiz: ‘Girdi hangisi?’ sorusunda 2. denemede doğru"

    payload = {"observation_id": observation.id, "action": "edit", "text": "Artık girdiyi ayırt ediyorum."}
    updated = client.post("/learner/corrections", json=payload).json()["observations"][0]
    assert updated["locked"] and updated["text"] == payload["text"]
    token = new_session_token()
    other = repo.get_or_create_visitor(conn, token)
    try:
        other_context = learner.LearnerContext(other, "visitor", LearnerCipher(derive_keys(token)[1], other), "model", "test-key")
        main.app.dependency_overrides[learner.get_learner_context] = lambda: other_context
        assert client.post("/learner/corrections", json=payload).status_code == 404
    finally:
        repo.delete_learner(conn, other)
