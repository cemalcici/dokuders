"""F06 canlı denemesi: öğrenci modeli iki kurs boyunca olaylardan öğreniyor mu.

Gerçek PostgreSQL ve süreç içi Store kullanır. LLM çağırmaz: F11'deki
yansıtıcının yerine sabit bir `reflect` fonksiyonu gözlem ekler. Sonda kendi
kurslarını ve olaylarını siler. Öğrenci modeli yalnız süreç belleğinde tutulur.
Geçici sahip olaylarını başka bir yenilemenin işlememesi için denemeyi etkin
öğrenci işlemi olmayan bir geliştirme ortamında çalıştır.
    docker compose exec web python /app/evals/probe_learner_model.py
"""

from uuid import uuid4

import psycopg
from langgraph.store.memory import InMemoryStore
from psycopg.rows import dict_row

from dokuders.config import get_pg_dsn
from dokuders.crypto import LearnerCipher, derive_keys, new_session_token
from dokuders.db import repo
from dokuders.lessons.schemas import Curriculum, LessonContent
from dokuders.memory import (
    LearnerModel, ProfileUpdate, context_for_prompt, delete_learner_memory, put_learner_model, refresh_learner_model,
)

SRC = [{"url": "https://docs.getdbt.com/docs/build/unit-tests", "heading": "Unit tests"}]


def make_course(conn, learner_id: int, slug: str, goal: str) -> tuple[int, int]:
    """Tek dersli, quiz ve alıştırmalı bir kurs kurar ve dersin kimliğini döner."""
    course_id = repo.create_course(conn, learner_id, title=goal, goal=goal, source_slug=slug,
                                   thread_id=f"probe-{slug}-{uuid4()}", embedding_model="probe")
    repo.save_curriculum(conn, learner_id, course_id, Curriculum.model_validate({
        "modules": [{"title": "M1", "summary": "", "page_urls": [], "lessons": [{"title": "D1", "objective": ""}]}],
        "glossary": [
            {"term": "fixture", "explanation": "Test girdisi", "source_url": None},
            {"term": "assertion", "explanation": "Sonuç doğrulaması", "source_url": None},
            {"term": "mock", "explanation": "Sahte bağımlılık", "source_url": None},
        ],
    }))
    repo.approve_course(conn, learner_id, course_id)
    lesson_id = repo.get_course_tree(conn, learner_id, course_id)["modules"][0]["lessons"][0]["id"]
    repo.save_lesson_content(conn, learner_id, lesson_id, LessonContent.model_validate({"title": "D1", "summary": "", "blocks": [
        {"type": "explanation", "markdown": "Fixture...", "sources": SRC},
        {"type": "quiz", "question": "Fixture ne işe yarar?", "correct_option": 0, "concepts": ["fixture"], "sources": SRC,
         "options": [{"text": "Test girdisi sağlar", "explanation": "Doğru"}, {"text": "Modeli derler", "explanation": "Yanlış"}]},
        {"type": "exercise", "prompt": "Bir fixture yaz.", "rubric": "Girdi ver.", "concepts": ["fixture"], "sources": SRC},
    ]}))
    return course_id, lesson_id


def reflect(model, events):
    """Yansıtıcının yerine geçer: yanlış quiz denemesini kanıt göstererek yanılgı gözlemi ekler."""
    wrong = [e["id"] for e in events if e["kind"] == "quiz_attempt" and not e["payload"]["is_correct"]]
    if not wrong:
        return ProfileUpdate(add=[], update=[], retire=[])
    return ProfileUpdate(add=[{"kind": "misconception", "confidence": 0.7, "evidence": wrong,
                               "text": "Fixture'ı derleme adımıyla karıştırıyor."}], update=[], retire=[])


store = InMemoryStore()
created = []
try:
    with psycopg.connect(get_pg_dsn(), row_factory=dict_row) as conn:
        learner_id = repo.get_owner_id(conn)
        # Deneme öncesi sahip olaylarını deneme modeline katma.
        latest = conn.execute(
            "SELECT COALESCE(max(id), 0) AS id FROM learning_events WHERE learner_id = %s",
            (learner_id,),
        ).fetchone()["id"]
        put_learner_model(conn, store, learner_id, LearnerModel(last_event_id=latest))
        # Kurs 1 (dbt): yanlış sonra doğru quiz, kısmen doğru alıştırma, sohbet sorusu, ders bitti.
        c1, l1 = make_course(conn, learner_id, "dbt", "dbt unit test")
        created.append(c1)
        repo.record_grilling_answer(conn, learner_id, c1, "Hangi seviyedesin?", "SQL biliyorum, test yazmadım")
        repo.set_progress(conn, learner_id, l1, "in_progress")
        repo.record_quiz_attempt(conn, learner_id, l1, 1, 1)
        repo.record_quiz_attempt(conn, learner_id, l1, 1, 0)
        sub = repo.add_exercise_submission(conn, learner_id, l1, 2, "given ile girdi verdim")
        repo.save_exercise_feedback(conn, learner_id, sub, "partial", "Beklenen çıktı eksik.")
        repo.record_chat_question(conn, learner_id, l1, "Fixture ile seed farkı ne?")
        repo.set_progress(conn, learner_id, l1, "completed")
        conn.commit()
        m1 = refresh_learner_model(conn, store, learner_id, reflect=reflect)
        print("Kurs 1 sonrası:", {k: round(v.score, 3) for k, v in m1.concepts.items()},
              [(o.kind, o.text, o.evidence) for o in m1.observations], "watermark", m1.last_event_id)

        # Kurs 2 (pyspark): yeni kurs, model sıfırlanmadan devam ediyor.
        c2, _ = make_course(conn, learner_id, "pyspark", "PySpark unit test")
        created.append(c2)
        conn.commit()
        m2 = refresh_learner_model(conn, store, learner_id)
        print("Kurs 2 açılınca aynı model:", m2.observations[0].text if m2.observations else None)
        print(context_for_prompt(m2))
        print("Yeni olay yokken ikinci yenileme watermark:", refresh_learner_model(conn, store, learner_id).last_event_id)
finally:
    # Önce bu kursların olaylarını sil ki kurs silinince bağları kopmasın.
    if created:
        with psycopg.connect(get_pg_dsn()) as conn:
            conn.execute(
                "DELETE FROM learning_events WHERE learner_id = %s AND course_id = ANY(%s)",
                (learner_id, created),
            )
            conn.execute("DELETE FROM courses WHERE learner_id = %s AND id = ANY(%s)", (learner_id, created))
        print("Deneme kursları ve olayları temizlendi.")


def probe_visitor() -> None:
    """Ziyaretçi kursunun ham satırını ve açılmış hedefini yan yana gösterir.

    Yapay örnek kullanmak, deneme çıktısında gerçek öğrenci içeriği
    göstermeden PostgreSQL'in ne sakladığını görmeyi sağlar.

    Raises:
        psycopg.Error: Deneme sırasında veritabanı işlemi başarısız olursa.
    """
    visitor_store = InMemoryStore()
    with psycopg.connect(get_pg_dsn(), autocommit=True, row_factory=dict_row) as conn:
        # Gerçek öğrenci verisinden ayrı, tek kullanımlık bir oturum aç.
        token = new_session_token()
        visitor_id = repo.get_or_create_visitor(conn, token)
        try:
            cipher = LearnerCipher(derive_keys(token)[1], visitor_id)
            course_id = repo.create_course(
                conn, visitor_id, title="Deneme kursu", goal="GIZLI_DENEME_HEDEFI",
                source_slug="dbt", thread_id=f"probe-visitor-{uuid4()}", embedding_model="probe", cipher=cipher,
            )
            refresh_learner_model(conn, visitor_store, visitor_id, cipher=cipher)

            # Yapay içeriğin ham satırını repository'nin açtığı hedefle karşılaştır.
            raw = conn.execute(
                "SELECT row_to_json(courses)::text AS data FROM courses WHERE id = %s", (course_id,),
            ).fetchone()["data"]
            opened = repo.get_course_tree(conn, visitor_id, course_id, cipher=cipher)["goal"]
            assert opened == "GIZLI_DENEME_HEDEFI" and opened not in raw
            print("Ziyaretçi ham satırı:", raw, "| Açılan hedef:", opened)
        finally:
            repo.delete_learner(conn, visitor_id)
            delete_learner_memory(visitor_store, visitor_id)


probe_visitor()
