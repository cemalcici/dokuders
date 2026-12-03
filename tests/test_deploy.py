"""Canlıya açık oturum, hız sınırı ve HTTP gövde sınırını sınar."""

import logging
from contextlib import contextmanager, nullcontext

import pytest
from fastapi import HTTPException, Request, WebSocket
from fastapi.testclient import TestClient

from test_f09 import runtime_db
from test_f10 import lesson_service

from dokuders.api import learner, lessons, main, showcase
from dokuders.api.courses import CourseRequest, start_course
from dokuders.api.main import create_api
from dokuders.crypto import derive_keys


@pytest.fixture
def limiter(monkeypatch):
    """Hız sınırını gerçek saatin dakika sınırından ve diğer testlerden yalıtır."""
    clock = [0]
    monkeypatch.setattr(learner, "_limits", {})
    monkeypatch.setattr(learner, "monotonic", lambda: clock[0])
    monkeypatch.setattr(learner, "_limit_minute", -1)
    return clock


def test_visitor_session_uses_crypto_token():
    """Üretilen oturumları şifreleme katmanı kabul eder ve tekrar kullanılmazlar."""
    first = learner.start_visitor_session()
    second = learner.start_visitor_session()
    assert first != second
    assert len(derive_keys(first)[1]) == 32


def test_owner_key_failures_are_limited(monkeypatch, limiter):
    """Yanlış anahtarlar bütçeyi doldurur, gerçek sahip yine doğrulanabilir."""
    monkeypatch.setenv("OWNER_KEY", "sahip-anahtarı")
    monkeypatch.delenv("DOKUDERS_LOCAL_OWNER", raising=False)
    app = create_api()
    client = TestClient(app)
    for _ in range(20):
        assert client.get("/courses/1", headers={"X-Owner-Key": "yanlis"}).status_code == 401
    response = client.get("/courses/1", headers={"X-Owner-Key": "yanlis"})
    assert response.status_code == 429 and "tekrar dene" in response.json()["detail"]
    assert learner.verify_owner_key("sahip-anahtarı")
    limiter[0] = 60
    assert not learner.verify_owner_key("yanlis")


def test_llm_budget_is_per_visitor_and_global(limiter):
    """Bir ziyaretçi diğerinin payını tüketemez, toplam bütçe de uygulanır."""
    for learner_id in range(1, 7):
        ctx = learner.LearnerContext(learner_id, "visitor", None, "", "")
        for _ in range(20):
            learner.limit_model_operation(ctx)
        with pytest.raises(HTTPException, match="429"):
            start_course(CourseRequest(goal="Kurs aç"), ctx)
    with pytest.raises(HTTPException, match="429"):
        learner.limit_model_operation(learner.LearnerContext(7, "visitor", None, "", ""))


def test_ask_uses_one_model_budget_slot(monkeypatch, limiter):
    """Sahip bütçesinde tek hak kala /ask isteğini kabul eder ve o hakkı tüketir."""
    ctx = learner.LearnerContext(1, "owner", None, "model", "test-key")
    app = create_api()
    app.dependency_overrides[learner.owner_only] = lambda: ctx
    monkeypatch.setattr(main, "answer", lambda question, k: {"answer": question})
    client = TestClient(app)
    for _ in range(119):
        learner.limit_model_operation(ctx)
    assert client.post("/ask", json={"question": "Fixture nedir?"}).json() == {"answer": "Fixture nedir?"}
    assert client.post("/ask", json={"question": "Bir örnek?"}).status_code == 429


@pytest.mark.parametrize("prefix", ["", "/dokuders/_api"])
@pytest.mark.parametrize(("secure", "status"), [("0", 200), ("1", 404)])
def test_api_documentation_follows_secure_cookie(monkeypatch, prefix, secure, status):
    """Üretimde şema, dokümantasyon ve Swagger dönüş yolunu HTTP üzerinden kapatır."""
    monkeypatch.setenv("DOKUDERS_SECURE_COOKIE", secure)
    client = TestClient(create_api(prefix))
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        assert client.get(prefix + path).status_code == status


@pytest.mark.parametrize("finish_with_quiz", [True, False], ids=["son-quiz", "kesilen-yansitma"])
def test_exhausted_reflection_budget_preserves_quiz_and_allows_recovery(
    lesson_service, runtime_db, limiter, monkeypatch, finish_with_quiz,
):
    """Son quiz kaydını korur ve bütçe yenilenince bekleyen işi bir kez başlatır.

    Ayrı bir senaryoda ders önceden bitmiştir. Bütçe doluyken ders okuması
    başarıyla döner, bütçe açıldığında kesilmiş yansıtmayı yeniden başlatır.
    """
    lesson, _, _ = runtime_db
    lesson["progress_status"] = "in_progress"
    lesson_service.state.update(submitted=True, evaluation="done")
    attempts = {}
    ctx = learner.LearnerContext(1, "owner", None, "model", "test-key")

    @contextmanager
    def transaction(*args, **kwargs):
        """İşlemden hata kaçarsa son quiz denemesini ve ders yazılarını geri alır."""
        previous = lesson.copy()
        try:
            yield
        except Exception:
            lesson.clear()
            lesson.update(previous)
            attempts.clear()
            raise

    def record(conn, learner_id, lesson_id, index, option, **kwargs):
        """Bitirme koşulunu sağlayan son doğru cevabı kaydeder."""
        result = {"is_correct": True}
        attempts[index] = [result]
        return result

    def claim(*args):
        """Dersin kalıcı yansıtma işaretini bir kez alır."""
        assert not lesson.get("reflection_claimed")
        lesson["reflection_claimed"] = True
        return True

    monkeypatch.setattr(lessons, "_reflection_queue", {})
    monkeypatch.setattr(lessons.repo, "lesson_transaction", transaction)
    monkeypatch.setattr(lessons.repo, "record_quiz_attempt", record)
    monkeypatch.setattr(lessons.repo, "get_lesson_activity", lambda *a, **kw: (
        attempts, {3}, lesson["progress_status"],
    ))
    monkeypatch.setattr(lessons.repo, "set_progress", lambda *a, **kw: lesson.update(progress_status=a[-1]))
    monkeypatch.setattr(lessons.repo, "claim_lesson_reflection", claim)
    monkeypatch.setattr(lessons.memory, "get_store", lambda: None)
    for _ in range(120):
        learner.limit_model_operation(ctx)

    if finish_with_quiz:
        request = lessons.QuizRequest(block_index=1, chosen_option=0)
        assert lessons.answer_quiz(7, 18, request, ctx) == {"is_correct": True}
    else:
        attempts[1] = [{"is_correct": True}]
        lesson.update(progress_status="completed", reflection_claimed=True)
    assert lesson["reflection_claimed"] and not lesson_service.jobs
    view = lessons.get_lesson(7, 18, ctx)
    assert view["progress"] == "completed" and view["attempts"] == {1: [{"is_correct": True}]}
    assert not lesson_service.jobs

    limiter[0] = 60
    lessons.get_lesson(7, 18, ctx)
    lessons.get_lesson(7, 18, ctx)
    assert len(lesson_service.jobs) == 1


def test_showcase_reuses_only_public_snapshots_until_ttl(monkeypatch):
    """API ve Reflex aynı açık veriyi kullanır, dersin kursu doğrulanır ve süre sonunda yenilenir."""
    from test_f09 import lesson_data
    from dokuders.lessons.schemas import LessonContent, public_view

    now = [0]
    connections = []
    content = public_view(LessonContent.model_validate(lesson_data()))

    def connect(*args, **kwargs):
        """Açık rota veritabanına bağlandığında çağrıyı kaydeder."""
        connections.append(True)
        return nullcontext()

    def get_lesson(conn, lesson_id, *, course_id):
        """Başka kurs altındaki ders isteğini reddeder ve yalnız açık içeriği döndürür."""
        if (course_id, lesson_id) != (7, 18):
            raise LookupError
        return content

    monkeypatch.setattr(showcase, "_public_cache", {})
    monkeypatch.setattr(showcase, "monotonic", lambda: now[0])
    monkeypatch.setattr(showcase, "get_pg_dsn", lambda: "")
    monkeypatch.setattr(showcase.psycopg, "connect", connect)
    monkeypatch.setattr(showcase.repo, "list_showcase_courses", lambda conn, course_id=None: [{"id": 7}])
    monkeypatch.setattr(showcase.repo, "get_showcase_lesson", get_lesson)
    client = TestClient(create_api())
    paths = ("/showcase", "/showcase/7", "/showcase/7/lessons/18")
    for path in paths:
        assert client.get(path).status_code == 200
    assert len(connections) == 3
    now[0] = 59
    showcase.get_showcase_lesson(7, 18)["blocks"].clear()
    for path in paths:
        assert client.get(path).status_code == 200
    assert client.get(paths[-1]).json() == content and content["blocks"]
    assert len(connections) == 3
    assert client.get("/showcase/8/lessons/18").status_code == 404

    now[0] = 60
    for path in paths:
        assert client.get(path).status_code == 200
    assert len(connections) == 7


@pytest.mark.parametrize("prefix", ["", "/dokuders/_api"])
def test_upload_rejects_chunked_body_before_routing(prefix):
    """Content-Length bulunmayan gövdeyi Reflex yükleme rotasına ulaşmadan keser."""
    from dokuders.api.background import MAX_MULTIPART_BYTES

    chunks = iter([b"x" * MAX_MULTIPART_BYTES, b"x"])
    response = TestClient(create_api(prefix)).post(f"{prefix}/_upload", content=chunks)
    assert response.status_code == 413
    assert response.json()["detail"] == "İstek boyutu sınırı aşıldı."


def test_proxy_addresses_removed_before_http_and_websocket():
    """Reflex'e istemci adresi ulaşmaz ve yönlendirmede gereken Host başlığı korunur."""
    app = create_api()
    headers = {"X-Forwarded-For": "198.51.100.10", "X-Real-IP": "198.51.100.10", "Host": "example.org"}

    @app.get("/request-test")
    def inspect_request(request: Request):
        """Uygulamanın aldığı istemci bilgisini gösterir."""
        return [request.client is None, request.headers.get("x-forwarded-for"), request.headers.get("host")]

    @app.websocket("/socket-test")
    async def inspect_socket(websocket: WebSocket):
        """WebSocket'in gördüğü istemci bilgisini gösterir."""
        await websocket.accept()
        await websocket.send_json([
            websocket.client is None, websocket.headers.get("x-real-ip"), websocket.headers.get("host"),
        ])
        await websocket.close()

    client = TestClient(app)
    assert client.get("/request-test", headers=headers).json() == [True, None, "example.org"]
    with client.websocket_connect("/socket-test", headers=headers) as socket:
        assert socket.receive_json() == [True, None, "example.org"]


def test_runtime_logs_hide_exception_data(caplog):
    """Ham Reflex olayı ve ASGI istisna gövdesi yerine sabit kayıt bırakır."""
    from dokuders.observability import setup_private_runtime_logs

    setup_private_runtime_logs()
    logging.getLogger("reflex.app").warning("Event data: sır")
    try:
        raise ValueError("Özgeçmişteki sır")
    except ValueError:
        logging.getLogger("uvicorn.error").exception("İşlem hatası")
    assert "sır" not in caplog.text
    assert "Çalışma zamanı bildirimi (ValueError)." in caplog.text
