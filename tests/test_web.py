"""Reflex kurs akışını ve tarayıcıya gönderilen durumu sınar."""

import asyncio
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def courses():
    """Reflex kurs modülünü ortamdan gelen yayın önekleri olmadan yükler."""
    with pytest.MonkeyPatch.context() as env:
        env.delenv("DOKUDERS_FRONTEND_PATH", raising=False)
        env.delenv("DOKUDERS_BACKEND_PATH", raising=False)
        from dokuders.web import courses

        yield courses


def test_course_events(courses, monkeypatch):
    """Boş girdileri uyarır ve numaralı cevaptan sonra yeni soruyu gösterir."""
    state = courses.CourseState(_reflex_internal_init=True)
    question = {"number": 1, "question": "Seviyen nedir?", "why": "Düzeyi seçmek için.",
                "options": ["Yeni"], "suggested": 0}
    calls = []

    def call(identity, operation, *args, **kwargs):
        """Servis sonucunu üretir ve gönderilen argümanları kaydeder."""
        calls.append((operation, args, kwargs))
        if operation is courses.service.start_course:
            return {"course_id": 5, "status": "question", "question": question}
        return {"status": "question", "question": {**question, "number": 2}}

    monkeypatch.setattr(courses, "call_service", call)
    asyncio.run(courses.CourseState.start.fn(state, {"goal": "  "}))
    assert state.warning and not calls
    asyncio.run(courses.CourseState.start.fn(state, {"goal": "Test öğren", "source": "dbt"}))
    assert state.course_id == 5 and state.question_number == 1
    asyncio.run(courses.CourseState.submit_answer.fn(state, 5, 1, "Yeni"))
    assert state.question_number == 2
    assert calls[-1][2]["answer"].number == 1
    state.status = "proposal"
    state.proposal_number = 1
    asyncio.run(courses.CourseState.decide.fn(state, 5, 1, "reject", "  "))
    assert state.warning and len(calls) == 2


def test_decision_reaches_ready_course(courses, monkeypatch):
    """Numaralı kararı servise iletir ve yüklenen modülün ağacını serileştirir."""
    from reflex.state import StateUpdate
    from reflex_base.utils import format

    state = courses.CourseState(_reflex_internal_init=True)
    state.course_id = 5
    url = "https://docs.example.org/test"
    report = {
        "covered": [{"topic": "Birim testi", "pages": [{"section": "", "title": "Test", "url": url}],
                     "evidence": ["Test yardımcıları"]}],
        "missing": [{"topic": "CI", "checked": ["Test"]}], "notes": "",
    }
    module = {"title": "Testler", "summary": "Birim testini yaz.", "page_urls": [url],
              "lessons": [{"title": "İlk test"}]}
    glossary = [{"term": "Unit test", "explanation": "Birim testi", "source_url": url}]
    state._show_step({
        "status": "proposal", "proposal_number": 2, "scope_report": report,
        "curriculum": {"modules": [module], "glossary": glossary},
    }, design=True)

    def call(identity, operation, course_id, request):
        """Onaydan sonra belge yüklemesi tamamlanmış ağacı döndürür."""
        assert operation is courses.service.decide
        assert course_id == 5 and request.proposal_number == 2 and request.decision == "approve"
        return {
            "status": "ready", "course_tree": {
                "title": "Birim testi", "scope_report": report,
                "modules": [{**module, "ingested_at": "2026-12-01"}], "glossary": glossary,
            },
        }

    assert state.missing[0].checked == ["Test"]
    assert state.covered[0].evidence == ["Test yardımcıları"]
    monkeypatch.setattr(courses, "call_service", call)
    asyncio.run(courses.CourseState.decide.fn(state, 5, 2, "approve"))
    assert state.status == "ready" and state.modules[0].ingested
    assert state.modules[0].pages[0].title == "Test"
    assert "Unit test" in format.json_dumps(StateUpdate(delta=state.get_delta()))


@pytest.mark.parametrize("fails", [False, True])
def test_answer_busy_ignores_second_click(courses, monkeypatch, fails):
    """Servis beklenirken meşgul durumunu gösterir ve ikinci cevabı işlemez."""
    from reflex.event import Event
    from reflex.istate.manager.memory import StateManagerMemory
    from reflex.istate.manager.token import BaseStateToken
    from reflex_base.constants.state import FIELD_MARKER
    from reflex_base.event.processor import BaseStateEventProcessor
    from reflex_base.utils.format import format_event_handler

    async def scenario():
        """İlk cevabı bekletirken Reflex'in gönderdiği durum farklarını toplar."""
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []
        updates = {}

        async def emit_update(update, token):
            """WebSocket'e gönderilecek kurs alanlarını kaydeder."""
            fields = update.delta.get(courses.CourseState.get_full_name(), {})
            updates.update({name.removesuffix(FIELD_MARKER): value for name, value in fields.items()})

        async def call(*args, **kwargs):
            """Servis tamamlanana kadar ilk cevabı bekletir."""
            calls.append((args, kwargs))
            started.set()
            await release.wait()
            if fails:
                raise RuntimeError("Test hatası")
            return {"status": "resuming"}

        monkeypatch.setattr(courses.asyncio, "to_thread", call)
        handler = courses.CourseState.submit_answer
        assert handler.is_background
        name = format_event_handler(handler)
        manager = StateManagerMemory()
        token = BaseStateToken(ident="busy-test", cls=courses.CourseState)
        processor = BaseStateEventProcessor().configure(
            state_manager=manager, event_namespace=SimpleNamespace(emit_update=emit_update),
        )
        async with processor:
            async with manager.modify_state(token) as root:
                state = await root.get_state(courses.CourseState)
                state.course_id = 5
                state.status = "question"
                state.question_number = 1
            first = await processor.enqueue(token.ident, Event(name=name, payload={
                "course_id": 5, "number": 1, "answer": "İlk cevap",
            }))
            try:
                await asyncio.wait_for(started.wait(), timeout=1)
                assert updates["busy"] and updates["busy_text"] == "Cevabın işleniyor…"
                second = await processor.enqueue(token.ident, Event(name=name, payload={
                    "course_id": 5, "number": 1, "answer": "İkinci cevap",
                }))
                await asyncio.wait_for(second, timeout=1)
                assert len(calls) == 1
            finally:
                release.set()
                await asyncio.wait_for(first, timeout=1)
            assert updates["busy"] is False and not updates["busy_text"]
            assert state.can_retry_answer is fails
            assert bool(state.error) is fails
            assert state.status == ("question" if fails else "resuming")

    asyncio.run(scenario())


def test_openrouter_key_is_backend_only(courses):
    """Anahtarın ilk durum, değişiklik ve WebSocket çıktısına girmediğini doğrular."""
    from reflex.state import StateUpdate
    from reflex_base.utils import format

    state = courses.CourseState(_reflex_internal_init=True)
    secret = "sk-or-v1-frontend-test-secret"
    state._openrouter_key = secret
    state.warning = "Bir uyarı"
    assert state._openrouter_key == secret
    assert "_openrouter_key" not in state.base_vars
    delta = state.get_delta()
    for output in (state.dict(), state.dict(initial=True), delta, StateUpdate(delta=delta)):
        serialized = format.json_dumps(output)
        assert secret not in serialized and "_openrouter_key" not in serialized
    assert "Bir uyarı" in format.json_dumps(StateUpdate(delta=delta))


def test_rxconfig_path_env(monkeypatch):
    """Ön ve arka uç öneklerini Reflex yapılandırmasına aktarır."""
    monkeypatch.setenv("DOKUDERS_FRONTEND_PATH", "/dokuders")
    monkeypatch.setenv("DOKUDERS_BACKEND_PATH", "/dokuders/_api")
    monkeypatch.setenv("DOKUDERS_DEPLOY_URL", "https://example.com")
    config = runpy.run_path(str(Path(__file__).resolve().parents[1] / "rxconfig.py"))["config"]
    assert (config.frontend_path, config.backend_path) == ("/dokuders", "/dokuders/_api")
    assert config.deploy_url == "https://example.com"
    assert not config.telemetry_enabled


def test_pages_and_api_share_asgi_app(courses, tmp_path, monkeypatch):
    """Radix sayfalarını derler ve hazır sayfalarla API'nin aynı uygulamada açıldığını doğrular."""
    web = tmp_path / "web"
    monkeypatch.setenv("REFLEX_WEB_WORKDIR", str(web))
    monkeypatch.setenv("REFLEX_UPLOADED_FILES_DIR", str(tmp_path / "uploads"))
    from dokuders.web.app import app

    app._compile(dry_run=True, use_rich=False)
    assert app.router("/yeni-kurs") == "yeni-kurs"

    monkeypatch.setenv("REFLEX_ENV_MODE", "prod")
    monkeypatch.setenv("__REFLEX_SKIP_COMPILE", "true")
    monkeypatch.setenv("__REFLEX_MOUNT_FRONTEND_COMPILED_APP", "true")
    static = web / "build/client/yeni-kurs"
    static.mkdir(parents=True)
    (static / "index.html").write_text("Yeni kurs", encoding="utf-8")
    startup = []
    monkeypatch.setattr("dokuders.api.main.get_pg_dsn", lambda: "test")
    monkeypatch.setattr("dokuders.api.main.setup_tracing", lambda: startup.append("tracing"))
    monkeypatch.setattr("dokuders.api.main.apply_schema", lambda dsn: startup.append("schema"))
    monkeypatch.setattr("dokuders.api.main.setup_store", lambda: startup.append("store"))
    monkeypatch.setattr("dokuders.api.main.ensure_fts", lambda: startup.append("fts"))
    monkeypatch.setattr("dokuders.api.main.database_health", lambda: {"status": "ok", "db": "ok"})
    with TestClient(app()) as client:
        assert client.get("/yeni-kurs?course=5").text == "Yeni kurs"
        assert client.get("/health").json() == {"status": "ok", "db": "ok"}
        assert client.get("/llms").json() == courses.ALLOWED_LLMS
        assert client.get("/_health").is_success
        assert client.post("/_upload").status_code == 400
    assert startup == ["tracing", "schema", "store", "fts"]
