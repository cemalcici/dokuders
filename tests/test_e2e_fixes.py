"""Canlı akışta bulunan kurs, rota ve hakimiyet hatalarını sınar."""

from types import SimpleNamespace

from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from langgraph.types import Command
from test_f16 import PAGE, PATH, SOURCE, STAGE
from test_repo import committed_learner_events as committed_learner_events
from test_repo import curriculum as curriculum
from test_repo import test_schema as test_schema
from test_web import courses as courses
from test_web import path_root

from dokuders import db, memory
from dokuders.agents.path import tools
from dokuders.api import courses as course_service
from dokuders.api import learner, main, paths
from dokuders.db import repo
from dokuders.lessons.schemas import LearningPath


def test_list_courses_requires_owner_and_includes_progress(committed_learner_events, curriculum, owner_key):
    """Sahip uç noktası ve servis aynı alanları, sayıları ve sırayı döndürür."""
    conn, owner, course_id, _ = committed_learner_events
    repo.save_curriculum(conn, owner, course_id, curriculum)
    lesson = repo.get_course_tree(conn, owner, course_id)["modules"][0]["lessons"][0]["id"]
    repo.set_progress(conn, owner, lesson, "completed")
    repo.set_showcase(conn, owner, course_id, True)
    path_id = repo.create_learning_path(conn, owner, "Rota", "course-list-path")
    repo.save_path_state(conn, owner, path_id, "active", path=LearningPath.model_validate(PATH))
    newer = repo.create_course(
        conn, owner, title="Rota kursu", goal="Modeller", source_slug="dbt",
        thread_id="course-list-new", embedding_model="test", path_id=path_id, path_stage=0,
    )

    client = TestClient(main.create_api())
    assert client.get("/courses").status_code == 401
    response = client.get("/courses", headers={"X-Owner-Key": owner_key})
    assert response.status_code == 200
    created_at = conn.execute("SELECT created_at FROM courses WHERE id = %s", (course_id,)).fetchone()["created_at"]
    items = response.json()
    assert items == course_service.list_courses(learner.LearnerContext(owner, "owner", "test", ""))
    assert course_service.list_courses(learner.LearnerContext(-1, "owner", "test", "")) == []
    assert items[0]["id"] == newer and items[0]["path_id"] == path_id
    assert items[0]["status"] == "grilling" and items[0]["lesson_count"] == 0
    assert items[1] == {
        "id": course_id, "title": "Öğrenci modeli testi", "goal": "Birim testleri",
        "source_slug": "dbt", "source_name": "dbt", "status": "awaiting_approval", "has_brief": False,
        "ingested": False, "module_count": 2,
        "lesson_count": 3, "completed_lesson_count": 1, "is_showcase": True,
        "path_id": None, "created_at": created_at.isoformat(),
    }


def test_path_resume_and_paused_views_hide_old_progress(monkeypatch, courses):
    """Cevap yeni ilerlemeyi bekler, kesinti ve bitiş satırı gizler."""
    _, _, state = path_root(courses)
    board = paths.ProgressBoard()
    monkeypatch.setattr(paths, "path_progress", board)
    monkeypatch.setattr(paths, "_workers", set())
    monkeypatch.setattr(paths, "limit_model_operation", lambda ctx: None)
    monkeypatch.setattr(paths, "Thread", lambda **kwargs: SimpleNamespace(start=lambda: None))
    board.set_status(23, "grilling")
    board.add(23, "toc", "İçindekiler okunuyor: Apache Airflow")
    old_progress = board.snapshot(23)[1]
    question = {"number": 1, "question": "Hangi araç?", "why": "Kapsam", "options": ["dbt", "Spark"], "suggested": 0}
    for step in (
        {"status": "grilling", "question": question},
        {"status": "proposal", "proposal": PATH},
        {"status": "done"},
    ):
        state._apply(step | {"progress": old_progress})
        assert state.path_progress == ""

    step = paths.launch_path(learner.LearnerContext(1, "owner", "test", ""), 23, Command(resume="dbt"))
    assert board.snapshot(23)[1] == []
    state._apply(step)
    assert state.path_progress == "Rota hazırlanıyor…"
    board.add(23, "toc", "İçindekiler okunuyor: dbt")
    state._apply(step | {"progress": board.snapshot(23)[1]})
    assert state.path_progress == "İçindekiler okunuyor: dbt"


def test_submit_path_uses_goal_and_real_answers_for_source_scope(monkeypatch):
    """Kurs geçmişi ve taslak cevapları yeni araç için kanıt sayılmaz."""
    airflow = {"slug": "airflow", "name": "Apache Airflow"}
    airflow_page = PAGE | {"source_slug": "airflow"}
    monkeypatch.setattr(tools.course_tools, "list_sources", lambda: [SOURCE, airflow])
    path = LearningPath.model_validate(PATH | {
        "stages": [STAGE, STAGE | {"source_slug": "airflow", "focus": [airflow_page]}],
        "answers": [{"question": "Hangi araç?", "answer": "Airflow"}],
    })
    runtime = SimpleNamespace(state={
        "messages": [HumanMessage(content="<kurs_gecmisi>Airflow</kurs_gecmisi><ogrenci_istegi>dbt'yi öğren</ogrenci_istegi>")],
        "toc_entries": [PAGE, airflow_page],
        "grilling_answers": [{"question": "Airflow ister misin?", "answer": "Yalnız dbt"}],
    }, tool_call_id="path")
    result = tools.submit_path.func(path, runtime)
    assert isinstance(result, str) and "airflow" in result
    monkeypatch.setattr(tools, "get_stream_writer", lambda: lambda event: None)
    runtime.state["grilling_answers"][0]["answer"] = "Apache Airflow'la da çalışacağım."
    result = tools.submit_path.func(path, runtime)
    assert isinstance(result, Command)
    assert result.update["proposal"]["answers"] == runtime.state["grilling_answers"]



def test_submit_path_leaves_tool_choice_open_for_generic_goal(monkeypatch):
    """Öğrenci hiç araç adı vermediyse rota araçları kendisi önerebilir."""
    airflow = {"slug": "airflow", "name": "Apache Airflow"}
    airflow_page = PAGE | {"source_slug": "airflow"}
    monkeypatch.setattr(tools.course_tools, "list_sources", lambda: [SOURCE, airflow])
    monkeypatch.setattr(tools, "get_stream_writer", lambda: lambda event: None)
    path = LearningPath.model_validate(PATH | {
        "stages": [STAGE, STAGE | {"source_slug": "airflow", "focus": [airflow_page]}],
    })
    runtime = SimpleNamespace(state={
        "learner_goal": "Uçtan uca bir veri hattı kurmayı öğrenmek istiyorum.",
        "toc_entries": [PAGE, airflow_page],
        "grilling_answers": [{"question": "Seviyen?", "answer": "Başlangıç"}],
    }, tool_call_id="path")
    assert isinstance(tools.submit_path.func(path, runtime), Command)

def assessment_history(conn, owner, dbt_id):
    """Aynı terimin iki dbt kursunda ve bir Airflow kursunda ölçüldüğü olayları ekler."""
    ids = []
    for course_id, source in ((dbt_id, "dbt"), (None, "airflow"), (None, "dbt")):
        if course_id is None:
            course_id = repo.create_course(
                conn, owner, title="DAG", goal="DAG öğren", source_slug=source,
                thread_id=f"dag-{source}", embedding_model="test",
            )
        ids.append(repo.log_event(conn, owner, "quiz_attempt", {
            "is_correct": source == "dbt", "attempt_no": 1, "concepts": ["DAG", "dag"],
        }, course_id=course_id))
    return ids


def test_mastery_combines_courses_only_within_a_source(committed_learner_events):
    """Aynı terim iki kaynağa ayrılır, iki dbt kursunun kanıtı birleşir."""
    conn, owner, dbt_id, store = committed_learner_events
    first, second, third = assessment_history(conn, owner, dbt_id)
    conn.execute("DELETE FROM courses WHERE id = %s", (dbt_id,))
    model = memory.refresh_learner_model(conn, store, owner)
    assert set(model.concepts) == {"dbt:dag", "airflow:dag"}
    dbt, airflow = model.concepts["dbt:dag"], model.concepts["airflow:dag"]
    assert (dbt.source, dbt.attempts, dbt.evidence) == ("dbt", 2, [first, third])
    assert (airflow.source, airflow.attempts, airflow.evidence) == ("airflow", 1, [second])


def test_profile_shows_quiz_attempt_before_lesson_completion(committed_learner_events, monkeypatch):
    """Son yenilemeden sonra kaydedilen quiz denemesi ders bitmeden profil hakimiyetinde görünür."""
    from contextlib import nullcontext

    from dokuders.api import profile

    conn, owner, course_id, store = committed_learner_events
    memory.refresh_learner_model(conn, store, owner)
    event = repo.log_event(conn, owner, "quiz_attempt", {
        "is_correct": True, "attempt_no": 1, "concepts": ["Snapshot"],
    }, course_id=course_id)
    monkeypatch.setattr(profile, "learner_connection", lambda ctx: nullcontext(conn))
    monkeypatch.setattr(profile.memory, "get_store", lambda: store)
    result = profile.get_profile(learner.LearnerContext(owner, "owner", "test", ""))
    assert [(item["term"], item["source"], item["attempts"]) for item in result["concepts"]] == [("Snapshot", "dbt", 1)]
    assert memory.get_learner_model(conn, store, owner).last_event_id == event
    # Profil, kısaltmanın yanında kaynağın görünen adını da verir.
    conn.execute("UPDATE sources SET name = 'dbt Docs' WHERE slug = 'dbt'")
    assert profile.get_profile(learner.LearnerContext(owner, "owner", "test", ""))["concepts"][0]["source_name"] == "dbt Docs"


def test_apply_mastery_keeps_source_with_each_concept():
    """Küçük harf farkını yalnız aynı doküman kaynağı içinde birleştirir."""
    events = [
        {"id": number, "kind": "exercise_feedback", "source_slug": source,
         "payload": {"concepts": [term], "verdict": "correct"}}
        for number, (source, term) in enumerate([("dbt", "DAG"), ("airflow", "DAG"), ("dbt", "dag")], 1)
    ]
    model = memory.apply_mastery(memory.LearnerModel(), events)
    assert {key: (item.term, item.source, item.evidence) for key, item in model.concepts.items()} == {
        "dbt:dag": ("DAG", "dbt", [1, 3]), "airflow:dag": ("DAG", "airflow", [2]),
    }


def test_legacy_mastery_rebuild_keeps_learner_corrections(committed_learner_events, test_schema):
    """Model ilk okunuşta yalnız hakimiyeti yeniden kurar ve sonucu saklar."""
    conn, owner, course_id, store = committed_learner_events
    first, second, third = assessment_history(conn, owner, course_id)
    conn.execute("ALTER TABLE learning_events DROP COLUMN source_slug")
    db.apply_schema(test_schema)
    observation = {
        "id": "note-1", "kind": "note", "text": "Düzeltilmiş gözlem", "evidence": [first],
        "confidence": 1, "status": "active", "first_seen": first, "last_seen": first, "locked_by_learner": True,
    }
    namespace = ("learner", str(owner))
    store.put(namespace, "model", {
        "concepts": {"dag": {
            "term": "DAG", "attempts": 3, "credit": 2, "score": 0.6,
            "evidence": [first, second, third], "last_event_id": third,
        }},
        "observations": [observation], "last_event_id": third, "last_reflected_event_id": second,
    })
    migrated = memory.get_learner_model(conn, store, owner)
    assert set(migrated.concepts) == {"dbt:dag", "airflow:dag"}
    assert migrated.observations[0].model_dump() == observation
    assert (migrated.last_event_id, migrated.last_reflected_event_id) == (third, second)
    assert store.get(namespace, "model").value == migrated.model_dump(mode="json")
    assert memory.refresh_learner_model(conn, store, owner) == migrated


def test_submit_path_accepts_aliases_and_suffixes(monkeypatch):
    """"Spark" pyspark kaynağını, ekli "dbtyi" dbt'yi karşılar."""
    pyspark = {"slug": "pyspark", "name": "PySpark"}
    pyspark_page = PAGE | {"source_slug": "pyspark"}
    monkeypatch.setattr(tools.course_tools, "list_sources", lambda: [SOURCE, pyspark])
    monkeypatch.setattr(tools, "get_stream_writer", lambda: lambda event: None)
    path = LearningPath.model_validate(PATH | {
        "stages": [STAGE, STAGE | {"source_slug": "pyspark", "focus": [pyspark_page]}],
    })
    runtime = SimpleNamespace(state={
        "learner_goal": "Spark ve dbtyi birlikte öğrenmek istiyorum.",
        "toc_entries": [PAGE, pyspark_page], "grilling_answers": [],
    }, tool_call_id="path")
    assert isinstance(tools.submit_path.func(path, runtime), Command)
