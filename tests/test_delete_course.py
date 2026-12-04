"""Kurs silme işleminin sahiplik, iş kilidi ve kalıcı veri sınırlarını sınar."""

from collections import deque
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres import PostgresSaver
from test_f16 import PATH
from test_repo import committed_learner_events as committed_learner_events
from test_repo import curriculum as curriculum
from test_repo import make_course, make_lesson
from test_repo import test_schema as test_schema

from dokuders import memory, teaching_notes
from dokuders.api import courses, lessons
from dokuders.api.main import create_api
from dokuders.db import repo
from dokuders.lessons.schemas import DeferredTopic, LearningPath


@pytest.fixture
def client(owner_key):
    """Gerçek sahip doğrulamasıyla çalışan bir HTTP istemcisi verir."""
    return TestClient(create_api(), headers={"X-Owner-Key": owner_key})


@pytest.fixture
def saver(committed_learner_events, monkeypatch):
    """Checkpoint tablolarını geçici test şemasında açar."""
    conn, _, _, _ = committed_learner_events
    checkpointer = PostgresSaver(conn)
    checkpointer.setup()

    def get_checkpointer():
        """Bu testin şemasına bağlı checkpoint deposunu döndürür."""
        return checkpointer

    monkeypatch.setattr(memory, "_get_owner_checkpointer", get_checkpointer)
    return checkpointer


def checkpoint_config(thread_id):
    """Bir test checkpoint'inin çalışma kimliğini hazırlar."""
    return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}


def test_delete_requires_login():
    """Girişsiz silme isteği veritabanına bağlanmadan reddedilir."""
    assert TestClient(create_api()).delete("/courses/1").status_code == 401


def test_delete_missing_course(client, committed_learner_events):
    """Bulunmayan kurs, en büyük geçerli yol kimliğinde de 404 döndürür."""
    assert client.delete(f"/courses/{2**63 - 1}").status_code == 404


def test_delete_showcase_course_after_unpublishing(client, committed_learner_events, saver):
    """Vitrindeki kursu korur ve vitrin kapatılınca silmeye izin verir."""
    conn, owner, course_id, _ = committed_learner_events
    repo.set_showcase(conn, owner, course_id, True)
    url = f"/courses/{course_id}"
    response = client.delete(url)
    assert response.status_code == 409
    assert "vitrin" in response.json()["detail"].lower()
    assert repo.get_course_tree(conn, owner, course_id)["is_showcase"]
    assert client.post(f"{url}/showcase", json={"flag": False}).status_code == 200
    response = client.delete(url)
    assert response.status_code == 204
    assert response.content == b""


def test_delete_course_removes_only_owned_course_data(client, committed_learner_events, curriculum, saver):
    """Kurs satırları ve checkpoint'leri silinir, ortak kaynaklar ve öğrenme verisi kalır."""
    conn, owner, other_id, store = committed_learner_events
    repo.save_curriculum(conn, owner, other_id, curriculum)
    other_lesson = make_lesson(conn, owner, other_id)
    course_id = make_course(conn, owner, curriculum)
    lesson_id = make_lesson(conn, owner, course_id)
    repo.record_quiz_attempt(conn, owner, lesson_id, 1, 0)
    repo.add_exercise_submission(conn, owner, lesson_id, 2, "Girdiyi dene.")
    repo.record_quiz_attempt(conn, owner, other_lesson, 1, 0)
    repo.add_exercise_submission(conn, owner, other_lesson, 2, "Çıktıyı dene.")
    for _ in range(2):
        repo.restart_course_design(conn, owner, course_id)
    tree = repo.get_course_tree(conn, owner, course_id)
    other = repo.get_course_tree(conn, owner, other_id)
    lesson_ids = [lesson["id"] for module in tree["modules"] for lesson in module["lessons"]]
    thread = tree["thread_id"]
    deleted_threads = [thread, f"{thread}:design", f"{thread}:design:1", f"{thread}:design:2"]
    deleted_threads.extend(f"{thread}:chat:{identifier}" for identifier in lesson_ids)
    other_thread = other["thread_id"]
    kept_threads = [other_thread, f"{other_thread}:design", f"{other_thread}:chat:{other_lesson}"]
    for identifier in deleted_threads + kept_threads:
        checkpoint = empty_checkpoint()
        checkpoint["channel_values"] = {"durum": ["kaydedildi"]}
        checkpoint["channel_versions"] = {"durum": 1}
        config = saver.put(checkpoint_config(identifier), checkpoint, {}, {"durum": 1})
        saver.put_writes(config, [("durum", "yazıldı")], "test-görevi")
    assert all(saver.get(checkpoint_config(identifier)) for identifier in deleted_threads + kept_threads)

    collection = uuid4()
    conn.execute("INSERT INTO langchain_pg_collection (uuid, name) VALUES (%s, 'ortak')", (collection,))
    conn.execute(
        "INSERT INTO langchain_pg_embedding (id, collection_id, embedding, document, cmetadata) "
        "VALUES ('ortak-parça', %s, '[1,2]', 'Ortak belge', '{\"url\":\"https://docs.example.org/z\"}')",
        (collection,),
    )
    profile = memory.LearnerModel(last_event_id=1)
    memory.put_learner_model(conn, store, owner, profile)
    namespace = teaching_notes.notes_namespace(owner)
    note = {"content": ["Örnekle anlat."]}
    store.put(namespace, teaching_notes.NOTE_KEY, note)
    before_events = repo.events_since(conn, owner, 0)
    assert any(event["course_id"] == course_id and event["lesson_id"] == lesson_id for event in before_events)
    assert {entry["title"] for entry in repo.learner_course_history(conn, owner)} == {tree["title"], other["title"]}
    courses.design_progress.set_status(course_id, "done")
    for identifier in lesson_ids:
        lessons.lesson_progress.set_status(identifier, "ready")

    assert client.delete(f"/courses/{course_id}").status_code == 204

    assert conn.execute("SELECT id FROM courses").fetchall() == [{"id": other_id}]
    assert conn.execute("SELECT DISTINCT course_id FROM modules").fetchall() == [{"course_id": other_id}]
    assert conn.execute("SELECT DISTINCT course_id FROM glossary").fetchall() == [{"course_id": other_id}]
    for table in ("progress", "quiz_attempts", "exercise_submissions"):
        assert conn.execute(f"SELECT lesson_id FROM {table} WHERE lesson_id = ANY(%s)", (lesson_ids,)).fetchall() == []
        assert conn.execute(f"SELECT 1 FROM {table} WHERE lesson_id = %s", (other_lesson,)).fetchone()
    assert conn.execute("SELECT id FROM lessons WHERE id = ANY(%s)", (lesson_ids,)).fetchall() == []
    assert repo.get_course_tree(conn, owner, other_id) == other
    assert [entry["title"] for entry in repo.learner_course_history(conn, owner)] == [other["title"]]
    assert all(saver.get(checkpoint_config(identifier)) is None for identifier in deleted_threads)
    assert all(saver.get(checkpoint_config(identifier)) for identifier in kept_threads)
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        assert {row["thread_id"] for row in conn.execute(f"SELECT thread_id FROM {table}")} == set(kept_threads)
    assert conn.execute("SELECT name FROM langchain_pg_collection").fetchall() == [{"name": "ortak"}]
    assert conn.execute("SELECT document FROM langchain_pg_embedding").fetchall() == [{"document": "Ortak belge"}]
    assert repo.events_since(conn, owner, 0) == [
        event | {"course_id": None, "lesson_id": None} if event["course_id"] == course_id else event
        for event in before_events
    ]
    assert memory.get_learner_model(conn, store, owner) == profile
    assert store.get(namespace, teaching_notes.NOTE_KEY).value == note
    assert courses.design_progress.snapshot(course_id) == (None, [])
    assert all(lessons.lesson_progress.snapshot(identifier) == (None, []) for identifier in lesson_ids)


@pytest.mark.parametrize("job", ["grilling", "design", "lesson", "evaluation", "reflection", "chat"])
def test_delete_refuses_live_jobs(job, client, committed_learner_events, curriculum, monkeypatch):
    """Her canlı iş türü, kurs silinmeden 409 döndürür."""
    conn, owner, course_id, _ = committed_learner_events
    thread = repo.get_course_tree(conn, owner, course_id)["thread_id"]
    if job not in {"grilling", "design"}:
        repo.save_curriculum(conn, owner, course_id, curriculum)
        lesson_id = make_lesson(conn, owner, course_id)
    else:
        lesson_id = None
    if job == "grilling":
        repo.set_grilling_runner(conn, owner, course_id, thread, running=True)
    elif job == "reflection":
        monkeypatch.setitem(lessons._reflection_queue, ("reflect", owner), deque([(None, course_id, lesson_id)]))
    elif job == "chat":
        conn.execute("SELECT pg_advisory_lock(%s, %s)", (lessons._CHAT_TURN_LOCK, lesson_id))
    else:
        worker = {"design": course_id, "lesson": ("lesson", lesson_id), "evaluation": ("evaluation", lesson_id, 2)}[job]
        monkeypatch.setattr(lessons, "_design_workers", {worker})
    try:
        response = client.delete(f"/courses/{course_id}")
        assert response.status_code == 409
        assert repo.get_course_tree(conn, owner, course_id)["thread_id"] == thread
    finally:
        if job == "chat":
            conn.execute("SELECT pg_advisory_unlock(%s, %s)", (lessons._CHAT_TURN_LOCK, lesson_id))


def test_delete_ignores_interrupted_generation(client, committed_learner_events, curriculum, saver, test_schema):
    """Sahipsiz üretim ve değerlendirme durumları kursu kalıcı olarak kilitlemez."""
    conn, owner, course_id, _ = committed_learner_events
    repo.save_curriculum(conn, owner, course_id, curriculum)
    lesson_id = make_lesson(conn, owner, course_id)
    repo.add_exercise_submission(conn, owner, lesson_id, 2, "Bekleyen cevap.")
    next_lesson = repo.get_course_tree(conn, owner, course_id)["modules"][0]["lessons"][1]["id"]
    with psycopg.connect(test_schema, autocommit=True) as worker:
        assert repo.claim_lesson_generation(worker, owner, next_lesson)
    assert conn.execute("SELECT status FROM lessons WHERE id = %s", (next_lesson,)).fetchone()["status"] == "generating"
    assert client.delete(f"/courses/{course_id}").status_code == 204


@pytest.mark.parametrize("legacy_delete", [False, True])
def test_delete_unfinished_path_course_can_restart_stage(
    client, committed_learner_events, curriculum, saver, monkeypatch, legacy_delete,
):
    """Silinen aşamayı gösterir ve aynı aşamayı yalnız açık onayla yeniden açar."""
    conn, owner, unrelated_course, store = committed_learner_events
    path_thread = "rota-checkpoint"
    saver.put(checkpoint_config(path_thread), empty_checkpoint(), {}, {})
    path_id = repo.create_learning_path(conn, owner, PATH["goal"], path_thread)
    first_stage, next_stage = PATH["stages"]
    path = LearningPath.model_validate(PATH | {"stages": [first_stage, next_stage | {"goal": "Modelleri sına"}]})
    repo.save_path_state(conn, owner, path_id, "active", path=path)
    messages, budgets = [], []

    def get_store():
        """Rota görüşmesine test öğrencisinin profil deposunu verir."""
        return store

    def graph_for(*args):
        """Model grafiği yerine bekleyen bir soru verir."""
        def get_state(config):
            """Mevcut kurs tekrar açıldığında okunacak soruyu döndürür."""
            return SimpleNamespace(values={}, interrupts=[SimpleNamespace(value={"number": 1})])

        return SimpleNamespace(get_state=get_state), {}

    def use_budget(ctx):
        """Başlangıçların ayırdığı model bütçesini sayar."""
        budgets.append(ctx.learner_id)

    def complete_lessons(course_id, draft):
        """Müfredatı kaydeder ve aşamanın bütün derslerini tamamlar."""
        repo.save_curriculum(conn, owner, course_id, draft)
        for module in repo.get_course_tree(conn, owner, course_id)["modules"]:
            for lesson in module["lessons"]:
                repo.set_progress(conn, owner, lesson["id"], "completed")

    monkeypatch.setattr(memory, "get_store", get_store)
    monkeypatch.setattr(courses, "graph_for", graph_for)
    monkeypatch.setattr(courses, "limit_model_operation", use_budget)

    def finish_grilling(connection, ctx, course_id, course, graph, run, payload):
        """Model çağrısı yerine kaldığı yerden sürdürülebilen bir görüşme bırakır."""
        messages.append(payload["messages"][0][1])
        saver.put(checkpoint_config(course["thread_id"]), empty_checkpoint(), {}, {})
        repo.set_grilling_runner(connection, ctx.learner_id, course_id, course["thread_id"], running=False)
        return {"status": "question"}

    monkeypatch.setattr(courses, "run_course", finish_grilling)
    url = f"/paths/{path_id}"
    start = f"{url}/stages/0/start"
    first = client.post(start).json()["course_id"]
    course = repo.get_course_grilling(conn, owner, first)
    assert course["status"] == "grilling" and not course["running"]
    first_thread = course["thread_id"]
    assert client.get(url).json()["stages"][0]["course_id"] == first
    if legacy_delete:
        conn.execute("DELETE FROM courses WHERE id = %s", (first,))
    else:
        assert client.delete(f"/courses/{first}").status_code == 204
        assert saver.get(checkpoint_config(first_thread)) is None
    assert saver.get(checkpoint_config(path_thread))
    assert [stage["state"] for stage in client.get(url).json()["stages"]] == ["deleted", "not_started"]
    denied = client.post(start)
    assert denied.status_code == 409
    assert denied.json()["detail"] == "Bu aşamanın kursu silinmiş. Rota sayfasını yenileyip Yeniden oluştur'u seç."
    assert conn.execute("SELECT id FROM courses").fetchall() == [{"id": unrelated_course}]
    assert budgets == [owner]

    newer = repo.create_learning_path(conn, owner, PATH["goal"], "yeni-rota")
    repo.save_path_state(conn, owner, newer, "active", path=path)
    assert [stage["state"] for stage in client.get(f"/paths/{newer}").json()["stages"]] == [
        "not_started", "not_started",
    ]
    assert repo.deleted_path_stages(conn, owner) == {path_id: {0}}

    second = client.post(start, params={"recreate": True}).json()["course_id"]
    assert second != first
    view = client.get(url).json()["stages"][0]
    assert (view["course_id"], view["state"]) == (second, "in_progress")
    assert client.post(start).json()["course_id"] == second
    assert client.post(start, params={"recreate": True}).json()["course_id"] == second
    assert budgets == [owner, owner]

    marker = "Silinen kurs başlığı"
    conn.execute("UPDATE courses SET title = %s WHERE id = %s", (marker, second))
    complete_lessons(second, curriculum.model_copy(update={
        "deferred": [DeferredTopic(topic="Silinen erteleme", reason="Sonraki aşamada ele alınacak.")],
    }))
    assert client.get(url).json()["stages"][0]["state"] == "done"
    assert marker in [course["title"] for course in repo.learner_course_history(conn, owner)]
    assert client.delete(f"/courses/{second}").status_code == 204
    assert client.get(url).json()["stages"][0]["state"] == "deleted"
    assert marker not in [course["title"] for course in repo.learner_course_history(conn, owner)]

    following = client.post(f"{url}/stages/1/start").json()
    assert following["out_of_order"] is False
    assert marker not in messages[-1]
    assert '"onceki_kursta_ertelenenler": []' in messages[-1]
    assert "Silinen erteleme" not in messages[-1]
    complete_lessons(following["course_id"], curriculum)
    detail = client.get(url).json()
    assert [stage["state"] for stage in detail["stages"]] == ["deleted", "done"]
    assert detail["status"] == "active"
    summary = next(item for item in client.get("/paths").json() if item["id"] == path_id)
    assert (summary["status"], summary["completed_stage_count"]) == ("active", 1)


def test_checkpoint_failure_rolls_back_course(client, committed_learner_events, saver, monkeypatch):
    """Checkpoint temizliği hata verince kurs kaydı korunur ve silme yeniden denenebilir."""
    conn, owner, course_id, _ = committed_learner_events
    url = f"/courses/{course_id}"

    def fail_checkpointer(connection, learner_id):
        """SQL silmesini aynı transaction içinde görür ve checkpoint hatası üretir."""
        with pytest.raises(LookupError):
            repo.get_course_tree(connection, learner_id, course_id)
        raise RuntimeError("Checkpoint deposuna ulaşılamadı.")

    with monkeypatch.context() as patch:
        patch.setattr(memory, "checkpointer_for", fail_checkpointer)
        with pytest.raises(RuntimeError, match="Checkpoint"):
            client.delete(url)
    assert repo.get_course_tree(conn, owner, course_id)
    assert client.delete(url).status_code == 204
