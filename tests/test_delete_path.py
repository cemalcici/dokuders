"""Rota silmenin kurs, checkpoint ve öğrenci verisi sınırlarını sınar."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.base import empty_checkpoint
from test_delete_course import checkpoint_config, make_lesson
from test_delete_course import client as client
from test_delete_course import committed_learner_events as committed_learner_events
from test_delete_course import curriculum as curriculum
from test_delete_course import saver as saver
from test_delete_course import test_schema as test_schema
from test_f16 import PATH

from dokuders import memory
from dokuders.api import courses, lessons, paths
from dokuders.api.main import create_api
from dokuders.db import repo
from dokuders.lessons.schemas import LearningPath


@pytest.fixture
def active_path(committed_learner_events):
    """İki aşamalı onaylı bir rota açar."""
    conn, owner, _, _ = committed_learner_events
    path_id = repo.create_learning_path(conn, owner, PATH["goal"], "onayli-rota")
    repo.save_path_state(conn, owner, path_id, "active", path=LearningPath.model_validate(PATH))
    return path_id


def make_stage_course(conn, owner, path_id, stage):
    """Aşama için görüşmesi tamamlanmamış bir kurs açar."""
    return repo.create_course(
        conn, owner, title="Aşama kursu", goal=PATH["stages"][stage]["goal"], source_slug="dbt",
        thread_id=f"asama-{stage}", embedding_model="test-model", path_id=path_id, path_stage=stage,
    )


def test_delete_path_requires_login():
    """Girişsiz silme isteğini veritabanına bağlanmadan reddeder."""
    assert TestClient(create_api()).delete("/paths/1").status_code == 401


def test_course_detail_survives_concurrent_path_delete(monkeypatch):
    """Kurs satırından sonra silinen rota, kurs detayını erişilemez yapmaz."""
    tree = {
        "path_id": 1, "path_stage": 0, "is_showcase": False, "title": "Aşama kursu", "goal": "Modeller",
        "scope_report": None, "deferred": [], "modules": [], "glossary": [],
    }
    monkeypatch.setattr(lessons, "learner_connection", Mock(return_value=nullcontext(object())))
    monkeypatch.setattr(repo, "get_course_tree", Mock(return_value=tree))
    monkeypatch.setattr(repo, "get_learning_paths", Mock(side_effect=LookupError("Öğrenme rotası bulunamadı.")))
    assert lessons.get_course(1, SimpleNamespace(learner_id=1)).get("path") is None


def test_delete_missing_path(client, committed_learner_events):
    """Bulunmayan rota için 404 döndürür."""
    assert client.delete(f"/paths/{2**31 - 1}").status_code == 404


def test_delete_path_only_blocks_live_worker(client, committed_learner_events, saver, monkeypatch):
    """Canlı işi korur, yarım kalan görüşmeyi ve ilerleme panosunu siler."""
    conn, owner, _, _ = committed_learner_events
    thread_id = "yarim-rota"
    path_id = repo.create_learning_path(conn, owner, PATH["goal"], thread_id)
    run = checkpoint_config(thread_id)
    saver.put(run, empty_checkpoint(), {}, {})
    monkeypatch.setattr(paths, "path_progress", paths.ProgressBoard())
    paths.path_progress.set_status(path_id, "designing")
    url = f"/paths/{path_id}"

    assert client.get("/paths").json()[0]["title"] == PATH["goal"]
    with monkeypatch.context() as patch:
        patch.setattr(paths, "_workers", {path_id})
        response = client.delete(url)
    assert response.status_code == 409
    assert response.json()["detail"] == "Rota üzerinde bir iş sürüyor. Bitince tekrar dene."
    assert repo.get_learning_paths(conn, owner, path_id)[0]["status"] == "grilling"
    assert saver.get(run)
    assert paths.path_progress.snapshot(path_id)[0] == "designing"

    response = client.delete(url)
    assert response.status_code == 204
    assert response.content == b""
    assert client.get(url).status_code == 404
    assert saver.get(run) is None
    assert paths.path_progress.snapshot(path_id) == (None, [])


def test_delete_path_keeps_courses_and_learning_data(
    client, committed_learner_events, active_path, curriculum, saver, monkeypatch,
):
    """Bağımsız kalan kurslar ders ve görüşme akışlarını sürdürebilir."""
    conn, owner, _, store = committed_learner_events
    other = repo.create_learning_path(conn, owner, "Başka hedef", "baska-rota")
    course_id = make_stage_course(conn, owner, active_path, 0)
    grilling_id = make_stage_course(conn, owner, active_path, 1)
    repo.save_curriculum(conn, owner, course_id, curriculum)
    lesson_id = make_lesson(conn, owner, course_id)
    repo.set_progress(conn, owner, lesson_id, "in_progress")
    lesson = repo.get_lesson_content(conn, owner, lesson_id)
    course_url = f"/courses/{course_id}"
    before = client.get(course_url).json()
    assert before.pop("path")["path_id"] == active_path
    kept_threads = ["baska-rota", "asama-0", "asama-1", "asama-0:design", f"asama-0:chat:{lesson_id}"]
    for thread_id in ["onayli-rota", *kept_threads]:
        saver.put(checkpoint_config(thread_id), empty_checkpoint(), {}, {})
    profile = memory.LearnerModel(last_event_id=1)
    memory.put_learner_model(conn, store, owner, profile)
    events = repo.events_since(conn, owner, 0)
    assert events

    assert client.delete(f"/paths/{active_path}").status_code == 204

    assert saver.get(checkpoint_config("onayli-rota")) is None
    assert all(saver.get(checkpoint_config(thread_id)) for thread_id in kept_threads)
    assert [row["id"] for row in repo.get_learning_paths(conn, owner)] == [other]
    assert repo.path_course_states(conn, owner) == {}
    for stage, identifier in enumerate((course_id, grilling_id)):
        course = repo.get_course_grilling(conn, owner, identifier)
        assert (course["path_id"], course["path_stage"]) == (None, stage)
    response = client.get(course_url)
    assert response.status_code == 200
    after = response.json()
    assert after.pop("path", None) is None
    assert after == before
    assert repo.get_lesson_content(conn, owner, lesson_id) == lesson
    listed = {row["id"]: row for row in client.get("/courses").json()}
    assert listed[course_id]["path_id"] is None
    assert listed[grilling_id]["path_id"] is None
    assert repo.events_since(conn, owner, 0) == events
    assert memory.get_learner_model(conn, store, owner) == profile

    repo.set_progress(conn, owner, lesson_id, "completed")
    assert client.get(course_url).json()["modules"][0]["lessons"][0]["progress_status"] == "completed"

    state = SimpleNamespace(values={}, interrupts=[SimpleNamespace(value={"number": 1})])
    graph = Mock(checkpointer=saver)
    graph.get_state.return_value = state
    invoke = Mock(return_value=state)
    monkeypatch.setattr(memory, "get_store", Mock(return_value=store))
    monkeypatch.setattr(courses, "build_course_agent", Mock(return_value=graph))
    monkeypatch.setattr(courses, "make_llm", Mock())
    monkeypatch.setattr(courses, "invoke_grilling", invoke)
    grilling_url = f"/courses/{grilling_id}"
    assert client.get(f"{grilling_url}/grilling").json()["status"] == "question"
    response = client.post(f"{grilling_url}/restart")
    assert response.status_code == 200
    assert response.json()["status"] == "question"
    _, run, _, payload = invoke.call_args.args
    assert run["configurable"]["source_slug"] == "dbt"
    assert "path_id" not in run["configurable"]
    assert "<rota_baglami>" not in payload["messages"][0][1]
    assert run["configurable"]["thread_id"] != "asama-1"


def test_checkpoint_failure_rolls_back_path(client, committed_learner_events, active_path, saver, monkeypatch):
    """Checkpoint hatası rota silmesini ve kurs bağının kaldırılmasını geri alır."""
    conn, owner, _, _ = committed_learner_events
    course_id = make_stage_course(conn, owner, active_path, 0)
    run = checkpoint_config("onayli-rota")
    saver.put(run, empty_checkpoint(), {}, {})
    url = f"/paths/{active_path}"
    delete_thread = Mock(side_effect=RuntimeError("Checkpoint deposuna ulaşılamadı."))

    def fail_checkpointer(connection, learner_id):
        """Commit öncesi silmeyi doğrular ve silme hatası verecek depoyu döndürür."""
        with pytest.raises(LookupError):
            repo.get_learning_paths(connection, learner_id, active_path)
        assert repo.get_course_grilling(connection, learner_id, course_id)["path_id"] is None
        return SimpleNamespace(delete_thread=delete_thread)

    with monkeypatch.context() as patch:
        patch.setattr(memory, "checkpointer_for", fail_checkpointer)
        with pytest.raises(RuntimeError, match="Checkpoint"):
            client.delete(url)
    delete_thread.assert_called_once_with("onayli-rota")
    assert repo.get_learning_paths(conn, owner, active_path)
    assert repo.get_course_grilling(conn, owner, course_id)["path_id"] == active_path
    assert saver.get(run)
    assert client.delete(url).status_code == 204
