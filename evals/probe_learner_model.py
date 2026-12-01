"""F06 canlı denemesi: öğrenci modeli iki kurs boyunca olaylardan öğreniyor mu.

Gerçek PostgreSQL ve gerçek PostgresStore kullanır. LLM çağırmaz: F11'deki
yansıtıcının yerine sabit bir `reflect` fonksiyonu gözlem ekler. Sonda kendi
kurslarını, olaylarını ve Store kaydını siler, böylece demo verisine dokunmaz.
    docker compose exec api python /app/evals/probe_learner_model.py
"""

import psycopg
from psycopg.rows import dict_row

from dokuders.config import get_pg_dsn
from dokuders.db import repo
from dokuders.lessons.schemas import Curriculum, LessonContent
from dokuders.memory import (
    ProfileUpdate, context_for_prompt, get_learner_model, get_store, refresh_learner_model,
)

SRC = [{"url": "https://docs.getdbt.com/docs/build/unit-tests", "heading": "Unit tests"}]


def make_course(conn, slug: str, goal: str) -> int:
    """Tek dersli, quiz ve alıştırmalı bir kurs kurar ve dersin kimliğini döner."""
    course_id = repo.create_course(conn, title=goal, goal=goal, source_slug=slug,
                                   thread_id=f"probe-{slug}", embedding_model="probe")
    repo.save_curriculum(conn, course_id, Curriculum.model_validate({
        "modules": [{"title": "M1", "summary": "", "page_urls": [], "lessons": [{"title": "D1", "objective": ""}]}],
        "glossary": [{"term": "fixture", "explanation": "Test girdisi", "source_url": None}]}))
    repo.approve_course(conn, course_id)
    lesson_id = conn.execute(
        "SELECT l.id FROM lessons l JOIN modules m ON m.id = l.module_id WHERE m.course_id = %s", (course_id,)
    ).fetchone()["id"]
    repo.save_lesson_content(conn, lesson_id, LessonContent.model_validate({"title": "D1", "summary": "", "blocks": [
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


store = get_store()
created = []
try:
    with psycopg.connect(get_pg_dsn(), row_factory=dict_row) as conn:
        # Kurs 1 (dbt): yanlış sonra doğru quiz, kısmen doğru alıştırma, sohbet sorusu, ders bitti.
        c1, l1 = make_course(conn, "dbt", "dbt unit test")
        created.append(c1)
        repo.record_grilling_answer(conn, c1, "Hangi seviyedesin?", "SQL biliyorum, test yazmadım")
        repo.set_progress(conn, l1, "in_progress")
        repo.record_quiz_attempt(conn, l1, 1, 1)
        repo.record_quiz_attempt(conn, l1, 1, 0)
        sub = repo.add_exercise_submission(conn, l1, 2, "given ile girdi verdim")
        repo.save_exercise_feedback(conn, sub, "partial", "Beklenen çıktı eksik.")
        repo.record_chat_question(conn, l1, "Fixture ile seed farkı ne?")
        repo.set_progress(conn, l1, "completed")
        conn.commit()
        m1 = refresh_learner_model(conn, store, reflect=reflect)
        print("Kurs 1 sonrası:", {k: round(v.score, 3) for k, v in m1.concepts.items()},
              [(o.kind, o.text, o.evidence) for o in m1.observations], "watermark", m1.last_event_id)

        # Kurs 2 (pyspark): yeni kurs, model sıfırlanmadan devam ediyor.
        c2, _ = make_course(conn, "pyspark", "PySpark unit test")
        created.append(c2)
        conn.commit()
        m2 = refresh_learner_model(conn, store)
        print("Kurs 2 açılınca aynı model:", m2.observations[0].text if m2.observations else None)
        print(context_for_prompt(m2))
        print("Yeni olay yokken ikinci yenileme watermark:", refresh_learner_model(conn, store).last_event_id)
finally:
    # Deneme verisini temizle; uygulama kodunda silme fonksiyonu yok, bu yalnız deneme betiğinde.
    with psycopg.connect(get_pg_dsn(), autocommit=True) as conn:
        conn.execute("DELETE FROM learning_events WHERE course_id = ANY(%s)", (created,))
        conn.execute("DELETE FROM courses WHERE id = ANY(%s)", (created,))
        conn.execute("DELETE FROM learning_events WHERE course_id IS NULL AND lesson_id IS NULL AND kind = 'course_requested' AND payload->>'goal' LIKE '%%unit test'")
    store.delete(("learner",), "model")
    print("temizlendi; Store:", get_learner_model(store).last_event_id)
