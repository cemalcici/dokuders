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


def lesson_payload(exercise, chat_mode="normal"):
    """Tek alıştırmalı hazır ders yanıtını, servisin vermediği gizli alanlarla birlikte kurar."""
    return {
        "status": "ready", "title": "Ders", "module_title": "Modül", "objective": "Hedef", "progress": "in_progress",
        "content": {"summary": "", "blocks": [{"type": "exercise", "prompt": "Bir test yaz.", "sources": [],
                                               "rubric": "GİZLİ-RUBRİK"}]},
        "attempts": {}, "exercise": {0: exercise}, "chat_mode": chat_mode,
    }


@pytest.fixture
def learning(courses):
    """Ders state modülünü kurs modülüyle aynı ortamda yükler."""
    from dokuders.web import learning

    return learning


def lesson_state(learning):
    """Hazır bir dersi gösteren öğrenme state'i kurar."""
    state = learning.LearningState(_reflex_internal_init=True)
    state.viewing_course, state.viewing_lesson, state._visit = 7, 18, 1
    return state


def test_evaluation_states_and_privacy(learning, monkeypatch):
    """Bekleyen, biten ve başarısız değerlendirmeyi gösterir; rubrik ve yanılgı state'e girmez."""
    state = lesson_state(learning)
    pending = {"submitted": True, "evaluation": "pending", "verdict": None, "feedback": None}
    state._show_lesson(lesson_payload(pending))
    assert state.blocks[0].evaluation == "pending" and state._waiting()
    done = {"submitted": True, "evaluation": "done", "verdict": "partial", "feedback": "Fixture eksik.",
            "misconception": "GİZLİ-YANILGI", "rubric_indices": [1]}
    state._show_lesson(lesson_payload(done))
    block = state.blocks[0]
    assert (block.evaluation, block.verdict, block.review) == ("done", "partial", "Fixture eksik.")
    assert not state._waiting()
    text = str(state.dict())
    for secret in ("GİZLİ-RUBRİK", "GİZLİ-YANILGI", "rubric", "misconception"):
        assert secret not in text

    calls = []
    monkeypatch.setattr(learning, "call_service", lambda identity, op, **kwargs: calls.append((op, kwargs)))
    state._show_lesson(lesson_payload({**pending, "evaluation": "failed"}))
    event = asyncio.run(learning.LearningState.retry_evaluation.fn(state, 18, 0))
    assert calls == [(learning.service.retry_evaluation, {"course_id": 7, "lesson_id": 18, "block_index": 0})]
    assert event is not None and not state.working


def test_chat_send_and_hint_mode(learning, monkeypatch):
    """Boş mesajı uyarır, cevabı kaynağıyla ekler, ipucu modunu ve meşgul hatasını gösterir."""
    from fastapi import HTTPException

    state = lesson_state(learning)
    state._show_lesson(lesson_payload({"submitted": False, "evaluation": "none"}, chat_mode="ipucu"))
    assert state.chat_mode == "ipucu"
    calls = []

    def send(identity, operation, **kwargs):
        """Sohbet servisini taklit eder."""
        calls.append(kwargs)
        return {"answer": "Fixture'a bak.", "sources": [{"url": "https://docs.example.org/f", "heading": "F"}],
                "mode": "ipucu"}

    monkeypatch.setattr(learning, "call_service", send)
    asyncio.run(learning.LearningState.send_chat.fn(state, 18, {"message": "   "}))
    assert state.chat_warning and not calls
    asyncio.run(learning.LearningState.send_chat.fn(state, 18, {"message": "Cevap ne?"}))
    assert calls == [{"course_id": 7, "lesson_id": 18, "message": "Cevap ne?"}]
    assert [(m.role, m.content) for m in state.chat] == [("user", "Cevap ne?"), ("assistant", "Fixture'a bak.")]
    assert state.chat[1].sources[0].title == "F" and not state.chat_busy and not state.chat_pending

    def busy(identity, operation, **kwargs):
        """Aynı ders için süren sohbet turunu taklit eder."""
        raise HTTPException(409, "Bu ders için bir sohbet cevabı hazırlanıyor.")

    monkeypatch.setattr(learning, "call_service", busy)
    asyncio.run(learning.LearningState.send_chat.fn(state, 18, {"message": "Tekrar"}))
    assert state.chat_error == "Bu ders için bir sohbet cevabı hazırlanıyor." and len(state.chat) == 2
    assert not state.chat_busy


def test_safe_markdown_blocks_raw_html_and_images():
    """Model metni ham HTML eklentisi olmadan çizilir; görsel yüklenmez, bağlantı yeni sekmede açılır."""
    import reflex as rx
    from dokuders.web.ui import safe_markdown

    markdown = safe_markdown(rx.Var(_js_expr="text", _var_type=str)).children[0]
    plugins = str(markdown.rehype_plugins)
    assert "rehypeRaw" not in plugins and "rehypeKatex" in plugins
    image = markdown.format_component("img")
    assert "RadixThemesText" in image and "props.alt" in image and "jsx(\"img\"" not in image
    link = markdown.format_component("a")
    assert '"_blank"' in link and "noopener noreferrer nofollow" in link


def test_load_poll_error_keeps_lesson(learning, monkeypatch):
    """Ders gösterildikten sonra gelen yenileme hatası dersi silmez, yalnız uyarı gösterir."""
    from reflex.istate.data import ReflexURL, RouterData
    from reflex.state import State

    root = State(_reflex_internal_init=True)
    root.router = RouterData(url=ReflexURL("http://localhost/kurs/7/ders/18"))
    pending = {"submitted": True, "evaluation": "pending", "verdict": None, "feedback": None}
    responses = iter([lesson_payload(pending)])

    def call(identity, operation, *args, **kwargs):
        """İlk yüklemeyi döndürür, sonraki yenilemede hata verir."""
        if operation is learning.service.chat_history:
            return []
        try:
            return next(responses)
        except StopIteration:
            raise RuntimeError("geçici") from None

    async def no_wait(seconds):
        """Yenileme beklemesini atlar."""

    monkeypatch.setattr(learning, "call_service", call)
    monkeypatch.setattr(learning.asyncio, "sleep", no_wait)

    async def load():
        """Ders sayfasını yükler; bekleyen değerlendirme yenilemeyi tetikler."""
        state = await root.get_state(learning.LearningState)
        from dokuders.web.app import app

        session = state.router.session
        namespace = SimpleNamespace(token_to_sid={session.client_token: session.session_id})
        monkeypatch.setattr(type(app), "event_namespace", property(lambda self: namespace))
        await learning.LearningState.load_learning.fn(state)
        return state

    state = asyncio.run(load())
    assert state.view_status == "ready" and len(state.blocks) == 1 and state.view_error


def test_profile_stale_read_cannot_restore_cleared_notes(courses, monkeypatch):
    """Temizlemeden önce başlayıp sonra dönen profil okuması silinen notu geri çizemez.

    İlk okuma bekletilir; bu sırada notlar temizlenir ve yeni profil çizilir. Eski okuma
    en son döndüğünde istek numarası eskidiği için sonucu atılmalıdır.
    """
    from reflex.event import Event
    from reflex.istate.manager.memory import StateManagerMemory
    from reflex.istate.manager.token import BaseStateToken
    from reflex_base.event.processor import BaseStateEventProcessor
    from reflex_base.utils.format import format_event_handler

    from dokuders.web import profile

    def snapshot(notes):
        """Yalnız öğretme notu dolu, başka alanı boş bir servis profili üretir."""
        return {"concepts": [], "observations": [], "teaching_notes": notes}

    async def scenario():
        """Eski okumayı temizlemeden sonra serbest bırakıp son durumu denetler."""
        started = asyncio.Event()
        release = asyncio.Event()

        async def call(_call_service, _identity, operation, **_kwargs):
            """İlk profil okumasını bekletir; temizleme sonrası okuma boş not döndürür."""
            if operation is profile.service.get_profile and not started.is_set():
                started.set()
                await release.wait()
                return snapshot("Eski not")
            return None if operation is profile.service.clear_teaching_notes else snapshot("")

        async def emit_update(update, token):
            """Durum farklarını bu testte kullanmaz."""

        monkeypatch.setattr(profile.asyncio, "to_thread", call)
        manager = StateManagerMemory()
        token = BaseStateToken(ident="profile-race", cls=profile.ProfileState)
        processor = BaseStateEventProcessor().configure(
            state_manager=manager, event_namespace=SimpleNamespace(emit_update=emit_update),
        )
        async with processor:
            async with manager.modify_state(token) as root:
                state = await root.get_state(profile.ProfileState)
            load = await processor.enqueue(token.ident, Event(
                name=format_event_handler(profile.ProfileState.load_profile), payload={},
            ))
            await asyncio.wait_for(started.wait(), timeout=1)
            clear = await processor.enqueue(token.ident, Event(
                name=format_event_handler(profile.ProfileState.clear_notes), payload={},
            ))
            await asyncio.wait_for(clear, timeout=1)
            release.set()
            await asyncio.wait_for(load, timeout=1)
            assert state.teaching_notes == "" and state.profile_status == "empty" and not state.saving

    asyncio.run(scenario())


def test_document_url_shows_dbt_html_page():
    """dbt'nin ham Markdown adresi öğrenciye HTML sayfası olarak açılır, diğerleri değişmez."""
    from dokuders.web.curriculum import document_url

    assert document_url("https://docs.getdbt.com/reference/dbt-jinja-functions/ref.md") == (
        "https://docs.getdbt.com/reference/dbt-jinja-functions/ref"
    )
    assert document_url("https://spark.apache.org/docs/latest/api.md") == "https://spark.apache.org/docs/latest/api.md"
    assert document_url("javascript:alert(1)") == "" and document_url(None) == ""
