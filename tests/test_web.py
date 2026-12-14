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


def test_owner_key_is_backend_only(courses):
    """Sahip şifresinin ilk durum, değişiklik ve WebSocket çıktısına girmediğini doğrular."""
    from reflex.state import StateUpdate
    from reflex_base.utils import format

    state = courses.CourseState(_reflex_internal_init=True)
    owner_key = "sahip-anahtarı-tarayıcıya-gitmez"
    state._owner_key = owner_key
    state.warning = "Bir uyarı"
    assert "_owner_key" not in state.base_vars
    assert state._identity() == {"supplied_owner_key": owner_key, "model": state.model,
                                 "version": state._identity_version}
    delta = state.get_delta()
    for output in (state.dict(), state.dict(initial=True), delta, StateUpdate(delta=delta)):
        serialized = format.json_dumps(output)
        assert owner_key not in serialized and "_owner_key" not in serialized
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
    monkeypatch.setenv("OWNER_KEY", OWNER_KEY)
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
        page = client.get("/yeni-kurs?course=5")
        assert page.text == "Yeni kurs" and "script-src" in page.headers["Content-Security-Policy"]
        assert client.get("/health").json() == {"status": "ok", "db": "ok"}
        assert client.get("/llms").json() == courses.ALLOWED_LLMS
        assert client.get("/_health").is_success
        assert client.post("/_upload").status_code == 400
        assert client.post("/_upload", content=b"x" * (3 * 1024 * 1024)).status_code == 413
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


OWNER_KEY = "test-sahip-sifresi-24-karakterden-uzun"


def owner_login(state, monkeypatch):
    """Kurulumun `OWNER_KEY`'ini ortama koyar ve kurs state'inde sahip girişi yapar."""
    from dokuders.web import courses

    monkeypatch.setenv("OWNER_KEY", OWNER_KEY)
    asyncio.run(courses.CourseState.owner_login.fn(state, {"owner_key": OWNER_KEY}))
    assert state.access == "owner"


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


def test_safe_markdown_links_only_http():
    """Yalnız http(s) adresi bağlantı olur; `javascript:` ve öbür şemalar düz metin kalır."""
    import re

    import reflex as rx

    from dokuders.web.ui import safe_markdown

    link = safe_markdown(rx.Var(_js_expr="text", _var_type=str)).children[0].format_component("a")
    guard = re.search(r"isTrue\(/(.+?)/i\.test\(props\.href", link)
    web = re.compile(guard[1].replace("\\/", "/"), re.I)
    assert web.match("https://example.org") and web.match("HTTP://example.org/a")
    for href in ("javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,x", "mailto:a@b.c", "/yerel", ""):
        assert not web.match(href)
    # Bağlantı yalnız koşulun doğru kolunda; yanlış kolda yalnız çocuk metin var.
    shown, plain = link.split("isTrue(", 1)[1].split("):(", 1)
    assert "RadixThemesLink" in shown and "href:props.href" in shown
    assert "RadixThemesLink" not in plain and "href" not in plain


def test_inline_code_renders_only_backticks():
    """Düz metnin yalnız ters tırnaklı parçası kod olur; markdown ve ham HTML çalışmaz."""
    import reflex as rx

    from dokuders.web.ui import inline_code

    output = str(rx.heading(inline_code(rx.Var(_js_expr="text", _var_type=str))))
    assert "text.split(/`([^`]+)`/)" in output and "RadixThemesCode" in output
    assert "ReactMarkdown" not in output and "dangerouslySetInnerHTML" not in output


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
    owner_login(asyncio.run(root.get_state(learning.CourseState)), monkeypatch)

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


def code_payload(prediction, **fields):
    """Bir kod ve bir boş alıştırma bloğu olan hazır ders yanıtını verilen tahmin durumuyla kurar."""
    payload = lesson_payload({"submitted": False, "evaluation": "none", "verdict": None, "feedback": None})
    code = {"type": "code", "code": "x = 1", "language": "python", "predict_prompt": "Ne olur?", "sources": []}
    payload["content"]["blocks"].insert(0, code)
    return payload | {"exercise": {0: prediction, 1: payload["exercise"][0]}} | fields


NO_PREDICTION = {"submitted": False, "evaluation": "none", "verdict": None, "feedback": None}
PENDING_PREDICTION = {**NO_PREDICTION, "submitted": True, "evaluation": "pending", "explanation": "x bir olur."}


def test_lesson_neighbours(learning):
    """İlk derste önceki, son derste sonraki bağlantı boştur; yazılmamış dersten de geri dönülür."""
    state = lesson_state(learning)
    for status, previous, following in (("ready", None, 19), ("planned", 17, 19), ("failed", 17, 19),
                                        ("generating", 17, None)):
        content = lesson_payload(NO_PREDICTION)["content"] if status == "ready" else None
        state._show_lesson(lesson_payload(NO_PREDICTION) | {
            "status": status, "content": content, "previous_lesson_id": previous, "next_lesson_id": following,
        })
        assert state.previous_href == (f"/kurs/7/ders/{previous}" if previous else "")
        assert state.next_href == (f"/kurs/7/ders/{following}" if following else "")
    page = rendered(learning.lesson_page())
    assert "Dersler arası geçiş" in page and page.count('"Sonraki ders"') == 1
    assert "Sonraki ders" not in rendered(learning.completion_banner())


def test_lesson_change_resets_state(learning, monkeypatch):
    """Komşu derse geçince önceki dersin içeriği, geri bildirimi ve sohbeti kalmaz."""
    from reflex.istate.data import ReflexURL, RouterData
    from reflex.state import State

    root = State(_reflex_internal_init=True)
    owner_login(asyncio.run(root.get_state(learning.CourseState)), monkeypatch)
    state = asyncio.run(root.get_state(learning.LearningState))
    done = PENDING_PREDICTION | {"evaluation": "done", "verdict": "correct", "feedback": "Tamam."}
    old = code_payload(done, progress="completed", adaptation_note="Eski not", previous_lesson_id=17, next_lesson_id=19)
    old["content"]["summary"] = "Eski özet"
    planned = lesson_payload(NO_PREDICTION) | {
        "status": "planned", "title": "Yeni", "module_title": "Yeni modül", "objective": "Yeni hedef",
        "content": None, "exercise": {}, "progress": "not_started", "previous_lesson_id": 18, "next_lesson_id": None,
    }
    during = []

    def call(identity, operation, *args, **kwargs):
        """Derse göre yanıt verir ve yükleme sürerken ekranda ne olduğunu kaydeder."""
        if operation is learning.service.chat_history:
            return [{"role": "user", "content": "Eski soru"}]
        during.append((state.view_status, state.blocks, state.previous_href, state.next_href, state.chat))
        return old if args == (7, 18) else planned

    monkeypatch.setattr(learning, "call_service", call)
    for lesson_id in (18, 19):
        root.router = RouterData(url=ReflexURL(f"http://localhost/kurs/7/ders/{lesson_id}"))
        asyncio.run(learning.LearningState.load_learning.fn(state))
        if lesson_id == 18:
            assert state.completed and state.summary and state.adaptation_note and state.chat and state.blocks
            state.chat_error, state.chat_warning, state.working, state.generation_line = "Eski", "Eski", True, "Eski"
    assert during[1] == ("loading", [], "", "", [])
    assert (state.view_title, state.module_title, state.objective) == ("Yeni", "Yeni modül", "Yeni hedef")
    assert state.previous_href == "/kurs/7/ders/18" and state.view_status == "planned"
    assert not any((state.next_href, state.completed, state.summary, state.adaptation_note, state.generation_line,
                    state.blocks, state.chat, state.chat_error, state.chat_warning, state.working,
                    state.quizzes, state.exercise_count, state.exercise_done))
    # Eski dersin gecikmiş izleyicisi yeni derse dokunmadan döner.
    asyncio.run(learning.LearningState.watch_lesson.fn(state, state._visit - 1))
    assert len(during) == 2 and state.view_title == "Yeni"


def test_prediction_result_survives_reload(learning):
    """Tahminin sonucu ve açıklaması yalnız servis verisinden gelir; alıştırma sayımına girmez."""
    state = lesson_state(learning)
    state._show_lesson(code_payload(NO_PREDICTION))
    assert not state.blocks[0].submitted and state.blocks[0].revealed == "" and not state._waiting()
    state._show_lesson(code_payload(PENDING_PREDICTION))
    assert state.blocks[0].revealed == "x bir olur." and state._waiting()
    assert state.exercise_count == 1 and not state.exercise_done
    done = PENDING_PREDICTION | {"evaluation": "done", "verdict": "incorrect", "feedback": "x değişmez."}
    reloaded = lesson_state(learning)
    reloaded._show_lesson(code_payload(done))
    block = reloaded.blocks[0]
    assert (block.submitted, block.verdict, block.review, block.revealed) == (
        True, "incorrect", "x değişmez.", "x bir olur.")
    assert learning.VERDICTS["incorrect"][0] == "Yanlış"
    view = rendered(learning.code_block(learning.LearningState.blocks[0]))
    assert view.index("Değerlendiriliyor") < view.index('["revealed"]')


def test_prediction_during_running_poll_is_followed(learning, monkeypatch):
    """İzleyicinin okuması sürerken gönderilen tahmin eski okumayla silinmez ve sonucuna kadar izlenir."""
    from reflex.state import State

    root = State(_reflex_internal_init=True)
    state = asyncio.run(root.get_state(learning.LearningState))
    state.viewing_course, state.viewing_lesson, state._visit = 7, 18, 1
    state._show_lesson(code_payload(NO_PREDICTION))
    done = PENDING_PREDICTION | {"evaluation": "done", "verdict": "correct", "feedback": "Tamam."}
    shown, events = [], []
    reads = iter(["eski", code_payload(PENDING_PREDICTION), code_payload(PENDING_PREDICTION), code_payload(done)])

    def call(identity, operation, *args, **kwargs):
        """İlk okuma sürerken tahmini gönderir, sonra tahminden önceki yanıtı döndürür."""
        if operation is learning.service.chat_history:
            return []
        if operation is learning.service.reveal_code:
            return {"explanation": "x bir olur."}
        shown.append(state.blocks[0].evaluation)
        data = next(reads)
        if data == "eski":
            events.append(asyncio.run(learning.LearningState.predict.fn(state, 18, 0, {"prediction": "x 1 olur"})))
            # Çalışan izleyici varken ikinci izleyici açılmaz.
            asyncio.run(learning.LearningState.watch_lesson.fn(state, 1))
            return code_payload(NO_PREDICTION)
        return data

    async def no_wait(seconds):
        """Yenileme beklemesini atlar."""

    monkeypatch.setattr(learning, "call_service", call)
    monkeypatch.setattr(learning.asyncio, "sleep", no_wait)

    async def watch():
        """İzleyiciyi bağlı bir sekme varmış gibi çalıştırır."""
        from dokuders.web.app import app

        session = state.router.session
        namespace = SimpleNamespace(token_to_sid={session.client_token: session.session_id})
        monkeypatch.setattr(type(app), "event_namespace", property(lambda self: namespace))
        await learning.LearningState.watch_lesson.fn(state, 1)

    asyncio.run(watch())
    assert events[0] is not None and shown == ["none", "none", "pending", "pending"]
    assert state.blocks[0].evaluation == "done" and state._poller == 0 and not state.working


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
                monkeypatch.setenv("OWNER_KEY", OWNER_KEY)
                await profile.CourseState.owner_login.fn(await root.get_state(profile.CourseState),
                                                         {"owner_key": OWNER_KEY})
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


def test_document_url_shows_html_page():
    """Bilinen sitelerin ham Markdown adresi öğrenciye HTML sayfası olarak açılır, diğerleri değişmez."""
    from dokuders.web.curriculum import document_url

    assert document_url("https://docs.getdbt.com/reference/dbt-jinja-functions/ref.md") == (
        "https://docs.getdbt.com/reference/dbt-jinja-functions/ref"
    )
    for page in ("https://docs.langchain.com/oss/python/langchain/quickstart", "https://gofastmcp.com/docs/changelog"):
        assert document_url(f"{page}.md") == page
    assert document_url("https://spark.apache.org/docs/latest/api.md") == "https://spark.apache.org/docs/latest/api.md"
    assert document_url("javascript:alert(1)") == "" and document_url(None) == ""


def rendered(component) -> str:
    """Derlenen bileşenin JS çıktısındaki `\\uXXXX` kaçışlarını okunur Türkçeye çevirir."""
    import re

    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda match: chr(int(match[1], 16)), str(component))


def serialized(state) -> str:
    """State'in tarayıcıya gidebilecek bütün çıktılarını tek metinde toplar."""
    from reflex.state import StateUpdate
    from reflex_base.utils import format

    delta = state.get_delta()
    return "".join(format.json_dumps(output) for output in (
        state.dict(), state.dict(initial=True), delta, StateUpdate(delta=delta),
    ))


def course_root(courses):
    """Kök state altında kurs state'ini kurar; kimlik değişimi alt state'lere buradan ulaşır."""
    from reflex.state import State

    root = State(_reflex_internal_init=True)
    return root, asyncio.run(root.get_state(courses.CourseState))


def test_owner_login_and_logout_states(courses, monkeypatch):
    """Giriş, yanlış şifre, hız sınırı ve çıkış geçişlerini; şifrenin tarayıcıya gitmediğini sınar."""
    _, state = course_root(courses)
    assert not state._refresh_access() and state.access == "none"
    run = asyncio.run

    checked = []
    monkeypatch.setattr(courses, "verify_owner_key", lambda key: checked.append(key) or key == "dogru-anahtar")
    run(courses.CourseState.owner_login.fn(state, {"owner_key": "yanlis"}))
    assert state.access == "none" and state.access_error == "Şifre doğrulanamadı." and not state._owner_key
    model = courses.ALLOWED_LLMS[-1]
    state.model = model
    redirect = run(courses.CourseState.owner_login.fn(state, {"owner_key": "dogru-anahtar"}))
    assert state.access == "owner" and not state.access_error and "/kurslar" in str(redirect)
    identity = state._identity()
    assert identity == {"supplied_owner_key": "dogru-anahtar", "model": model, "version": identity["version"]}
    assert "dogru-anahtar" not in serialized(state)
    run(courses.CourseState.owner_logout.fn(state))
    assert state.access == "none" and not state._owner_key and state.access_notice == "Çıkış yapıldı."
    assert checked == ["yanlis", "dogru-anahtar"]

    def limited(key):
        """Yanlış deneme bütçesi dolmuş gibi davranır."""
        raise courses.HTTPException(429, "Çok fazla istek. Biraz sonra tekrar dene.")

    monkeypatch.setattr(courses, "verify_owner_key", limited)
    run(courses.CourseState.owner_login.fn(state, {"owner_key": "yanlis"}))
    assert "tekrar dene" in state.access_error and state.access == "none"


def test_login_page_and_lock_card(courses):
    """Giriş sayfası kurulum şifresini ister; kilit kartı giriş ve vitrine yönlendirir."""
    page = rendered(courses.owner_page())
    assert "Giriş" in page and "Kurulum şifrenle gir" in page and "Kurulum şifresi" in page
    # Girişli kişi açılışta Kurslarım'a yönlenir; sayfa ona ayrı bağlantılar çizmez.
    assert "Profilim" not in page and '"/profil"' not in page
    assert "Sahip" not in page and "Sahip olarak girdin" not in rendered(courses.access_bar())
    gate = rendered(courses.access_gate())
    assert "Giriş yap" in gate and '"/giris"' in gate and "Örnek kursları gez" in gate and '"/vitrin"' in gate


SENTINEL = "KISISEL-SENTINEL"


def fill_personal(root, courses):
    """Kurs, ders ve profil state'lerini ayırt edilebilir kişisel veriyle doldurur."""
    from dokuders.web.learning import LearningState
    from dokuders.web.profile import ProfileState

    course = asyncio.run(root.get_state(courses.CourseState))
    learning = asyncio.run(root.get_state(LearningState))
    profile = asyncio.run(root.get_state(ProfileState))
    course.course_id, course.question, course.claims = 9, f"{SENTINEL} soru", [f"{SENTINEL} beyan"]
    course.title, course.status = f"{SENTINEL} kurs", "question"
    learning.view_title, learning.summary, learning.goal = f"{SENTINEL} ders", f"{SENTINEL} özet", SENTINEL
    learning.view_status, learning._visit = "ready", 4
    profile.teaching_notes, profile.profile_status, profile._profile_request = f"{SENTINEL} not", "ready", 3
    return course, learning, profile


def assert_personal_empty(course, learning, profile):
    """Üç kişisel state'in boşaldığını ve tarayıcıya gidecek çıktıda kişisel veri kalmadığını denetler."""
    assert course.course_id == 0 and not course.question and not course.claims and course.status == "form"
    assert not learning.view_title and not learning.summary and learning._visit == 5
    assert not profile.teaching_notes and profile._profile_request == 4
    root = course.parent_state
    assert SENTINEL not in serialized(root)


def test_owner_logout_clears_personal_state(courses, monkeypatch):
    """Sahip çıkışı kurs, ders ve profil alanlarını boşaltır; sayaçlar geri değil ileri gider."""
    root, state = course_root(courses)
    course, learning, profile = fill_personal(root, courses)
    state._owner_key = "sahip"
    state._refresh_access()
    version = state._identity_version
    asyncio.run(courses.CourseState.owner_logout.fn(state))
    assert state.access_notice == "Çıkış yapıldı." and state._identity_version == version + 1
    assert_personal_empty(course, learning, profile)


def test_late_result_after_logout_is_dropped(courses, monkeypatch):
    """Çıkıştan önce başlayan kurs ve profil işlemleri çıkıştan sonra dönünce state'e yazılmaz."""
    from reflex.event import Event
    from reflex.istate.manager.memory import StateManagerMemory
    from reflex.istate.manager.token import BaseStateToken
    from reflex_base.event.processor import BaseStateEventProcessor
    from reflex_base.utils.format import format_event_handler

    from dokuders.web import profile

    async def scenario():
        """İki işlemi servis içinde bekletir, çıkış yapar, sonra işlemleri bırakır."""
        started = {"profile": asyncio.Event(), "course": asyncio.Event()}
        release = asyncio.Event()

        async def call(function, identity=None, operation=None, *args, **kwargs):
            """Profil okumasını ve kurs başlatmayı eski kimlikle bekletip kişisel veri döndürür.

            Çıkıştan sonraki sayfa yenilemesi yalnız herkese açık kaynak listesini ister.
            """
            if function is courses.service.list_sources:
                return []
            assert identity["supplied_owner_key"] == "sahip"
            if operation is profile.service.get_profile:
                started["profile"].set()
                await release.wait()
                return {"concepts": [], "observations": [], "teaching_notes": f"{SENTINEL} geç not"}
            started["course"].set()
            await release.wait()
            return {"course_id": 77, "status": "question", "question": {
                "number": 1, "question": f"{SENTINEL} geç soru", "why": "", "options": ["A"], "suggested": 0,
            }}

        async def emit_update(update, token):
            """Durum farklarını bu testte kullanmaz."""

        monkeypatch.setattr(courses.asyncio, "to_thread", call)
        manager = StateManagerMemory()
        token = BaseStateToken(ident="logout-race", cls=profile.ProfileState)
        processor = BaseStateEventProcessor().configure(
            state_manager=manager, event_namespace=SimpleNamespace(emit_update=emit_update),
        )
        async with processor:
            async with manager.modify_state(token) as root:
                course = await root.get_state(courses.CourseState)
                state = await root.get_state(profile.ProfileState)
                course._owner_key = "sahip"
            load = await processor.enqueue(token.ident, Event(
                name=format_event_handler(profile.ProfileState.load_profile), payload={},
            ))
            start = await processor.enqueue(token.ident, Event(
                name=format_event_handler(courses.CourseState.start), payload={"form": {"goal": "dbt"}},
            ))
            await asyncio.wait_for(started["profile"].wait(), timeout=1)
            await asyncio.wait_for(started["course"].wait(), timeout=1)
            logout = await processor.enqueue(token.ident, Event(
                name=format_event_handler(courses.CourseState.owner_logout), payload={},
            ))
            await asyncio.wait_for(logout, timeout=1)
            release.set()
            await asyncio.wait_for(load, timeout=1)
            await asyncio.wait_for(start, timeout=1)
            assert course.access == "none" and course.course_id == 0 and not course.question
            assert not course.busy and not course.error
            assert not state.teaching_notes and state.profile_status != "ready"
            assert SENTINEL not in serialized(root)

    asyncio.run(scenario())


def test_password_inputs_are_uncontrolled(courses):
    """Sahip şifresi alanı state'e bağlanmaz: ne value ne on_change taşır."""
    import re

    for component in (courses.owner_page(),):
        props = re.findall(r'jsx\(RadixThemesTextField\.Root,\{([^{}]*type:"password"[^{}]*)\}', str(component))
        assert len(props) == 1
        assert "value:" not in props[0] and "onChange" not in props[0] and "defaultValue" not in props[0]


def test_pages_without_identity_show_gate(learning, monkeypatch):
    """Girişsiz kurs sayfası servisi çağırmadan kilit kartına (giriş ve vitrin) geçer."""
    from reflex.istate.data import ReflexURL, RouterData
    from reflex.state import State

    monkeypatch.setattr(learning, "call_service", lambda *args, **kwargs: pytest.fail("servis çağrılmamalı"))
    root = State(_reflex_internal_init=True)
    root.router = RouterData(url=ReflexURL("http://localhost/kurs/7"))

    async def load():
        """Kurs sayfasını kimliksiz yükler."""
        state = await root.get_state(learning.LearningState)
        await learning.LearningState.load_learning.fn(state)
        return state

    state = asyncio.run(load())
    assert state.view_status == "locked" and state.access == "none" and not state.view_error


def test_showcase_lesson_is_read_only(courses, monkeypatch):
    """Vitrin dersi kimlik okumadan yüklenir, quiz çözümlü örnektir ve ders ağaçtaki yerini bilir."""
    from reflex.istate.data import ReflexURL, RouterData
    from reflex.state import State

    from dokuders.web import showcase

    tree = {"id": 3, "title": "dbt", "goal": "dbt öğren", "glossary": [
        {"term": "Model", "explanation": "SQL dosyası.", "source_url": "https://docs.getdbt.com/model.md"},
    ], "modules": [
        {"title": "Giriş", "lessons": [{"id": 10, "title": "İlk"}, {"id": 11, "title": "İkinci"}]},
        {"title": "Testler", "lessons": [{"id": 12, "title": "Üçüncü"}]},
    ]}
    content = {"title": "İkinci", "summary": "Özet", "blocks": [
        {"type": "explanation", "markdown": "Metin", "sources": [{"heading": "Ref", "url": "https://x.org"}]},
        {"type": "quiz", "question": "Hangisi?", "correct_option": 1, "sources": [],
         "options": [{"text": "A", "explanation": "A değil."}, {"text": "B", "explanation": "B doğru."}]},
        {"type": "exercise", "prompt": "Yaz.", "sources": []},
    ]}
    monkeypatch.setattr(showcase.service, "get_showcase_curriculum", lambda course_id: tree)
    monkeypatch.setattr(showcase.service, "get_showcase_lesson",
                        lambda course_id, lesson_id: content if (course_id, lesson_id) == (3, 11) else None)
    root = State(_reflex_internal_init=True)
    root.router = RouterData(url=ReflexURL("http://localhost/dokuders/vitrin/3/ders/11"))

    async def load():
        """Vitrin dersini yükler."""
        state = await root.get_state(showcase.ShowcaseState)
        await showcase.ShowcaseState.load_page.fn(state)
        return state

    state = asyncio.run(load())
    assert state.status == "ready" and state.lesson_title == "İkinci" and state.module_title == "Giriş"
    assert (state.prev_href, state.next_href) == ("/vitrin/3/ders/10", "/vitrin/3/ders/12")
    assert state.lesson_position == "Ders 2/3" and state.glossary[0].source_url == "https://docs.getdbt.com/model"
    quiz = state.blocks[1]
    assert [option.text for option in quiz.options] == ["A", "B"] and all(o.disabled for o in quiz.options)
    assert [option.mark for option in quiz.options] == ["", "dogru"]
    assert [option.explanation for option in quiz.options] == ["A değil.", "B doğru."]

    root.router = RouterData(url=ReflexURL("http://localhost/vitrin/abc"))
    state = asyncio.run(load())
    assert state.status == "missing"


def test_showcase_state_drops_answer_fields(courses, monkeypatch):
    """Servis cevap alanları döndürse bile vitrin state'i ve tarayıcı çıktısı onları taşımaz.

    Quiz çözümlü örnek olduğundan (karar 44) quiz gerekçesi görünür; bu test arayüzün
    ikinci savunma hattını sınar: kod açıklaması, rubrik ve beklenen cevap state'e aktarılmaz.
    """
    from reflex.istate.data import ReflexURL, RouterData
    from reflex.state import State

    from dokuders.web import showcase

    secret = "CEVAP-SENTINEL"
    tree = {"id": 3, "title": "dbt", "goal": "dbt öğren", "glossary": [], "modules": [
        {"title": "Giriş", "lessons": [{"id": 10, "title": "İlk"}]},
    ]}
    content = {"title": "İlk", "summary": "Özet", "blocks": [
        {"type": "quiz", "question": "Hangisi?", "correct_option": 1, "sources": [],
         "options": [{"text": "A", "explanation": "A değil.", "is_correct": False},
                     {"text": "B", "explanation": "B doğru.", "is_correct": True}]},
        {"type": "code", "code": "print(1)", "predict_prompt": "Ne yazar?", "explanation": secret, "sources": []},
        {"type": "exercise", "prompt": "Yaz.", "rubric": [secret], "expected_answer": secret, "sources": []},
    ]}
    monkeypatch.setattr(showcase.service, "get_showcase_curriculum", lambda course_id: tree)
    monkeypatch.setattr(showcase.service, "get_showcase_lesson", lambda course_id, lesson_id: content)
    root = State(_reflex_internal_init=True)
    root.router = RouterData(url=ReflexURL("http://localhost/vitrin/3/ders/10"))

    async def load():
        """Vitrin dersini sentetik cevaplı içerikle yükler."""
        state = await root.get_state(showcase.ShowcaseState)
        await showcase.ShowcaseState.load_page.fn(state)
        return state

    state = asyncio.run(load())
    assert state.status == "ready" and len(state.blocks) == 3
    assert secret not in serialized(state) and secret not in repr(state.blocks)


def showcase_lesson(monkeypatch):
    """Tek quizli bir vitrin dersini yükler; kalıcı servislerin çağrılması testi düşürür."""
    from reflex.istate.data import ReflexURL, RouterData
    from reflex.state import State

    from dokuders.web import learning, showcase

    tree = {"id": 3, "title": "dbt", "goal": "dbt öğren", "glossary": [], "modules": [
        {"title": "Giriş", "lessons": [{"id": 10, "title": "İlk"}]},
    ]}
    content = {"title": "İlk", "summary": "", "blocks": [
        {"type": "explanation", "markdown": "Metin", "sources": []},
        {"type": "quiz", "question": "Hangisi?", "correct_option": 1, "sources": [],
         "options": [{"text": "A", "explanation": "A değil."}, {"text": "B", "explanation": "B doğru."}]},
    ]}
    monkeypatch.setattr(showcase.service, "get_showcase_curriculum", lambda course_id: tree)
    monkeypatch.setattr(showcase.service, "get_showcase_lesson", lambda course_id, lesson_id: content)
    monkeypatch.setattr(learning, "call_service", lambda *args, **kwargs: pytest.fail("kalıcı çağrı yapılmamalı"))
    root = State(_reflex_internal_init=True)
    root.router = RouterData(url=ReflexURL("http://localhost/vitrin/3/ders/10"))
    state = asyncio.run(root.get_state(showcase.ShowcaseState))
    asyncio.run(showcase.ShowcaseState.load_page.fn(state))
    assert state.status == "ready"
    return showcase, state


def test_showcase_quiz_is_static_example(monkeypatch):
    """Vitrin quizi tıklanmaz: doğru şık işaretli, açıklamalar açık, tıklama olayı yok (karar 44)."""
    showcase, state = showcase_lesson(monkeypatch)
    quiz = state.blocks[1]
    assert all(option.disabled for option in quiz.options) and not hasattr(showcase.ShowcaseState, "check_quiz")
    page = rendered(showcase.lesson_page())
    assert "Doğru cevap" in page and "Kendi kurulumunu yap" in page
    assert "check_quiz" not in page and "choose" not in page


def test_showcase_toggle_on_owner_course_page(learning, monkeypatch):
    """Sahip kurs sayfasında vitrine ekler ve çıkarır; girişsizken servis çağrılmaz."""
    from dokuders.api import showcase

    root, course = course_root(learning)
    state = asyncio.run(root.get_state(learning.LearningState))
    state.viewing_course, state.view_status, state._visit = 7, "course", 1
    calls = []
    monkeypatch.setattr(learning, "call_service", lambda identity, operation, **kwargs: calls.append(
        (identity["supplied_owner_key"], operation, kwargs)))
    monkeypatch.setattr(showcase, "set_course_showcase", object())
    course._refresh_access()
    asyncio.run(learning.LearningState.set_showcase.fn(state, True))
    assert not calls and not state.is_showcase

    course._owner_key = OWNER_KEY
    course._refresh_access()
    state.viewing_course, state.view_status, state._visit = 7, "course", 2
    asyncio.run(learning.LearningState.set_showcase.fn(state, True))
    assert state.is_showcase and not state.showcase_busy
    asyncio.run(learning.LearningState.set_showcase.fn(state, False))
    assert not state.is_showcase
    assert calls == [(OWNER_KEY, showcase.set_course_showcase, {"course_id": 7, "flag": flag})
                     for flag in (True, False)]
    page = rendered(learning.course_page())
    assert "Vitrine ekle" in page and "Vitrinden çıkar" in page and "Vitrinde" in page


def test_showcase_add_needs_confirmation(learning):
    """"Vitrine ekle" yalnız onay penceresini açar; ekleme çağrısı pencerenin eyleminde, çıkarma onaysız."""
    button = rendered(learning.showcase_button(learning.LearningState))
    trigger = button[button.index("AlertDialog.Trigger"):button.index("AlertDialog.Content")]
    assert "Vitrine ekle" in trigger and "set_showcase" not in trigger
    add = '["flag"] : true'
    assert button.count(add) == 1 and button.index("AlertDialog.Action") < button.index(add)
    assert learning.SHOWCASE_WARNING in button and "kişisel ayrıntı" in button
    remove = button[:button.index("AlertDialog.Root")]
    assert "Vitrinden çıkar" in remove and '["flag"] : false' in remove


def test_delete_course_returns_to_list(courses, monkeypatch):
    """Silme listede yalnız o satırı çıkarır, kurs sayfasından Kurslarım'a döner; ret bildirimle görünür."""
    from reflex.istate.data import ReflexURL, RouterData

    root, state = course_root(courses)
    calls = []
    monkeypatch.setattr(courses, "call_service", lambda identity, operation, *args: calls.append((operation, *args)))
    state.course_rows = [courses.course_row(item) for item in COURSE_ITEMS]
    root.router = RouterData(url=ReflexURL("http://localhost/kurslar"))
    assert asyncio.run(courses.CourseState.delete_course.fn(state, 4)) is None
    assert [row.id for row in state.course_rows] == [9] and state.courses_status == "ready"
    root.router = RouterData(url=ReflexURL("http://localhost/kurs/9"))
    assert "/kurslar" in str(asyncio.run(courses.CourseState.delete_course.fn(state, 9)))
    assert calls == [(courses.lesson_service.delete_course, 4), (courses.lesson_service.delete_course, 9)]

    def refuse(*args):
        """Vitrindeki kursun reddini taklit eder."""
        raise courses.HTTPException(409, "Önce vitrinden çıkar.")

    monkeypatch.setattr(courses, "call_service", refuse)
    state.course_rows = [courses.course_row(COURSE_ITEMS[0])]
    assert "Önce vitrinden çıkar." in str(asyncio.run(courses.CourseState.delete_course.fn(state, 4)))
    assert len(state.course_rows) == 1


def test_delete_needs_confirmation_with_title(courses):
    """Silme çağrısı yalnız kursun adını gösteren onay penceresinin eyleminde durur."""
    button = rendered(courses.delete_course_button(7, "dbt temelleri"))
    content = button.index("AlertDialog.Content")
    assert "delete_course" not in button[:content] and button.count("delete_course") == 1
    assert "key:row" in rendered(courses.courses_page()).replace(" ", "")
    assert "dbt temelleri" in button[content:] and courses.DELETE_WARNING in button[content:]


def test_delete_path_returns_to_list(courses, monkeypatch):
    """Rota silme listede yalnız o satırı çıkarır, rota sayfasından listeye döner; ret bildirimle görünür."""
    from reflex.istate.data import ReflexURL, RouterData

    paths, root, state = path_root(courses)
    calls = []
    monkeypatch.setattr(paths, "call_service", lambda identity, operation, *args: calls.append((operation, *args)))
    item = {"title": "Rota", "status": "active", "stage_count": 2, "completed_stage_count": 0}
    state.path_rows = [paths.path_row(item | {"id": number}) for number in (4, 9)]
    root.router = RouterData(url=ReflexURL("http://localhost/rota"))
    assert asyncio.run(paths.PathState.delete_path.fn(state, 4)) is None
    assert [row.id for row in state.path_rows] == [9] and state.rows_status == "ready"
    root.router = RouterData(url=ReflexURL("http://localhost/rota/9"))
    assert "/rota" in str(asyncio.run(paths.PathState.delete_path.fn(state, 9)))
    assert calls == [(paths.service.delete_path, 4), (paths.service.delete_path, 9)]

    def refuse(*args):
        """Çalışan rota işinin reddini taklit eder."""
        raise courses.HTTPException(409, "Rota üzerinde bir iş sürüyor.")

    monkeypatch.setattr(paths, "call_service", refuse)
    assert "Rota üzerinde bir iş sürüyor." in str(asyncio.run(paths.PathState.delete_path.fn(state, 9)))


def test_deleted_stage_needs_confirmation(courses):
    """Silinmiş aşama ayrı rozetle görünür; yeni kurs çağrısı yalnız onay penceresinin eylemindedir."""
    from dokuders.web import paths

    page = rendered(paths.path_page())
    assert "Kurs silindi" in page and page.count('["recreate"] : true') == 1
    content = page.index("sıfırdan yeni bir kurs açılır")
    assert content < page.index('["recreate"] : true') and "Yeniden oluştur" in page[:content]


def test_import_without_owner_reads_nothing(courses, monkeypatch):
    """Sahip girişi yoksa PDF gövdesi hiç okunmaz, metin de servise gitmez."""
    _, state = course_root(courses)
    calls = []
    monkeypatch.setattr(courses, "call_service", lambda *args, **kwargs: calls.append(args))

    async def chunks():
        """Okunursa testi düşüren yükleme gövdesi."""
        raise AssertionError("gövde okundu")
        yield

    asyncio.run(courses.CourseState.import_pdf.fn(state, chunks()))
    assert state.error == courses.NOT_SIGNED_IN and not state.busy
    state.error = ""
    asyncio.run(courses.CourseState.import_text.fn(state, {"background": "Özgeçmiş"}))
    assert state.error == courses.NOT_SIGNED_IN and not state.busy and not calls


def test_deferred_topics_shown_only_when_present(courses, learning):
    """Müfredat önerisi ve kurs sayfası `deferred` konularını gösterir; alan yoksa liste boş kalır."""
    from dokuders.web.curriculum import deferred_section

    url = "https://docs.example.org/models"
    module = {"title": "Modeller", "summary": "İlk modeli yaz.", "page_urls": [url], "lessons": [{"title": "Model"}]}
    deferred = [{"topic": "snapshots", "reason": "Önce temeller; bu konu sonraki adım."}]
    state = courses.CourseState(_reflex_internal_init=True)
    step = {"status": "proposal", "proposal_number": 1, "scope_report": {},
            "curriculum": {"modules": [module], "glossary": [], "deferred": deferred}}
    state._show_step(step, design=True)
    assert [(item.topic, item.reason) for item in state.deferred] == [("snapshots", "Önce temeller; bu konu sonraki adım.")]
    del step["curriculum"]["deferred"]
    state._show_step(step, design=True)
    assert state.deferred == []

    view = learning.LearningState(_reflex_internal_init=True)
    view._show_course({"title": "dbt", "goal": "Uçtan uca", "scope_report": None, "glossary": [],
                       "modules": [], "deferred": deferred})
    assert view.course_deferred[0].topic == "snapshots"

    # Bileşen liste uzunluğuna bağlı koşulla çizilir: dolu dal başlığı taşır, boş dal hiçbir şey çizmez.
    rendered = deferred_section(learning.LearningState.course_deferred).render()["children"][0]
    assert "course_deferred" in rendered["cond_state"] and rendered["cond_state"].endswith(".length > 0)")
    assert "Bu kursta yok" in str(rendered["true_value"])
    assert rendered["false_value"]["children"] == []


def test_identity_change_clears_deferred(courses, learning):
    """Kimlik değişince müfredat önerisinin ve kurs sayfasının `deferred` listeleri boşalır."""
    root, state = course_root(courses)
    deferred = [{"topic": "snapshots", "reason": "Bu kursun hedefi dışında bırakıldı."}]
    state._show_step({"status": "proposal", "proposal_number": 1, "scope_report": {},
                      "curriculum": {"modules": [], "glossary": [], "deferred": deferred}}, design=True)
    view = asyncio.run(root.get_state(learning.LearningState))
    view._show_course({"title": "dbt", "goal": "Uçtan uca", "scope_report": None, "glossary": [],
                       "modules": [], "deferred": deferred})
    assert state.deferred and view.course_deferred

    asyncio.run(state._forget_identity())
    assert state.deferred == [] and view.course_deferred == []


PATH_STAGES = [
    {"title": "dbt temelleri", "source_slug": "dbt", "goal": "Modeller", "why_here": "Temel.",
     "focus": [{"source_slug": "dbt", "section": "", "title": "Models", "url": "https://docs.getdbt.com/m.md"}],
     "skip": True, "skip_reason": "Quiz sonuçların temelleri gösteriyor."},
    {"title": "Spark temelleri", "source_slug": "spark", "goal": "Spark SQL", "why_here": "Önce Spark.",
     "focus": [{"source_slug": "spark", "section": "sql", "title": "SQL", "url": "https://spark.apache.org/sql"}],
     "skip": False, "skip_reason": None},
    {"title": "dbt'yi Spark'a bağlamak", "source_slug": "dbt", "goal": "Adapter", "why_here": "Spark'tan sonra.",
     "focus": [{"source_slug": "dbt", "section": "", "title": "Spark setup", "url": "https://docs.getdbt.com/s"}],
     "skip": False, "skip_reason": None},
]


def path_root(courses):
    """Kök state altında rota state'ini kurar."""
    from reflex.state import State

    from dokuders.web import paths

    root = State(_reflex_internal_init=True)
    return paths, root, asyncio.run(root.get_state(paths.PathState))


def test_path_state_transitions(courses, monkeypatch):
    """Rota soru → öneri → aktif geçişlerini ve servis argümanlarını sınar."""
    paths, _, state = path_root(courses)
    calls = []
    question = {"type": "question", "number": 1, "question": "Spark deneyimin?", "why": "Seviye için.",
                "options": ["Hiç", "Biraz"], "suggested": 0}
    active = [stage | {"index": index, "course_id": 11 if index == 1 else None,
                       "state": ["skipped", "in_progress", "not_started"][index]}
              for index, stage in enumerate(PATH_STAGES)]
    replies = [
        {"path_id": 3, "status": "grilling", "running": True},
        {"path_id": 3, "status": "active", "stages": active,
         "path": {"title": "dbt + Spark", "goal": "dbt'yi Spark'ta çalıştır", "stages": PATH_STAGES}},
    ]

    def call(identity, operation, **kwargs):
        """Servis çağrısını kaydeder ve sıradaki yanıtı verir."""
        calls.append((operation, kwargs))
        return replies.pop(0)

    monkeypatch.setattr(paths, "call_service", call)
    state.path_id = 3
    state._apply({"path_id": 3, "status": "grilling", "question": question, "progress": [{"text": "Soru soruluyor"}]})
    assert state.path_view == "grilling" and state.q_number == 1 and state.q_options[0].label == "Hiç (Önerilen)"
    assert state.path_progress == ""

    event = asyncio.run(paths.PathState.answer.fn(state, 1, "Hiç"))
    assert calls[-1] == (paths.service.answer_path, {"path_id": 3, "answer": "Hiç", "number": 1})
    assert state.path_running and event is not None and not state.path_busy

    state._apply({"path_id": 3, "status": "proposal", "proposal": {
        "title": "dbt + Spark", "goal": "dbt'yi Spark'ta çalıştır", "stages": PATH_STAGES, "proposal_number": 1}})
    assert state.path_view == "proposal" and state.proposal_no == 1 and not state.path_running
    assert [stage.skipped for stage in state.stages] == [True, False, False] and state.stages[0].state == ""
    asyncio.run(paths.PathState.decide.fn(state, 1, "reject", "  "))
    assert state.path_warning and len(calls) == 1
    asyncio.run(paths.PathState.decide.fn(state, 2, "approve"))
    assert len(calls) == 1

    assert asyncio.run(paths.PathState.decide.fn(state, 1, "approve")) is None
    assert calls[-1][1] == {"path_id": 3, "decision": "approve", "message": None, "proposal_number": 1}
    assert state.path_view == "active" and state.path_title == "dbt + Spark"
    assert [stage.state for stage in state.stages] == ["skipped", "in_progress", "not_started"]


def test_path_stage_views_and_errors(courses):
    """Aşama kartı durumlarını, sıra dışı uyarısını, kurs bağlantısını ve hata/yeniden denemeyi sınar."""
    paths, _, state = path_root(courses)
    stages = [stage | {"state": value, "course_id": course}
              for stage, (value, course) in zip(PATH_STAGES, [("skipped", None), ("done", 4), ("not_started", None)])]
    views = paths.stage_views(stages)
    assert [view.ahead for view in views] == [False, False, False]
    assert views[1].course_href == "/kurs/4" and views[0].skip_reason and views[2].course_href == ""
    assert views[0].focus[0].url == "https://docs.getdbt.com/m"
    views = paths.stage_views([stages[0], stages[2] | {"index": 2}, stages[1]])
    assert [view.ahead for view in views] == [False, False, True]

    state._apply({"path_id": 3, "status": "error", "message": "Son adım tamamlanamadı.",
                  "retry": {"type": "answer", "number": 2}})
    assert state.path_view == "error" and state.path_can_retry and state._path_retry["number"] == 2
    state.path_view = "loading"
    assert state._failed(LookupError("yok")) == "" and state.path_view == "missing"
    state.path_view = "loading"
    assert state._failed(courses.HTTPException(404, "Öğrenci veya kurs bulunamadı.")) == ""
    assert state.path_view == "missing"


def test_path_page_without_identity_and_bad_id(courses, monkeypatch):
    """Girişsiz rota sayfası kilit kartına, sayısal olmayan kimlik boş duruma düşer."""
    from reflex.istate.data import ReflexURL, RouterData

    paths, root, state = path_root(courses)
    monkeypatch.setattr(paths, "call_service", lambda *args, **kwargs: pytest.fail("servis çağrılmamalı"))
    root.router = RouterData(url=ReflexURL("http://localhost/rota/7"))
    asyncio.run(paths.PathState.load_path.fn(state))
    assert state.path_view == "locked" and state.path_id == 7
    asyncio.run(paths.PathState.load_list.fn(state))
    assert state.rows_status == "locked"
    root.router = RouterData(url=ReflexURL("http://localhost/rota/abc"))
    asyncio.run(paths.PathState.load_path.fn(state))
    assert state.path_view == "missing"


def test_path_mode_starts_path(courses, monkeypatch):
    """Yeni kurs formunda rota seçimi rota servisini çağırır ve rota sayfasına yönlendirir."""
    state = courses.CourseState(_reflex_internal_init=True)
    calls = []
    monkeypatch.setattr(courses, "call_service",
                        lambda identity, operation, **kwargs: calls.append((operation, kwargs)) or {"path_id": 8})
    courses.CourseState.select_mode.fn(state, "bilinmeyen")
    assert state.mode == "course"
    courses.CourseState.select_mode.fn(state, "path")
    event = asyncio.run(courses.CourseState.start.fn(state, {"goal": "dbt'yi Spark'ta çalıştır", "source": "dbt"}))
    assert calls == [(courses.path_service.start_path, {"goal": "dbt'yi Spark'ta çalıştır"})]
    assert "/rota/8" in str(event) and state.course_id == 0


def test_identity_change_clears_path_state(courses):
    """Kimlik değişince rota görüşmesi, aşamalar ve liste boşalır; ziyaret sayacı ileri gider."""
    paths, root, path = path_root(courses)
    course = asyncio.run(root.get_state(courses.CourseState))
    path._apply({"path_id": 3, "status": "proposal", "proposal": {
        "title": f"{SENTINEL} rota", "goal": SENTINEL, "stages": PATH_STAGES, "proposal_number": 1}})
    path.q_text, path._path_text, path._path_visit = f"{SENTINEL} soru", SENTINEL, 2
    path.path_rows = [paths.PathRow(7, "/rota/3", SENTINEL, "active", "Sürüyor", "1/3 aşama")]
    asyncio.run(course._forget_identity())
    assert path.path_view == "loading" and not path.stages and not path.path_rows and not path._path_text
    assert path._path_visit == 3 and SENTINEL not in serialized(root)


def held_service(reply):
    """Servis yanıtını test serbest bırakana kadar bekleten sahte `asyncio.to_thread` ve olaylarını verir."""
    started, release, calls = asyncio.Event(), asyncio.Event(), []

    async def held(_func, _identity, operation, **kwargs):
        """Çağrıyı kaydeder, serbest bırakılınca sabit yanıtı döndürür."""
        calls.append(operation)
        started.set()
        await release.wait()
        return reply

    return held, started, release, calls


def test_late_stage_start_after_page_change_does_not_redirect(courses, monkeypatch):
    """Aşama yanıtı öğrenci profile geçtikten sonra gelirse yönlendirmez; geç yoklama servis çağırmaz."""
    from reflex.istate.data import ReflexURL, RouterData

    paths, root, state = path_root(courses)
    held, started, release, calls = held_service({"course_id": 5, "status": "ready"})
    monkeypatch.setattr(paths.asyncio, "to_thread", held)
    root.router = RouterData(url=ReflexURL("http://localhost/rota/7"))
    state.path_id, state.path_view = 7, "active"

    async def scenario():
        """Aşamayı başlatır, yanıt beklerken sayfayı değiştirir, sonra yanıtı bırakır."""
        job = asyncio.create_task(paths.PathState.start_stage.fn(state, 1))
        await started.wait()
        root.router = RouterData(url=ReflexURL("http://localhost/profil"))
        release.set()
        return await job

    assert asyncio.run(scenario()) is None and not state.path_busy
    state.path_running = True
    asyncio.run(paths.PathState.poll_path.fn(state, 7))
    assert calls == [paths.service.start_stage] and state.path_running


def test_late_stage_start_after_identity_change_is_dropped(courses, monkeypatch):
    """Aşama yanıtı kimlik değiştikten sonra gelirse ne yazılır ne yönlendirir."""
    from reflex.istate.data import ReflexURL, RouterData

    paths, root, state = path_root(courses)
    course = asyncio.run(root.get_state(courses.CourseState))
    held, started, release, _ = held_service({"course_id": 5, "status": "ready"})
    monkeypatch.setattr(paths.asyncio, "to_thread", held)
    root.router = RouterData(url=ReflexURL("http://localhost/rota/7"))
    state.path_id, state.path_view = 7, "active"

    async def scenario():
        """Aşamayı başlatır, yanıt beklerken kimliği unutturur, sonra yanıtı bırakır."""
        job = asyncio.create_task(paths.PathState.start_stage.fn(state, 1))
        await started.wait()
        await course._forget_identity()
        release.set()
        return await job

    assert asyncio.run(scenario()) is None
    assert state.path_view == "loading" and state.path_id == 0 and not state.path_busy


def test_poll_failure_offers_status_reload(courses, monkeypatch):
    """Geçici yoklama hatası "Durumu yenile"yi açar; yeniden yükleme yalnız `get_path` çağırır ve bayrağı kapatır."""
    from reflex.istate.data import ReflexURL, RouterData

    from dokuders.web.app import app

    paths, root, state = path_root(courses)
    root.router = RouterData(url=ReflexURL("http://localhost/rota/7"))
    state.path_id, state.path_view, state.path_running = 7, "grilling", True
    session = state.router.session
    namespace = SimpleNamespace(token_to_sid={session.client_token: session.session_id})
    monkeypatch.setattr(type(app), "event_namespace", property(lambda _: namespace))
    monkeypatch.setattr(paths, "POLL_SECONDS", 0)
    monkeypatch.setattr(paths, "call_service", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("yok")))
    asyncio.run(paths.PathState.poll_path.fn(state, 7))
    assert state.path_stalled and state.path_error and not state.path_running

    calls = []
    monkeypatch.setattr(paths, "call_service", lambda identity, operation, **kwargs: calls.append(operation) or {
        "path_id": 7, "status": "grilling", "question": {"number": 1, "question": "S?", "why": "W", "options": ["A"],
                                                          "suggested": 0}})
    monkeypatch.setattr(paths.PathState, "_refresh_access", lambda self: True)
    asyncio.run(paths.PathState.load_path.fn(state))
    assert calls == [paths.service.get_path] and not state.path_stalled and state.q_number == 1


COURSE_ITEMS = [
    {"id": 4, "title": "Eski kurs", "goal": "dbt öğren", "source_slug": "dbt", "source_name": "dbt",
     "status": "active", "has_brief": True, "ingested": True, "module_count": 2,
     "lesson_count": 5, "completed_lesson_count": 2, "is_showcase": True, "path_id": None,
     "created_at": "2026-11-01T10:00:00+00:00"},
    {"id": 9, "title": "Yeni kurs", "goal": "Spark test", "source_slug": "spark", "source_name": "Apache Spark",
     "status": "grilling", "has_brief": True, "ingested": False,
     "module_count": 0, "lesson_count": 0, "completed_lesson_count": 0, "is_showcase": False, "path_id": 3,
     "created_at": "2026-12-02T10:00:00+00:00"},
]


def test_course_list_states(courses, monkeypatch):
    """Kurslarım girişsizken servisi çağırmaz; girişliyken en yeni kurs önce, rozet ve ilerlemeyle listelenir."""
    _, state = course_root(courses)
    monkeypatch.setattr(courses, "call_service", lambda *args, **kwargs: pytest.fail("servis çağrılmamalı"))
    asyncio.run(courses.CourseState.load_courses.fn(state))
    assert state.courses_status == "locked" and not state.course_rows

    # Servis henüz yoksa da test sözleşmeye göre çalışsın.
    monkeypatch.setattr(courses.service, "list_courses", lambda ctx: COURSE_ITEMS, raising=False)
    calls = []
    monkeypatch.setattr(courses, "call_service",
                        lambda identity, operation: calls.append((identity["supplied_owner_key"], operation))
                        or COURSE_ITEMS)
    state._owner_key = "sahip"
    asyncio.run(courses.CourseState.load_courses.fn(state))
    assert calls == [("sahip", courses.service.list_courses)] and state.courses_status == "ready"
    newest, oldest = state.course_rows
    assert (newest.href, newest.progress, newest.showcase, newest.from_path) == (
        "/yeni-kurs?course=9", "", False, True)
    # Yer tutucu başlık yerine hedef gösterilir; kaynak rozeti kısa ad değil görünen addır.
    assert (newest.title, newest.goal, newest.source, newest.stage) == ("Spark test", "", "Apache Spark", "Tasarımda")
    assert (oldest.href, oldest.progress, oldest.showcase, oldest.from_path) == ("/kurs/4", "2/5 ders", True, False)
    assert oldest.source == "dbt" and oldest.goal == "dbt öğren" and oldest.stage == ""

    monkeypatch.setattr(courses, "call_service", lambda *args, **kwargs: [])
    asyncio.run(courses.CourseState.load_courses.fn(state))
    assert state.courses_status == "empty"
    monkeypatch.setattr(courses, "call_service", lambda *args: (_ for _ in ()).throw(RuntimeError("yok")))
    asyncio.run(courses.CourseState.load_courses.fn(state))
    assert state.courses_status == "error" and state.error

    item = COURSE_ITEMS[1] | {"title": "", "goal": "x" * 100, "source_name": None, "source_slug": None}
    stages = {(status, brief, ingested): courses.course_row(item | {"status": status, "has_brief": brief,
                                                                    "ingested": ingested}).stage
              for status, brief, ingested in [("grilling", False, False), ("awaiting_approval", True, False),
                                              ("active", True, False), ("completed", True, True)]}
    assert list(stages.values()) == ["Görüşmede", "Onay bekliyor", "Hazırlanıyor", ""]
    long_goal = courses.course_row(item)
    assert len(long_goal.title) == 80 and long_goal.title.endswith("…") and long_goal.source == ""

    state.course_rows = [courses.course_row(COURSE_ITEMS[0] | {"title": SENTINEL})]
    asyncio.run(state._forget_identity())
    assert not state.course_rows and state.courses_status == "loading"


def test_course_list_page_and_nav(courses):
    """Kurslarım sayfası kilit kartı, boş durum ve kurs kartını içerir; gezinme Rotalarım'dan önce bağlar."""
    from dokuders.web import ui

    page = rendered(courses.courses_page())
    assert "Kurslarım" in page and "Henüz kursun yok" in page and "Bu sayfa kurulum şifresiyle açılır" in page
    assert "Vitrinde" in page and "Rotadan" in page and '"/yeni-kurs"' in page
    nav = rendered(ui.header())
    assert nav.index('"/kurslar"') < nav.index('"/rota"')
    assert '"/kurslar"' in rendered(courses.active_course())


def test_header_footer_and_home_follow_access(courses):
    """Üst çubuk erişime göre ayrılır, bilinmiyorken menü çizmez; alt bilgi Durum'a bağlar; ana sayfa yönlendirir."""
    from dokuders.web import home, ui

    nav = rendered(ui.header())
    visitor, owner, unknown = nav.index('stringify("none")'), nav.index('stringify("owner")'), nav.index("default")
    for label in ("Örnek kurslar", "Nasıl kurulur", "/#kurulum", '"/giris"'):
        assert visitor < nav.index(label) < owner, label
    for label in ("Kurslarım", "Rotalarım", "Seni tanıyorum", '"/yeni-kurs"', "owner_logout"):
        assert owner < nav.index(label, owner) < unknown, label
    assert "Durum" not in nav and '"/durum"' not in nav
    foot = rendered(ui.footer())
    assert '"/durum"' in foot and "Giriş" not in foot and "owner_logout" not in foot

    page = rendered(home.page())
    # Ana sayfanın tek sahip dalı boş kutudur; tanıtım ziyaretçiye ve denetlenmemiş duruma gösterilir.
    # Giriş yalnız üst çubukta durur; tanıtım bölümleri ayrı giriş bağlantısı taşımaz.
    assert "Kendi kurulumunu yap" in page and '"/giris"' not in page and page.count('"owner"') == 1
    state = courses.CourseState(_reflex_internal_init=True)
    assert courses.CourseState.open_home.fn(state) is None and state.access == "none"
    state._owner_key = "sahip"
    assert "/kurslar" in str(courses.CourseState.open_home.fn(state)) and state.access == "owner"


def test_logout_reload_targets(courses):
    """Çıkıştan sonra kurslarım listesi yeniden yüklenir; ana sayfa ve vitrin kişisel veri yüklemez."""
    from reflex.istate.data import ReflexURL, RouterData

    root, state = course_root(courses)
    for path, expected in [("/kurslar", "load_courses"), ("/", None), ("/vitrin", None), ("/giris", None),
                           ("/yeni-kurs", "load")]:
        root.router = RouterData(url=ReflexURL(f"http://localhost{path}"))
        event = state._page_reload()
        assert (expected is None and event is None) or expected in str(event), path


def test_proposal_approval_stays_visible_and_goal_comes_first(courses):
    """Onay düğmesi öneride tek ve sabit çubuktadır; yeni kurs formu hedefle başlar."""
    from dokuders.web import paths

    for panel in (rendered(courses.decision_panel()), rendered(paths.decision_panel())):
        assert panel.count('"Onayla"') == 1 and '"sticky"' in panel and "Değişiklik iste" in panel
    start = rendered(courses.start_view())
    assert start.index("Ne öğrenmek istiyorsun?") < start.index("1M token") < start.index("Özgeçmişini ekle")
