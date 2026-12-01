"""Repository işlemlerini gerçek PostgreSQL üzerinde sınar."""

import os
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from langgraph.store.memory import InMemoryStore
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from dokuders import db
from dokuders.db import repo
from dokuders.lessons.schemas import Curriculum, LessonContent
from dokuders.memory import LearnerModel, ProfileUpdate, get_learner_model, put_learner_model, refresh_learner_model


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


def test_log_event_rejects_unknown_kind_without_db():
    """Bilinmeyen olay türü için bağlantıya erişmeden açık hata verir."""
    with pytest.raises(ValueError, match="Bilinmeyen öğrenme olayı"):
        repo.log_event(None, "unknown", {})


def test_event_payloads_and_ordering(conn, course_id, lesson_id):
    """Her yazının doğru bağlam ve yükle tam bir olay oluşturduğunu doğrular."""
    created = conn.execute("SELECT id FROM learning_events WHERE course_id = %s", (course_id,)).fetchall()
    assert len(created) == 1
    course_event = created[0]["id"]

    # Kurs, ders ve blok düzeyinde günlüğe olay yazan yolları çalıştır.
    grilling = repo.record_grilling_answer(conn, course_id, "Amacın ne?", "Test yazmak")
    repo.record_quiz_attempt(conn, lesson_id, 1, 1)
    submission_id = repo.add_exercise_submission(conn, lesson_id, 2, "Bir test")
    repo.save_exercise_feedback(conn, submission_id, "partial", "Girdi ekle.")
    chat = repo.record_chat_question(conn, lesson_id, "Fixture ne işe yarar?")
    repo.set_progress(conn, lesson_id, "completed")

    # Tam kayıtları, başlangıç kimliğinin hariç tutulduğunu ve sayfa sınırını denetle.
    events = repo.events_since(conn, course_event - 1)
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
        }),
        ("chat_question", lesson_id, {"question": "Fixture ne işe yarar?"}),
        ("lesson_completed", lesson_id, {}),
    ]
    assert events[1]["id"] == grilling and events[4]["id"] == chat
    assert repo.events_since(conn, course_event, limit=2) == events[1:3]


def test_completion_event_requires_transition(conn, lesson_id):
    """Yalnız tamamlanmaya girişte olay yazıldığını doğrular."""
    initial_watermark = conn.execute("SELECT max(id) AS id FROM learning_events").fetchone()["id"]
    for status in ("in_progress", "completed", "completed", "in_progress", "completed", "completed"):
        repo.set_progress(conn, lesson_id, status)
    assert [event["kind"] for event in repo.events_since(conn, initial_watermark)] == ["lesson_completed"] * 2


def test_event_survives_course_deletion(conn, course_id, lesson_id):
    """Kurs ve ders silinince öğrencinin olay kanıtı silinmez."""
    event_id = repo.record_chat_question(conn, lesson_id, "Fixture nedir?")
    conn.execute("DELETE FROM courses WHERE id = %s", (course_id,))
    [event] = repo.events_since(conn, event_id - 1)
    assert (event["id"], event["course_id"], event["lesson_id"]) == (event_id, None, None)
    assert event["payload"] == {"question": "Fixture nedir?"}


def test_old_lesson_without_concepts_can_still_be_answered(conn, lesson_id):
    """Kavram alanı eklenmeden kaydedilmiş derslerin cevap anahtarını korur."""
    old_content = repo.get_lesson_content(conn, lesson_id).model_dump()
    for index in (1, 2):
        del old_content["blocks"][index]["concepts"]
    conn.execute("UPDATE lessons SET content = %s WHERE id = %s", (Jsonb(old_content), lesson_id))
    assert repo.get_lesson_content(conn, lesson_id).blocks[1].concepts == []
    assert repo.record_quiz_attempt(conn, lesson_id, 1, 0)["is_correct"]
    submission_id = repo.add_exercise_submission(conn, lesson_id, 2, "Bir test")
    repo.save_exercise_feedback(conn, submission_id, "correct", "Girdi var.")
    events = conn.execute("SELECT payload FROM learning_events WHERE lesson_id = %s ORDER BY id", (lesson_id,)).fetchall()
    assert [event["payload"]["concepts"] for event in events] == [[], []]


@pytest.fixture
def committed_learner_events():
    """Yenilemeye commit edilmiş olaylar sağlar ve yalnız kendi kayıtlarını siler."""
    dsn = os.getenv("TEST_PG_DSN")
    if not dsn:
        pytest.skip("TEST_PG_DSN tanımlı değil")

    db.apply_schema(dsn)
    with psycopg.connect(dsn, autocommit=True, connect_timeout=2, row_factory=dict_row) as conn:
        course_id = repo.create_course(
            conn, title="Öğrenci modeli testi", goal="Birim testleri", source_slug="dbt",
            thread_id=f"f06-refresh-{uuid4()}", embedding_model="test-model",
        )
        try:
            original = conn.execute(
                "SELECT id FROM learning_events WHERE course_id = %s", (course_id,)
            ).fetchone()["id"]
            store = InMemoryStore()
            put_learner_model(store, LearnerModel(last_event_id=original - 1))
            yield conn, course_id, store
        finally:
            with conn.transaction():
                rows = conn.execute("SELECT id FROM learning_events WHERE course_id = %s", (course_id,)).fetchall()
                conn.execute("DELETE FROM learning_events WHERE id = ANY(%s)", ([row["id"] for row in rows],))
                conn.execute("DELETE FROM courses WHERE id = %s", (course_id,))


@pytest.mark.parametrize("failure", ["malformed_quiz", "missing_evidence", "none"])
def test_refresh_saves_mastery_despite_invalid_input(committed_learner_events, failure, caplog):
    """Bozuk deneme veya yansıtma çıktısı geçerli denemeleri ve watermark'ı durdurmaz."""
    conn, course_id, store = committed_learner_events
    first = repo.log_event(conn, "quiz_attempt", {
        "is_correct": False, "attempt_no": 1, "concepts": ["Fixture"],
    }, course_id=course_id)
    if failure == "malformed_quiz":
        bad = repo.log_event(conn, "quiz_attempt", {"is_correct": True, "concepts": ["Fixture"]}, course_id=course_id)
    elif failure == "missing_evidence":
        # Watermark altında günlükte karşılığı olmayan bir kimlik ayır.
        bad = conn.execute("SELECT nextval(pg_get_serial_sequence('learning_events', 'id')) AS id").fetchone()["id"]
    last = repo.log_event(conn, "quiz_attempt", {
        "is_correct": True, "attempt_no": 2, "concepts": ["Fixture"],
    }, course_id=course_id)

    def reflect(model, events):
        """Günlükte olmayan kanıtı döndürür veya çıktı vermez."""
        if failure == "missing_evidence":
            return ProfileUpdate(add=[{
                "kind": "goal", "text": "Test yazmak.", "confidence": 0.8, "evidence": [bad],
            }])
        return None

    initial = get_learner_model(store).last_event_id + 1
    model = refresh_learner_model(conn, store, None if failure == "malformed_quiz" else reflect)
    mastery = model.concepts["fixture"]
    assert (mastery.attempts, mastery.credit, mastery.score) == (2, 0.5, 1.5 / 4)
    assert mastery.evidence == [first, last]
    assert model.last_event_id == last
    assert model.observations == []
    assert get_learner_model(store) == model
    expected_warning = f"{bad} kimlikli" if failure == "malformed_quiz" else f"{initial}–{last} kimlik aralığı"
    assert expected_warning in caplog.text


def test_refresh_rejects_open_transaction(committed_learner_events):
    """Yenileme açık transaction'da başlamaz ve Store'a yazmaz."""
    conn, _, store = committed_learner_events
    before = get_learner_model(store)
    with conn.transaction(), pytest.raises(ValueError, match="commit"):
        refresh_learner_model(conn, store)
    assert get_learner_model(store) == before


def test_refresh_keeps_learner_corrections_across_batches(committed_learner_events, caplog):
    """Öğrencinin kilitlediği gözlemi korur ve diğer yansıtma işlemlerini uygular."""
    conn, course_id, store = committed_learner_events
    first = repo.log_event(conn, "chat_question", {"question": "Fixture nedir?"}, course_id=course_id)

    def reflect(model, events):
        """İlk sohbet olayına dayanarak bir gözlem ekler."""
        return ProfileUpdate(add=[{
            "kind": "misconception", "text": "Fixture kavramında zorlanıyor.",
            "confidence": 0.8, "evidence": [first],
        }])

    reflected = refresh_learner_model(conn, store, reflect)
    [observation] = reflected.observations
    saved = store.get(("learner",), "model")

    def unexpected_reflection(model, events):
        """Yeni olay yokken yansıtmanın çağrılmadığını denetler."""
        pytest.fail("Boş grupta yansıtma çalıştı.")

    assert refresh_learner_model(conn, store, unexpected_reflection) == reflected
    assert store.get(("learner",), "model") == saved

    malformed = repo.log_event(conn, "learner_correction", None, course_id=course_id)
    missing = repo.log_event(conn, "learner_correction", {
        "observation_id": "missing", "action": "retire",
    }, course_id=course_id)
    edit = repo.log_event(conn, "learner_correction", {
        "observation_id": observation.id, "action": "edit", "text": "Fixture biliyorum.",
    }, course_id=course_id)
    edited = refresh_learner_model(conn, store)
    assert edited.observations[0].locked_by_learner
    assert edited.observations[0].text == "Fixture biliyorum."
    assert edited.observations[0].evidence == [first, edit]
    assert f"{malformed} kimlikli" in caplog.text
    assert f"{missing} kimlikli" in caplog.text

    chat = repo.log_event(conn, "chat_question", {"question": "Mock nedir?"}, course_id=course_id)

    def competing_reflect(model, events):
        """Önceki grupta kilitlenen gözleme iki işlem ve bağımsız bir ekleme önerir."""
        return ProfileUpdate(
            update=[{"id": observation.id, "text": "Yanılgı sürüyor.", "evidence": [chat]}],
            retire=[{"id": observation.id, "reason": "Artık geçerli değil.", "evidence": [chat]}],
            add=[{"kind": "goal", "text": "Mock öğrenmek.", "confidence": 0.8, "evidence": [first, chat]}],
        )

    competing = refresh_learner_model(conn, store, competing_reflect)
    locked, added = competing.observations
    assert locked == edited.observations[0]
    assert added.text == "Mock öğrenmek."
    assert added.evidence == [first, chat]
    assert observation.id in caplog.text

    repo.log_event(conn, "exercise_feedback", {
        "verdict": "correct", "concepts": ["Fixture"],
    }, course_id=course_id)
    retirement = repo.log_event(conn, "learner_correction", {
        "observation_id": added.id, "action": "retire",
    }, course_id=course_id)

    def broken_reflect(model, events):
        """Çağrı hata verse de hesaplamanın ve öğrenci düzeltmesinin korunduğunu sınar."""
        model.observations.clear()
        raise RuntimeError("Yansıtma başarısız.")

    retired = refresh_learner_model(conn, store, broken_reflect)
    assert retired.last_event_id == retirement
    assert retired.concepts["fixture"].score == 2 / 3
    assert retired.observations[1].status == "retired"
    assert retired.observations[1].locked_by_learner
    assert retired.observations[1].evidence == [first, chat, retirement]
    assert retired.observations[1].last_seen == retirement
    assert "yansıtma atlandı" in caplog.text
    assert get_learner_model(store) == retired


def test_quiz_attempt_rolls_back_when_event_write_fails(conn, lesson_id, monkeypatch):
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
            repo.record_quiz_attempt(conn, lesson_id, 1, 1)
    assert conn.execute("SELECT id FROM learning_events WHERE lesson_id = %s", (lesson_id,)).fetchall() == []
    assert repo.record_quiz_attempt(conn, lesson_id, 1, 0)["attempt_no"] == 1
