"""Repository işlemlerini gerçek PostgreSQL üzerinde sınar."""

import os
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from conftest import require_test_dsn
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from psycopg import sql
from psycopg.rows import dict_row, tuple_row
from psycopg.types.json import Jsonb

from dokuders import db
from dokuders.db import repo
from dokuders.learners import BackgroundSummary
from dokuders.lessons.schemas import (
    CourseBrief,
    Curriculum,
    DeferredTopic,
    LessonContent,
    ModulePlan,
)
from dokuders.memory import (
    LearnerModel,
    ProfileUpdate,
    context_for_prompt,
    get_learner_model,
    refresh_learner_model,
)


@pytest.fixture
def test_schema(test_database, clear_development_dsn, monkeypatch):
    """Test veritabanında her test için bağımsız bir şema açıp sonra siler.

    `public` üzerinden vector türüne erişilir. Her bağlantı aynı geçici
    şemayı ilk sırada arar. Şema silinince commit edilmiş kayıtlar da temizlenir.
    """
    require_test_dsn(test_database)
    namespace = f"f17_test_{uuid4().hex}"
    with psycopg.connect(test_database, autocommit=True, connect_timeout=2) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(namespace)))
        isolated = psycopg.conninfo.make_conninfo(test_database, options=f"-c search_path={namespace},public")
        monkeypatch.setenv("TEST_PG_DSN", isolated)
        monkeypatch.setenv("PG_DSN", isolated)
        try:
            yield isolated
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(namespace)))


@pytest.mark.parametrize("dsn", ["postgresql://localhost/dokuders", "host=localhost", "dbname=dokuders_test_backup"])
def test_require_test_dsn_rejects_unsafe_database_names(dsn):
    """Eksik veya `_test` ile bitmeyen adları veritabanına bağlanmadan reddeder."""
    with pytest.raises(pytest.fail.Exception, match="_test ile bitmeli"):
        require_test_dsn(dsn)


@pytest.fixture
def conn(monkeypatch, test_schema):
    """Şema dahil her testin yazılarını tek transaction içinde geri alır."""
    with psycopg.connect(test_schema, connect_timeout=2, row_factory=dict_row) as connection:
        def borrow_connection(*args, **kwargs):
            """Şema işlemlerine test bağlantısını commit etmeden verir."""
            return nullcontext(connection)

        monkeypatch.setattr(db, "psycopg", SimpleNamespace(connect=borrow_connection))
        try:
            db.apply_schema(test_schema)
            yield connection
        finally:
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
def learner_id(conn):
    """Şemanın koruduğu tek sahip kimliğini döndürür."""
    return repo.get_owner_id(conn)


@pytest.fixture
def course_id(conn, learner_id, curriculum):
    """Müfredatı kaydedilmiş tek bir test kursu döndürür."""
    return make_course(conn, learner_id, curriculum)


def make_course(conn, learner_id, curriculum):
    """Verilen öğrenciye test kursu açar ve müfredatını kaydeder."""
    course_id = repo.create_course(
        conn, learner_id, title="Test kursu", goal="Birim testleri", source_slug="dbt",
        thread_id=f"f06-test-{uuid4()}", embedding_model="test-model", llm_model="test-llm",

    )
    repo.save_curriculum(conn, learner_id, course_id, curriculum)
    return course_id


@pytest.fixture
def lesson_id(conn, learner_id, course_id):
    """Test kursunun hazır ilk dersini döndürür."""
    return make_lesson(conn, learner_id, course_id)


def make_lesson(conn, learner_id, course_id):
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
    repo.approve_course(conn, learner_id, course_id)
    lesson_id = repo.get_course_tree(conn, learner_id, course_id)["modules"][0]["lessons"][0]["id"]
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
    repo.save_lesson_content(conn, learner_id, lesson_id, content, "Önceki denemede girdi karıştırıldı.")
    assert repo.get_lesson_content(conn, learner_id, lesson_id) == content
    return lesson_id


def test_learner_course_history(conn, learner_id, curriculum):
    """Geçmişi öğrenciye, en yeni on kursa ve her başlık listesinin ilk sekizine sınırlar.

    Hazır ders durumu ve eksik ilerleme satırı tamamlanan ders sayısını
    artırmaz. Modül ve erteleme başlıkları müfredat sırasıyla okunur.
    """
    make_course(conn, learner_id, curriculum)
    for index in range(9):
        repo.create_course(
            conn, learner_id, title=f"Önceki {index}", goal="dbt", source_slug=None,
            thread_id=f"history-older-{index}", embedding_model="test",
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
    latest = make_course(conn, learner_id, large_curriculum)
    repo.create_course(
        conn, learner_id, title="En yeni kurs", goal="dbt", source_slug=None,
        thread_id="history-newer", embedding_model="test",
    )
    lesson = make_lesson(conn, learner_id, latest)
    repo.set_progress(conn, learner_id, lesson, "completed")
    tree = repo.get_course_tree(conn, learner_id, latest)
    unfinished = tree["modules"][1]["lessons"][0]["id"]
    repo.set_lesson_status(conn, learner_id, unfinished, "ready")
    conn.execute("DELETE FROM progress WHERE lesson_id = %s", (unfinished,))
    history = repo.learner_course_history(conn, learner_id)
    [course] = [row for row in history if row["title"] == "Test kursu"]
    assert course == {
        "title": "Test kursu", "source_slug": "dbt", "status": "active",
        "lesson_count": 9, "completed_lesson_count": 1,
        "module_titles": [f"Modül {index}" for index in range(8)],
        "deferred_titles": [f"Konu {index}" for index in range(8)],
    }
    assert [row["title"] for row in history] == ["En yeni kurs", "Test kursu"] + [
        f"Önceki {index}" for index in range(8, 0, -1)
    ]
    assert history[-1]["lesson_count"] == history[-1]["completed_lesson_count"] == 0


def test_save_and_replace_curriculum(conn, learner_id, course_id, curriculum):
    """Kurs ağacının müfredat sırasını koruduğunu ve taslağın yenilenebildiğini doğrular.

    Alfabetik sıradan farklı başlıklar, sıralamanın pozisyonlardan geldiğini gösterir.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        course_id: İlk taslağın yazıldığı kursun kimliği.
        curriculum: Onaya gönderilen ilk müfredat.
    """
    # İlk taslağı okuyup liste sırasını ve kurs alanlarını kontrol et.
    tree = repo.get_course_tree(conn, learner_id, course_id)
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
    repo.save_curriculum(conn, learner_id, course_id, curriculum)
    tree = repo.get_course_tree(conn, learner_id, course_id)
    assert [module["title"] for module in tree["modules"]] == ["A modülü"]
    assert [entry["term"] for entry in tree["glossary"]] == ["Assertion", "Input", "Output"]


def test_approve_creates_progress_and_preserves_curriculum(conn, learner_id, course_id, curriculum):
    """Onayın ilerleme satırları açtığını ve sonraki müfredat yazısını reddettiğini doğrular.

    Onaydan sonra eski planı silmek, öğrenciye ait ilerleme kayıtlarını da siler.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        course_id: Onaylanacak kursun kimliği.
        curriculum: Onaydan sonra tekrar yazılması denenecek müfredat.
    """
    # Onaydan hemen sonra her dersin başlangıç durumunu doğrula.
    repo.approve_course(conn, learner_id, course_id)
    tree = repo.get_course_tree(conn, learner_id, course_id)
    assert tree["status"] == "active"
    assert [
        lesson["progress_status"] for module in tree["modules"] for lesson in module["lessons"]
    ] == ["not_started"] * 3

    # Reddedilen güncelleme onaylanmış dersleri silmemeli.
    with pytest.raises(ValueError):
        repo.save_curriculum(conn, learner_id, course_id, curriculum)
    assert repo.get_course_tree(conn, learner_id, course_id) == tree


def test_approve_rejects_grilling_course(conn, learner_id):
    """Müfredatı onaya sunulmamış kursun etkinleştirilemediğini doğrular."""
    course_id = repo.create_course(
        conn, learner_id, title="Test kursu", goal="Birim testleri", source_slug="dbt",
        thread_id="f06-grilling-test-thread", embedding_model="test-model",

    )
    with pytest.raises(ValueError):
        repo.approve_course(conn, learner_id, course_id)
    assert repo.get_course_tree(conn, learner_id, course_id)["status"] == "grilling"


def test_quiz_attempts(conn, learner_id, lesson_id):
    """Quiz doğruluğunun hesaplandığını ve her denemenin sırayla kaydedildiğini doğrular."""
    wrong = {"is_correct": False, "attempt_no": 1, "explanation": "Çıktı girdiden elde edilir."}
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 1) == wrong
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 1) == {**wrong, "attempt_no": 2}
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0) == {
        "is_correct": True, "attempt_no": 3, "explanation": "Doğru.", "correct_option": 0,
    }


@pytest.mark.parametrize(
    ("block_index", "chosen_option"), [(0, 0), (-1, 0), (3, 0), (1.5, 0), (1, -1), (1, 2), (1, True)]
)
def test_invalid_quiz_attempt(conn, learner_id, lesson_id, block_index, chosen_option):
    """Quiz dışı blokların ve aralık dışı indekslerin reddedildiğini doğrular."""
    with pytest.raises(ValueError):
        repo.record_quiz_attempt(conn, learner_id, lesson_id, block_index, chosen_option)


def test_exercise_submission_and_feedback(conn, learner_id, lesson_id):
    """Alıştırma cevabının, sonucu ve geri bildirimiyle saklandığını doğrular.

    Cevap ve değerlendirme ayrı çağrılarda gerçekleşebildiği için ikisi de
    aynı kayıt üzerinde kalmalıdır.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        lesson_id: Alıştırma içeren dersin kimliği.
    """
    # Quiz bloğuna alıştırma cevabı yazılamadığını doğrula.
    with pytest.raises(ValueError):
        repo.add_exercise_submission(conn, learner_id, lesson_id, 1, "Bir cevap")

    # Alıştırma cevabını ve sonradan yazılan değerlendirmeyi birlikte oku.
    submission_id = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Bir test")
    repo.save_exercise_feedback(conn, learner_id, submission_id, "partial", "Girdi ekle.")
    row = conn.execute("SELECT * FROM exercise_submissions WHERE id = %s", (submission_id,)).fetchone()
    assert row["answer"] == "Bir test"
    assert row["verdict"] == "partial"
    assert row["feedback"] == "Girdi ekle."
    assert row["evaluated_at"] is not None


def test_feedback_rejects_unknown_submission(conn, learner_id):
    """Olmayan alıştırma cevabına geri bildirim yazılmasını reddeder."""
    with pytest.raises(LookupError):
        repo.save_exercise_feedback(conn, learner_id, -1, "partial", "Girdi ekle.")


@pytest.mark.parametrize("response_type", ["quiz", "exercise"])
def test_lesson_content_with_responses_cannot_be_replaced(conn, learner_id, lesson_id, response_type):
    """Quiz denemesi veya alıştırma cevabı olan dersin içeriğini korur."""
    content = repo.get_lesson_content(conn, learner_id, lesson_id)
    if response_type == "quiz":
        repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0)
    else:
        repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Bir test")

    replacement = content.model_copy(update={"blocks": content.blocks[:1]})
    with pytest.raises(ValueError):
        repo.save_lesson_content(conn, learner_id, lesson_id, replacement)
    assert repo.get_lesson_content(conn, learner_id, lesson_id) == content


def test_progress_timestamps_and_reapproval(conn, learner_id, course_id, lesson_id):
    """İlerleme zamanlarının ve tekrar onayda mevcut durumun korunduğunu doğrular.

    Yeniden onay öğrencinin bitirdiği dersi başlangıç durumuna düşürmemelidir.

    Args:
        conn: Testin açık PostgreSQL bağlantısı.
        course_id: Tekrar onaylanacak kursun kimliği.
        lesson_id: Tamamlanacak dersin kimliği.
    """
    # Başlangıç ve güncelleme zamanını ilk yazıda kontrol et.
    repo.set_progress(conn, learner_id, lesson_id, "in_progress")
    started = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert started["started_at"] is not None
    assert started["completed_at"] is None
    assert started["updated_at"] is not None

    repo.set_progress(conn, learner_id, lesson_id, "completed")
    completed = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert completed["status"] == "completed"
    assert completed["started_at"] == started["started_at"]
    assert completed["started_at"] < completed["completed_at"]

    # Ders yeniden açıldığında ilk başlangıç korunur ve tamamlanma zamanı temizlenir.
    repo.set_progress(conn, learner_id, lesson_id, "in_progress")
    resumed = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert resumed["started_at"] == started["started_at"]
    assert resumed["completed_at"] is None

    repo.set_progress(conn, learner_id, lesson_id, "completed")
    completed_again = conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone()
    assert completed_again["started_at"] == started["started_at"]
    assert completed_again["completed_at"] > completed["completed_at"]

    # Tekrar onay kursu ve bitirilen dersin ilerlemesini değiştirmez.
    tree = repo.get_course_tree(conn, learner_id, course_id)
    repo.approve_course(conn, learner_id, course_id)
    assert repo.get_course_tree(conn, learner_id, course_id) == tree
    assert conn.execute("SELECT * FROM progress WHERE lesson_id = %s", (lesson_id,)).fetchone() == completed_again


def test_set_lesson_status_without_content(conn, learner_id, course_id):
    """Üretilmemiş bir dersin durumunu içerik olmadan güncelleyebildiğini doğrular."""
    lesson_id = repo.get_course_tree(conn, learner_id, course_id)["modules"][0]["lessons"][0]["id"]
    repo.set_lesson_status(conn, learner_id, lesson_id, "generating")
    lesson = repo.get_course_tree(conn, learner_id, course_id)["modules"][0]["lessons"][0]
    assert lesson["status"] == "generating"
    assert "content" not in lesson
    assert repo.get_lesson_content(conn, learner_id, lesson_id) is None


def test_unknown_source(conn, learner_id):
    """Kaynak kataloğunda olmayan bir slug ile kurs açılmasını reddeder."""
    with pytest.raises(ValueError):
        repo.create_course(
            conn, learner_id, title="Test", goal="Test", source_slug="f06-unknown-source",
            thread_id="f06-unknown-thread", embedding_model="test-model",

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


def test_apply_schema_backfills_existing_courses_and_events(conn, curriculum):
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
        repo.get_course_tree(conn, -1, course_id)


def test_log_event_rejects_unknown_kind_without_db():
    """Bilinmeyen olay türü için bağlantıya erişmeden açık hata verir."""
    with pytest.raises(ValueError, match="Bilinmeyen öğrenme olayı"):
        repo.log_event(None, 1, "unknown", {})


def test_event_payloads_and_ordering(conn, learner_id, course_id, lesson_id):
    """Her yazının doğru bağlam ve yükle tam bir olay oluşturduğunu doğrular."""
    created = conn.execute("SELECT id FROM learning_events WHERE course_id = %s", (course_id,)).fetchall()
    assert len(created) == 1
    course_event = created[0]["id"]

    # Kurs, ders ve blok düzeyinde günlüğe olay yazan yolları çalıştır.
    grilling = repo.record_grilling_answer(conn, learner_id, course_id, "Amacın ne?", "Test yazmak")
    repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 1)
    submission_id = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Bir test")
    repo.save_exercise_feedback(conn, learner_id, submission_id, "partial", "Girdi ekle.")
    chat = repo.record_chat_question(conn, learner_id, lesson_id, "Fixture ne işe yarar?")
    repo.set_progress(conn, learner_id, lesson_id, "completed")

    # Tam kayıtları, başlangıç kimliğinin hariç tutulduğunu ve sayfa sınırını denetle.
    events = repo.events_since(conn, learner_id, course_event - 1)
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
            "block_index": 2, "block_type": "exercise", "verdict": "partial", "concepts": ["Fixture"],
            "submission_id": submission_id,
            "misconception": None,
        }),
        ("chat_question", lesson_id, {"question": "Fixture ne işe yarar?"}),
        ("lesson_completed", lesson_id, {}),
    ]
    assert events[1]["id"] == grilling and events[4]["id"] == chat
    assert repo.events_since(conn, learner_id, course_event, limit=2) == events[1:3]


def test_completion_event_requires_transition(conn, learner_id, lesson_id):
    """Yalnız tamamlanmaya girişte olay yazıldığını doğrular."""
    initial_watermark = conn.execute(
        "SELECT max(id) AS id FROM learning_events WHERE learner_id = %s", (learner_id,),
    ).fetchone()["id"]
    for status in ("in_progress", "completed", "completed", "in_progress", "completed", "completed"):
        repo.set_progress(conn, learner_id, lesson_id, status)
    assert [event["kind"] for event in repo.events_since(conn, learner_id, initial_watermark)] == ["lesson_completed"] * 2


def test_event_survives_course_deletion(conn, learner_id, course_id, lesson_id):
    """Kurs ve ders silinince öğrencinin olay kanıtı silinmez."""
    event_id = repo.record_chat_question(conn, learner_id, lesson_id, "Fixture nedir?")
    conn.execute("DELETE FROM courses WHERE id = %s", (course_id,))
    [event] = repo.events_since(conn, learner_id, event_id - 1)
    assert (event["id"], event["course_id"], event["lesson_id"]) == (event_id, None, None)
    assert event["payload"] == {"question": "Fixture nedir?"}


def test_old_lesson_without_concepts_can_still_be_answered(conn, learner_id, lesson_id):
    """Kavram alanı eklenmeden kaydedilmiş derslerin cevap anahtarını korur."""
    old_content = repo.get_lesson_content(conn, learner_id, lesson_id).model_dump()
    for index in (1, 2):
        del old_content["blocks"][index]["concepts"]
    conn.execute("UPDATE lessons SET content = %s WHERE id = %s", (Jsonb(old_content), lesson_id))
    assert repo.get_lesson_content(conn, learner_id, lesson_id).blocks[1].concepts == []
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0)["is_correct"]
    submission_id = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Bir test")
    repo.save_exercise_feedback(conn, learner_id, submission_id, "correct", "Girdi var.")
    events = conn.execute("SELECT payload FROM learning_events WHERE lesson_id = %s ORDER BY id", (lesson_id,)).fetchall()
    assert [event["payload"]["concepts"] for event in events] == [[], []]


@pytest.fixture
def committed_learner_events(test_schema):
    """Olay yenileme ve yarış testlerine ayrı şemada commit edilmiş kayıt sağlar."""
    db.apply_schema(test_schema)
    with psycopg.connect(test_schema, autocommit=True, connect_timeout=2, row_factory=dict_row) as conn:
        owner = repo.get_owner_id(conn)
        course_id = repo.create_course(
            conn, owner, title="Öğrenci modeli testi", goal="Birim testleri", source_slug="dbt",
            thread_id=f"f06-refresh-{uuid4()}", embedding_model="test-model",
        )
        yield conn, owner, course_id, InMemoryStore()


def test_lesson_generation_claim_excludes_second_session(committed_learner_events, curriculum):
    """Yalnız bir bağlantı dersi başlatır ve bağlantı kapanınca ders kurtarılabilir."""
    contender, learner_id, course_id, _ = committed_learner_events
    repo.save_curriculum(contender, learner_id, course_id, curriculum)
    lesson_id = repo.get_course_tree(contender, learner_id, course_id)["modules"][0]["lessons"][0]["id"]
    with psycopg.connect(os.environ["TEST_PG_DSN"], autocommit=True, connect_timeout=2) as writer:
        assert repo.claim_lesson_generation(writer, learner_id, lesson_id)
        assert not repo.claim_lesson_generation(contender, learner_id, lesson_id)
        assert not repo.recover_lesson_generation(contender, learner_id, lesson_id, error="Yarım kaldı.")
        repo.set_lesson_status(writer, learner_id, lesson_id, "failed")
        assert not repo.claim_lesson_generation(contender, learner_id, lesson_id)
        repo.set_lesson_status(writer, learner_id, lesson_id, "generating")

    assert repo.recover_lesson_generation(contender, learner_id, lesson_id, error="Yarım kaldı.")
    assert repo.claim_lesson_generation(contender, learner_id, lesson_id)


@pytest.mark.parametrize("failure", ["malformed_quiz", "missing_evidence", "invalid_schema"])
def test_refresh_saves_mastery_despite_invalid_input(committed_learner_events, failure, caplog):
    """Bozuk deneme veya yansıtma çıktısı geçerli denemeleri ve watermark'ı durdurmaz."""
    conn, learner_id, course_id, store = committed_learner_events
    first = repo.log_event(conn, learner_id, "quiz_attempt", {
        "is_correct": False, "attempt_no": 1, "concepts": ["Fixture"],
    }, course_id=course_id)
    if failure == "malformed_quiz":
        bad = repo.log_event(conn, learner_id, "quiz_attempt", {"is_correct": True, "concepts": ["Fixture"]}, course_id=course_id)
    elif failure == "missing_evidence":
        # Watermark altında günlükte karşılığı olmayan bir kimlik ayır.
        bad = conn.execute("SELECT nextval(pg_get_serial_sequence('learning_events', 'id')) AS id").fetchone()["id"]
    last = repo.log_event(conn, learner_id, "quiz_attempt", {
        "is_correct": True, "attempt_no": 2, "concepts": ["Fixture"],
    }, course_id=course_id)

    def reflect(model, events):
        """Günlükte olmayan kanıtı veya tükenmiş şema denemelerini taklit eder."""
        from dokuders.memory import ReflectionOutputError

        if failure == "missing_evidence":
            return ProfileUpdate(add=[{
                "kind": "goal", "text": "Test yazmak.", "confidence": 0.8, "evidence": [bad],
            }])
        raise ReflectionOutputError("İkinci çıktı da geçersiz.")

    initial = repo.events_since(conn, learner_id, 0)[0]["id"]
    model = refresh_learner_model(conn, store, learner_id, None if failure == "malformed_quiz" else reflect)
    mastery = model.concepts["dbt:fixture"]
    assert (mastery.attempts, mastery.credit, mastery.score) == (2, 0.5, 1.5 / 4)
    assert mastery.evidence == [first, last]
    assert model.last_event_id == last
    assert model.observations == []
    assert get_learner_model(conn, store, learner_id) == model
    expected_warning = f"{bad} kimlikli" if failure == "malformed_quiz" else f"{initial}–{last} kimlik aralığı"
    assert expected_warning in caplog.text


def test_refresh_rejects_open_transaction(committed_learner_events):
    """Yenileme açık transaction'da başlamaz ve Store'a yazmaz."""
    conn, learner_id, _, store = committed_learner_events
    before = get_learner_model(conn, store, learner_id)
    with conn.transaction(), pytest.raises(ValueError, match="commit"):
        refresh_learner_model(conn, store, learner_id)
    assert get_learner_model(conn, store, learner_id) == before


def test_refresh_keeps_learner_corrections_across_batches(committed_learner_events, caplog):
    """Öğrencinin kilitlediği gözlemi korur ve diğer yansıtma işlemlerini uygular."""
    conn, learner_id, course_id, store = committed_learner_events
    first = repo.log_event(conn, learner_id, "chat_question", {"question": "Fixture nedir?"}, course_id=course_id)

    def reflect(model, events):
        """İlk sohbet olayına dayanarak bir gözlem ekler."""
        return ProfileUpdate(add=[{
            "kind": "misconception", "text": "Fixture kavramında zorlanıyor.",
            "confidence": 0.8, "evidence": [first],
        }])

    reflected = refresh_learner_model(conn, store, learner_id, reflect)
    [observation] = reflected.observations
    saved = store.get(("learner", str(learner_id)), "model")

    def unexpected_reflection(model, events):
        """Yeni olay yokken yansıtmanın çağrılmadığını denetler."""
        pytest.fail("Boş grupta yansıtma çalıştı.")

    assert refresh_learner_model(conn, store, learner_id, unexpected_reflection) == reflected
    assert store.get(("learner", str(learner_id)), "model") == saved

    malformed = repo.log_event(conn, learner_id, "learner_correction", None, course_id=course_id)
    missing = repo.log_event(conn, learner_id, "learner_correction", {
        "observation_id": "missing", "action": "retire",
    }, course_id=course_id)
    edit = repo.log_event(conn, learner_id, "learner_correction", {
        "observation_id": observation.id, "action": "edit", "text": "Fixture biliyorum.",
    }, course_id=course_id)
    edited = refresh_learner_model(conn, store, learner_id)
    assert edited.observations[0].locked_by_learner
    assert edited.observations[0].text == "Fixture biliyorum."
    assert edited.observations[0].evidence == [first, edit]
    assert f"{malformed} kimlikli" in caplog.text
    assert f"{missing} kimlikli" in caplog.text

    chat = repo.log_event(conn, learner_id, "chat_question", {"question": "Mock nedir?"}, course_id=course_id)

    def competing_reflect(model, events):
        """Önceki grupta kilitlenen gözleme iki işlem ve bağımsız bir ekleme önerir."""
        return ProfileUpdate(
            update=[{"id": observation.id, "text": "Yanılgı sürüyor.", "evidence": [chat]}],
            retire=[{"id": observation.id, "reason": "Artık geçerli değil.", "evidence": [chat]}],
            add=[{"kind": "goal", "text": "Mock öğrenmek.", "confidence": 0.8, "evidence": [first, chat]}],
        )

    competing = refresh_learner_model(conn, store, learner_id, competing_reflect)
    locked, added = competing.observations
    assert locked == edited.observations[0]
    assert added.text == "Mock öğrenmek."
    assert added.evidence == [first, chat]
    assert "Öğrencinin kilitlediği gözlem" in caplog.text

    repo.log_event(conn, learner_id, "exercise_feedback", {
        "verdict": "correct", "concepts": ["Fixture"],
    }, course_id=course_id)
    retirement = repo.log_event(conn, learner_id, "learner_correction", {
        "observation_id": added.id, "action": "retire",
    }, course_id=course_id)

    def broken_reflect(model, events):
        """Çağrı hata verse de hesaplamanın ve öğrenci düzeltmesinin korunduğunu sınar."""
        model.observations.clear()
        raise RuntimeError("GIZLI_ISARET_42")

    with pytest.raises(RuntimeError, match="GIZLI_ISARET_42"):
        refresh_learner_model(conn, store, learner_id, broken_reflect)
    retired = get_learner_model(conn, store, learner_id)
    assert retired.last_event_id == retirement
    assert retired.last_reflected_event_id == competing.last_reflected_event_id
    assert retired.concepts["dbt:fixture"].score == 2 / 3
    assert retired.observations[1].status == "retired"
    assert retired.observations[1].locked_by_learner
    assert retired.observations[1].evidence == [first, chat, retirement]
    assert retired.observations[1].last_seen == retirement
    assert "GIZLI_ISARET_42" not in caplog.text
    assert get_learner_model(conn, store, learner_id) == retired


def test_quiz_attempt_rolls_back_when_event_write_fails(conn, learner_id, lesson_id, monkeypatch):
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
            repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 1)
    assert conn.execute("SELECT id FROM learning_events WHERE lesson_id = %s", (lesson_id,)).fetchall() == []
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0)["attempt_no"] == 1


def test_foreign_learner_cannot_use_course_data(conn, learner_id, course_id, lesson_id, curriculum):
    """Sahiplik uyuşmazlığı, kimliği bilinen kurs ve derse erişimi reddeder."""
    other_id = -1
    content = repo.get_lesson_content(conn, learner_id, lesson_id)
    submission = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Bir test")
    before = repo.get_course_tree(conn, learner_id, course_id)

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
            method(conn, other_id, *args)
    for references in ({"course_id": course_id}, {"lesson_id": lesson_id}):
        with pytest.raises(LookupError):
            repo.log_event(conn, other_id, "chat_question", {}, **references)
    assert repo.events_since(conn, other_id, 0) == []
    assert repo.get_course_tree(conn, learner_id, course_id) == before
    assert before["llm_model"] == "test-llm"
    assert repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0)["attempt_no"] == 1


def test_showcase_exposes_only_public_ready_owner_lessons(conn, curriculum):
    """Vitrin dersini cevap ve uyarlama alanları olmadan sunar."""
    owner_id = repo.get_owner_id(conn)
    owner_course = make_course(conn, owner_id, curriculum)
    owner_lesson = make_lesson(conn, owner_id, owner_course)

    # Hazır içerik, kurs vitrine eklenene kadar özel kalır.
    with pytest.raises(LookupError):
        repo.get_showcase_lesson(conn, owner_lesson)
    with pytest.raises(LookupError):
        repo.set_showcase(conn, -1, owner_course, True)

    repo.set_showcase(conn, owner_id, owner_course, True)
    courses = {item["id"]: item for item in repo.list_showcase_courses(conn)}
    item = courses[owner_course]
    assert set(item) == {"id", "title", "goal", "modules"}
    assert set(item["modules"][0]) == {"title", "lessons"}
    assert item["modules"][0]["lessons"][0] == {
        "id": owner_lesson, "title": curriculum.modules[0].lessons[0].title,
    }
    view = repo.get_showcase_lesson(conn, owner_lesson)
    assert set(view) == {"title", "summary", "blocks"}
    # Karar 44: vitrin quizi çözümlü örnektir; doğru şık ve gerekçeler görünür, ölçüt görünmez.
    assert view["blocks"][1]["correct_option"] == 0
    assert all(option["explanation"] for option in view["blocks"][1]["options"])
    assert "rubric" not in view["blocks"][2]

    # Kurs yayında kalsa bile üretim durumuna göre dersin içeriğini gizle.
    repo.set_lesson_status(conn, owner_id, owner_lesson, "failed")
    with pytest.raises(LookupError):
        repo.get_showcase_lesson(conn, owner_lesson)
    repo.set_showcase(conn, owner_id, owner_course, False)
    assert owner_course not in {item["id"] for item in repo.list_showcase_courses(conn)}


def test_showcase_http_and_service_share_public_fields(conn, course_id, lesson_id, curriculum, monkeypatch):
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

    client = TestClient(create_api("/dokuders/_api"))
    root = "/dokuders/_api/showcase"
    listed = {course["id"]: course for course in client.get(root).json()}
    assert public_course in listed and private_course not in listed and course_id not in listed
    assert "deferred" not in listed[public_course]
    private_response = client.get(f"{root}/{private_course}")
    assert private_response.status_code == 404
    assert private_response.json() == {"detail": "Vitrin kursu bulunamadı."}
    assert client.get(f"{root}/{private_course}/lessons/{private_lesson}").status_code == 404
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
    assert lesson_view["blocks"][1]["correct_option"] == 0
    assert all(set(option) == {"text", "explanation"} for option in lesson_view["blocks"][1]["options"])
    assert "rubric" not in lesson_view["blocks"][2]
    assert "Önceki denemede girdi karıştırıldı." not in repr(lesson_view)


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


def test_chat_question_redacts_secret(conn, learner_id, lesson_id, caplog):
    """Sohbet sorusunu korur ve anahtarı hem olay kaydından hem uyarıdan uzak tutar."""
    key = "sk-or-deneme_1234567890"
    event_id = repo.record_chat_question(conn, learner_id, lesson_id, f"{key} nasıl kullanılır?")
    [event] = repo.events_since(conn, learner_id, event_id - 1)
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


def test_log_event_rejects_lesson_from_another_course(conn, learner_id, lesson_id, curriculum):
    """Aynı öğrenciye ait olsa bile başka bir kursun dersini olaya bağlamaz."""
    other_course = make_course(conn, learner_id, curriculum)
    with pytest.raises(ValueError, match="Ders"):
        repo.log_event(conn, learner_id, "chat_question", {}, course_id=other_course, lesson_id=lesson_id)


def test_refresh_imports_background_claims_and_preserves_locks(committed_learner_events):
    """İkinci özgeçmiş eski beyanı emekliye ayırır ve öğrenci düzeltmesini korur."""
    conn, learner_id, _, store = committed_learner_events
    repo.log_event(conn, learner_id, "quiz_attempt", {
        "is_correct": True, "attempt_no": 1, "concepts": ["dbt"],
    })
    def initial_reflection(model, events):
        """İlk quizin yansıtma konumunu özgeçmişten önce ilerletir."""
        return ProfileUpdate()

    baseline = refresh_learner_model(conn, store, learner_id, initial_reflection)
    old = BackgroundSummary(
        headline="Veri uzmanı", roles=[{"title": "Analist", "years": None}],
        claimed_skills=[{"name": "dbt", "years": 2, "level": None}],
        tools=["dbt"], languages=["Türkçe"],
    )

    def unexpected_reflection(model, events):
        """Yalnız özgeçmiş içeren grubun yansıtıcıya verilmediğini doğrular."""
        pytest.fail("Özgeçmiş için yansıtma çalıştı.")

    first_id = repo.record_background_import(conn, learner_id, old)
    [event] = repo.events_since(conn, learner_id, baseline.last_event_id)
    assert event["kind"] == "background_imported" and event["payload"] == old.model_dump(mode="json")
    first = refresh_learner_model(conn, store, learner_id, unexpected_reflection)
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
    })
    new = BackgroundSummary(
        headline="Mühendis", roles=[], claimed_skills=[{"name": "SQL", "years": 4, "level": None}],
        tools=[], languages=[],
    )
    second_id = repo.record_background_import(conn, learner_id, new)
    second = refresh_learner_model(conn, store, learner_id)
    kept, retired, added = second.observations
    assert kept.locked_by_learner and kept.status == "active" and kept.evidence == [first_id, correction]
    assert kept.text == "Beyan: Veri analisti"
    assert retired.status == "retired" and retired.id == skill.id and retired.evidence == [first_id]
    assert added.text == "Beyan: SQL, 4 yıl" and added.evidence == [second_id]
    assert second.concepts == baseline.concepts and second.last_event_id == second_id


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


def test_f07_discovers_source_and_reuses_recorded_answer(committed_learner_events):
    """Otomatik kaynak bağlamasını ve tekrarlanan cevabın tek olay olmasını sınar."""
    conn, learner_id, _, _ = committed_learner_events
    thread_id = str(uuid4())
    course_id = repo.create_course(
        conn, learner_id, title="Yeni kurs", goal="Birim testi öğrenmek", source_slug=None,
        thread_id=thread_id, embedding_model="test",
    )

    # Aynı soru numarası aynı cevabı yeniden yazmaz, farklı cevabı reddeder.
    kwargs = {"number": 1, "thread_id": thread_id}
    first = repo.record_grilling_answer(conn, learner_id, course_id, "Seviye?", "Orta", **kwargs)
    assert repo.record_grilling_answer(conn, learner_id, course_id, "Seviye?", "Orta", **kwargs) == first
    with pytest.raises(ValueError, match="zaten kaydedildi"):
        repo.record_grilling_answer(conn, learner_id, course_id, "Seviye?", "İleri", **kwargs)

    # Başka bir bağlantı çalışmayı görür; bağlantı kapanınca işaret kendiliğinden geçersiz olur.
    new_thread = str(uuid4())
    with psycopg.connect(os.environ["TEST_PG_DSN"], autocommit=True, connect_timeout=2) as runner:
        repo.set_grilling_runner(runner, learner_id, course_id, thread_id, running=True, restart_thread=new_thread)
        assert repo.get_course_grilling(conn, learner_id, course_id)["running"]
    restarted = repo.get_course_grilling(conn, learner_id, course_id)
    assert restarted["thread_id"] == new_thread and not restarted["running"]
    assert repo.grilling_answers(conn, learner_id, course_id, new_thread) == []
    assert repo.grilling_answers(conn, learner_id, course_id, thread_id)[0]["id"] == first
    assert repo.record_grilling_answer(
        conn, learner_id, course_id, "Seviye?", "İleri", **(kwargs | {"thread_id": new_thread}),
    ) != first

    # Kaynaksız başlayan kurs, yalnız kayıtlı kaynak içeren brief ile bağlanır.
    assert repo.get_course_tree(conn, learner_id, course_id)["source_id"] is None
    brief = CourseBrief(
        title="Birim testi", goal="Birim testi öğrenmek", source_slug="dbt", level="orta", level_basis="asked",
        scope_include=[{"section": "Testler", "title": "Birim testleri", "url": "https://docs.example.org/tests"}],
        scope_exclude=[], not_in_docs=[], answers=[{"question": "Seviye?", "answer": "İleri"}],
    )
    repo.save_course_brief(conn, learner_id, course_id, brief)
    tree = repo.get_course_tree(conn, learner_id, course_id)
    assert tree["source_id"] == conn.execute("SELECT id FROM sources WHERE slug = 'dbt'").fetchone()["id"]
    assert tree["status"] == "grilling" and tree["brief"] == brief.model_dump()


def test_background_endpoint_only_persists_summary(monkeypatch, committed_learner_events, caplog):
    """Özgeçmiş yüklemesinde gerçek DB satırları ve Store'da ham metin bulunmadığını sınar."""
    from fastapi.testclient import TestClient

    from dokuders.api import background, courses, learner, main
    from dokuders.config import ALLOWED_LLMS

    conn, learner_id, _, store = committed_learner_events
    ctx = learner.LearnerContext(learner_id, "owner", ALLOWED_LLMS[0], "test-key")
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

    # Ham özgeçmiş hiçbir satıra taşınmaz, yalnız yapılandırılmış özet saklanır.
    rows = _learner_row_dump(conn, learner_id)
    assert all(raw_marker not in row["data"] for row in rows)
    event = conn.execute(
        "SELECT payload FROM learning_events WHERE learner_id = %s AND kind = 'background_imported'", (learner_id,),
    ).fetchone()

    assert event["payload"] == summary.model_dump()
    item = store.get(("learner", str(learner_id)), "model")
    assert raw_marker not in repr(item.value)
    model = get_learner_model(conn, store, learner_id)
    assert any(summary_marker in value.text for value in model.observations)
    assert raw_marker not in model.model_dump_json()


@pytest.mark.parametrize("fail_approval", [False, True])
def test_f08_approval_transaction(monkeypatch, committed_learner_events, fail_approval):
    """HITL onayı, kapsam ve müfredatı aynı işlemde kalıcılaştırır."""
    from fastapi.testclient import TestClient
    from test_f08 import CURRICULUM, OTHER, REPORT, ScriptedDesign, calls

    from dokuders.agents.course import design
    from dokuders.agents.course.progress import ProgressBoard
    from dokuders.api import courses, learner, main
    from dokuders.lessons.schemas import ScopeReport

    conn, learner_id, course_id, _ = committed_learner_events
    monkeypatch.setenv("PG_DSN", os.environ["TEST_PG_DSN"])
    monkeypatch.setattr(design, "DESIGN_SYSTEM_PROMPT", "Müfredatı öner.")
    monkeypatch.setattr(design, "load_skill_prompt", lambda path: "Tek bir tasarım görevi.")
    monkeypatch.setattr(courses, "design_progress", ProgressBoard())
    saver = InMemorySaver()
    monkeypatch.setattr(courses.memory, "checkpointer_for", lambda *a: saver)
    monkeypatch.setattr(courses.memory, "get_store", InMemoryStore)
    model = ScriptedDesign(messages=iter(()), custom_script=[("main", calls("propose_curriculum", "approve"))],
                           custom_seen=[])
    monkeypatch.setattr(courses, "make_llm", lambda ctx: model)
    ctx = learner.LearnerContext(learner_id, "owner", "offline", "GİZLİ_API_ANAHTARI")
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
    repo.save_course_brief(conn, learner_id, course_id, brief)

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
    course = repo.get_course_grilling(conn, learner_id, course_id)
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

        assert row["payload"] == {
            "decision": "approve", "message": feedback,
        }
        stored = conn.execute(
            "SELECT status, scope_report, deferred_topics FROM courses WHERE id = %s", (course_id,),
        ).fetchone()
        tree = repo.get_course_tree(conn, learner_id, course_id)
        if fail_approval:
            assert stored == {"status": "grilling", "scope_report": None, "deferred_topics": None}
            assert tree["modules"] == [] and tree["deferred"] == [] and not ingestions
        else:
            assert stored["status"] == "active" and stored["scope_report"] == report.model_dump()
            assert stored["deferred_topics"] == deferred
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


def test_f09_owner_interactions_in_postgres(conn, learner_id, course_id, lesson_id, monkeypatch):
    """Şema göçünü, quiz kilidini ve sahibin tahmininin gerçek DB kaydını sınar."""
    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    ctx = LearnerContext(learner_id, "owner", "test-model", "test-key")
    monkeypatch.setattr(lessons, "learner_connection", lambda ctx: nullcontext(conn))
    # Test tek bağlantıyı paylaştırır; arka plan değerlendirme thread'i aynı bağlantıyı eşzamanlı kullanamaz.
    started_evaluations = []
    monkeypatch.setattr(lessons, "_start_evaluation", lambda *args: started_evaluations.append(args[1:]) or True)
    refreshed = []
    monkeypatch.setattr(lessons.memory, "get_store", lambda: None)
    monkeypatch.setattr(lessons.memory, "refresh_learner_model", lambda *a, **kw: refreshed.append(a[2]))
    content = repo.get_lesson_content(conn, learner_id, lesson_id).model_dump()
    marker = "TAHMİN_DB_İŞARETÇİSİ"
    source = content["blocks"][0]["sources"]
    content["blocks"].append({
        "type": "code", "language": "python", "code": "x = 1", "predict_prompt": "x nedir?",
        "explanation": "Sonuç bir.", "concepts": ["Fixture"], "sources": source,
    })
    repo.save_lesson_content(conn, learner_id, lesson_id, LessonContent.model_validate(content))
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

    assert row["payload"] == prediction.model_dump()
    events = repo.events_since(conn, learner_id, 0)
    assert sum(event["kind"] == "lesson_completed" for event in events) == 1


@pytest.fixture
def prediction_lesson(conn, learner_id, course_id, lesson_id, monkeypatch):
    """Alıştırmasından önce kod bloğu olan dersi ve elle çalıştırılan değerlendirme işlerini hazırlar."""
    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    content = repo.get_lesson_content(conn, learner_id, lesson_id).model_dump()
    content["blocks"].insert(2, {
        "type": "code", "language": "python", "code": "x = 1", "predict_prompt": "x nedir?",
        "explanation": "GIZLI_SONUC", "concepts": ["Mock"], "sources": content["blocks"][0]["sources"],
    })
    repo.save_lesson_content(conn, learner_id, lesson_id, LessonContent.model_validate(content))
    jobs, models = [], []
    # Servisler üretimde demet satırları okur.
    conn.row_factory = tuple_row
    monkeypatch.setattr(lessons, "learner_connection", lambda ctx: nullcontext(conn))
    monkeypatch.setattr(lessons.memory, "get_store", InMemoryStore)
    # Gerçek yenileme commit edilmiş bağlantı ister. Aynı hesabı testin açık işlemindeki olaylarla yap.
    monkeypatch.setattr(lessons.memory, "refresh_learner_model", lambda *a, **kw: models.append(
        lessons.memory.apply_mastery(LearnerModel(), repo.events_since(conn, learner_id, 0)),
    ))
    monkeypatch.setattr(lessons, "exercise_sources", lambda *a: [])
    monkeypatch.setattr(lessons, "make_llm", lambda ctx: object())
    monkeypatch.setattr(lessons, "assess", lambda *a: SimpleNamespace(
        verdict="incorrect", feedback="Sonuç bir. Sen iki dedin.", misconception=None,
    ))
    monkeypatch.setattr(lessons, "_design_workers", set())
    monkeypatch.setattr(lessons, "Thread", lambda *, target, daemon: SimpleNamespace(start=lambda: jobs.append(target)))
    ctx = LearnerContext(learner_id, "owner", "test-model", "test-key")
    return SimpleNamespace(
        ctx=ctx, jobs=jobs, models=models, args=(course_id, lesson_id),
        predict=lambda text="iki": lessons.reveal_code(
            course_id, lesson_id, lessons.PredictionRequest(block_index=2, prediction=text), ctx,
        ),
        load=lambda: lessons.get_lesson(course_id, lesson_id, ctx),
    )


def test_prediction_failure_retry_and_mastery(conn, learner_id, prediction_lesson, monkeypatch):
    """Tahmin hatadan sonra yeniden değerlendirilir, olay ve hakimiyet üretir, açıklama gönderimle açılır."""
    from dokuders.api import lessons

    lesson = prediction_lesson
    accept = lessons.assess
    monkeypatch.setattr(lessons, "assess", lambda *a: (_ for _ in ()).throw(ValueError("Sahte hata")))
    before = lesson.load()
    assert before["exercise"][2] == {"submitted": False, "evaluation": "none", "verdict": None, "feedback": None}
    assert "GIZLI_SONUC" not in repr(before)
    with pytest.raises(lessons.HTTPException) as error:
        lessons.submit_exercise(*lesson.args, lessons.ExerciseRequest(block_index=2, answer="iki"), lesson.ctx)
    assert error.value.status_code == 422

    assert lesson.predict() == {"explanation": "GIZLI_SONUC"} and lesson.load()["exercise"][2]["evaluation"] == "pending"
    assert lesson.predict("bir") == {"explanation": "GIZLI_SONUC"} and len(lesson.jobs) == 1
    lesson.jobs.pop()()
    assert lesson.load()["exercise"][2]["evaluation"] == "failed"

    def assess(model, block, sources, answer):
        """Yeniden denemenin kod bloğunu ve kayıtlı ilk tahmini kullandığını doğrular."""
        assert block.type == "code" and answer == "iki"
        return accept()

    monkeypatch.setattr(lessons, "assess", assess)
    assert lessons.retry_evaluation(lesson.ctx, *lesson.args, 2) == {"status": "pending"}
    lesson.jobs.pop()()
    assert lesson.load()["exercise"][2] == {
        "submitted": True, "evaluation": "done", "verdict": "incorrect", "feedback": "Sonuç bir. Sen iki dedin.",
        "explanation": "GIZLI_SONUC",
    }
    events = repo.selected_learning_events(conn, learner_id, lesson_id=lesson.args[1])
    assert [event["kind"] for event in events] == ["code_prediction", "exercise_feedback"]
    assert events[1]["payload"]["block_type"] == "code" and events[1]["payload"]["concepts"] == ["Mock"]
    concept, = lesson.models[-1].concepts.values()
    assert (concept.term, concept.attempts, concept.credit) == ("Mock", 1, 0.0)


def test_interrupted_prediction_becomes_retryable(prediction_lesson):
    """Süreç yeniden başlayınca bekleyen tahmini ders okunurken yeniden denenebilir yapar."""
    from dokuders.api import lessons

    prediction_lesson.predict()
    lessons._design_workers.clear()
    assert prediction_lesson.load()["exercise"][2]["evaluation"] == "failed"


def test_prediction_budget_keeps_explanation_closed(prediction_lesson, monkeypatch):
    """Model bütçesi doluyken tahmini kaydetmez ve açıklamayı açmaz."""
    from dokuders.api import lessons

    def reject(ctx):
        """Dolu model bütçesini taklit eder."""
        raise lessons.HTTPException(429, "Sınır doldu.")

    monkeypatch.setattr(lessons, "limit_model_operation", reject)
    with pytest.raises(lessons.HTTPException) as error:
        prediction_lesson.predict()
    assert error.value.status_code == 429
    assert prediction_lesson.load()["exercise"][2]["submitted"] is False and not prediction_lesson.jobs


def test_prediction_does_not_affect_completion_or_chat(conn, learner_id, prediction_lesson, monkeypatch):
    """Yanlış tahmin dersi bitirmez ya da engellemez, sohbet alıştırmayı seçer, yazar sonucu türüyle görür."""
    from dokuders.api import lessons

    lesson, selected = prediction_lesson, []
    course_id, lesson_id = lesson.args

    def stop_chat(ctx):
        """Sohbeti bağlam seçildikten sonra, model çağrılmadan keser."""
        raise lessons.HTTPException(429, "Sınır doldu.")

    monkeypatch.setattr(lessons.repo, "get_exercise_submission", lambda *a: selected.append(a[-1]))
    lesson.predict()
    lesson.jobs.pop()()
    lessons.answer_quiz(course_id, lesson_id, lessons.QuizRequest(block_index=1, chosen_option=0), lesson.ctx)
    view = lesson.load()
    assert view["progress"] == "in_progress" and view["chat_mode"] == "ipucu"
    lessons.submit_exercise(course_id, lesson_id, lessons.ExerciseRequest(block_index=3, answer="Test"), lesson.ctx)
    view = lesson.load()
    assert view["progress"] == "completed" and view["chat_mode"] == "normal"

    monkeypatch.setattr(lessons, "limit_model_operation", stop_chat)
    with pytest.raises(lessons.HTTPException):
        lessons.chat_send(lesson.ctx, course_id, lesson_id, "Cevabım nasıl?")
    assert selected == [3]

    module = repo.get_course_tree(conn, learner_id, course_id)["modules"][0]
    results, = lessons._previous_lesson_results(conn, lesson.ctx, [(module, module["lessons"][0])])
    item, = results["exercises"]
    assert (item["block_type"], item["verdict"], item["concepts"]) == ("code", "Yanlış", ["Mock"])


def test_legacy_code_block_without_concepts_is_evaluated_without_mastery(conn, prediction_lesson):
    """Kavramsız eski kod bloğu okunur ve değerlendirilir, ama hakimiyet kanıtı üretmez."""
    lesson = prediction_lesson
    conn.execute("UPDATE lessons SET content = content #- '{blocks,2,concepts}' WHERE id = %s", (lesson.args[1],))
    assert lesson.load()["content"]["blocks"][2]["concepts"] == []
    lesson.predict()
    lesson.jobs.pop()()
    assert lesson.load()["exercise"][2]["evaluation"] == "done"
    assert lesson.models[-1].concepts == {}


def test_lesson_neighbours_cross_module_boundary(conn, learner_id, course_id, prediction_lesson):
    """Önceki ve sonraki ders kimlikleri modül sınırını geçer, uçlarda boş kalır."""
    from dokuders.api import lessons

    tree = repo.get_course_tree(conn, learner_id, course_id)
    ids = [lesson["id"] for module in tree["modules"] for lesson in module["lessons"]]
    views = [lessons.get_lesson(course_id, lesson_id, prediction_lesson.ctx) for lesson_id in ids]
    assert len(tree["modules"]) == 2
    assert [view["previous_lesson_id"] for view in views] == [None, *ids[:-1]]
    assert [view["next_lesson_id"] for view in views] == [*ids[1:], None]


@pytest.mark.parametrize("evaluation_first, evaluation_fails", [
    (False, False), (True, False), (True, True), (False, True),
])
def test_f11_waits_for_evaluation_then_advances(
    conn, learner_id, curriculum, monkeypatch, evaluation_first, evaluation_fails,
):
    """Gerçek ders kilidi altında son quiz ve değerlendirme sırasının sonucu değiştirmediğini sınar."""
    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    ctx = LearnerContext(learner_id, "owner", "test-model", "test-key")
    course_id = make_course(conn, learner_id, curriculum)
    first = make_lesson(conn, learner_id, course_id)
    modules = repo.get_course_tree(conn, learner_id, course_id)["modules"]
    for module in modules:
        repo.mark_module_ingested(conn, learner_id, module["id"])
    next_id = modules[0]["lessons"][1]["id"]
    jobs, calls = [], []
    store = InMemoryStore()

    def refresh(connection, store_arg, owner, *, reflect=None):
        """Yansıtma çalışırken başarılı değerlendirmenin ve olayın kaydedildiğini denetler."""
        if reflect is None:
            return
        states = repo.get_exercise_evaluations(connection, owner, first)
        assert states[2]["evaluation"] == "done"
        events = repo.selected_learning_events(connection, owner, lesson_id=first)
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
    if not evaluation_first:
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
    with pytest.raises(lessons.HTTPException, match="sonuçları işleniyor"):
        lessons.start_generation(course_id, next_id, ctx)
    lessons.submit_exercise(course_id, first, exercise, ctx)
    assert len(jobs) == 1
    jobs.pop(0)()
    assert not jobs and calls == [("reflection", first), ("generation", next_id)]


def test_f11_adaptation_reads_owner_results_and_keeps_note_out_of_showcase(
    conn, learner_id, course_id, lesson_id, curriculum, monkeypatch,
):
    """Yazarın önceki yöntemi ve sonucu okuyabildiğini, notun vitrinden saklandığını doğrular.

    Uyarlama notu sahibin özel ders görünümüne aittir. Öğrencinin özel ders
    ekranı notu ayrı bir alanda görür, dersin açık içerik görünümü ise dışarıda tutar.
    """
    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    owner_ctx = LearnerContext(learner_id, "owner", "model", "test-key")
    monkeypatch.setattr(lessons, "learner_connection", lambda ctx: nullcontext(conn))
    repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 1)
    repo.record_quiz_attempt(conn, learner_id, lesson_id, 1, 0)
    submission = repo.add_exercise_submission(conn, learner_id, lesson_id, 2, "Cevap")
    repo.save_exercise_feedback(
        conn, learner_id, submission, "partial", "Girdiyi yeniden incele.", misconception="Girdi ile çıktı karıştı.",
    )
    tree = repo.get_course_tree(conn, learner_id, course_id)
    module = tree["modules"][0]
    previous = lessons._previous_lesson_results(conn, owner_ctx, [(module, module["lessons"][0])])
    note = "Önceki denemede girdi karıştırıldı."
    assert previous == [{
        "title": "Z dersi",
        "adaptation_note": note,
        "quizzes": [{"question": "Girdi hangisi?", "wrong_choices": ["Çıktı"], "attempts": 2, "concepts": ["Fixture"]}],
        "exercises": [{"block_type": "exercise", "verdict": "Kısmen", "concepts": ["Fixture"], "misconception": "Girdi ile çıktı karıştı.", "feedback": "Girdiyi yeniden incele."}],
    }]
    view = lessons.get_lesson(course_id, lesson_id, owner_ctx)
    assert view["adaptation_note"] == note
    assert "adaptation_note" not in view["content"]
    stored_note = conn.execute("SELECT adaptation_note FROM lessons WHERE id = %s", (lesson_id,)).fetchone()["adaptation_note"]
    assert stored_note == note
    owner = repo.get_owner_id(conn)
    owner_course = make_course(conn, owner, curriculum)
    owner_lesson = make_lesson(conn, owner, owner_course)
    # Vitrin kontrolü boş geçmesin: sahibin kendi dersinde de bir uyarlama notu olsun.
    owner_note = "SAHIP-UYARLAMA-NOTU"
    conn.execute("UPDATE lessons SET adaptation_note = %s WHERE id = %s", (owner_note, owner_lesson))
    repo.set_showcase(conn, owner, owner_course, True)
    showcase = repo.get_showcase_lesson(conn, owner_lesson)
    assert "adaptation_note" not in showcase and owner_note not in repr(showcase) and note not in repr(showcase)


def test_f11_reflection_and_profile_corrections_on_committed_events(committed_learner_events, monkeypatch, caplog):
    """Gerçek olaylar sahte LLM ile yansıtılır, profil özetlenir ve düzeltme kilitlenir."""
    from fastapi.testclient import TestClient

    from dokuders.agents.reflector import agent
    from dokuders.api import learner, main, profile

    conn, learner_id, _, store = committed_learner_events
    ctx = learner.LearnerContext(learner_id, "owner", "model", "test-key")
    marker = "GIZLI_RUBRIK_KOD_ACIKLAMASI"
    event = repo.log_event(conn, learner_id, "quiz_attempt", {
        "question": "Girdi hangisi?", "is_correct": True, "attempt_no": 2, "concepts": ["Fixture"],
        "rubric": marker, "correct_option": 1, "explanation": marker, "code_explanation": marker,
    })
    # Hesaplama olayı önce tüketse bile yansıtıcının bağımsız konumu ilk denemeyi görür.
    refresh_learner_model(conn, store, learner_id)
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
    first = refresh_learner_model(conn, store, learner_id, agent.make_reflector(ctx))
    [observation] = first.observations
    assert f'"id": {event}' in prompts[0]
    repo.log_event(conn, learner_id, "quiz_attempt", {
        "question": "Girdi hangisi?", "is_correct": False, "attempt_no": 1, "concepts": ["Fixture"],
    })
    second = refresh_learner_model(conn, store, learner_id, agent.make_reflector(ctx))
    assert second.observations == first.observations and second.concepts[":fixture"].attempts == 2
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
    assert client.post("/learner/corrections", json=payload | {"observation_id": "yok"}).status_code == 404
