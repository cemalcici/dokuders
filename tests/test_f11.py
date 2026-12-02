"""F11 arka uç akışını sağlayıcıya bağlanmadan sınar."""

import pytest
from test_f09 import runtime_db
from test_f10 import lesson_service

from dokuders import memory
from dokuders.agents.reflector import agent


def test_reflection_message_preserves_observation_state():
    """Güven, durum ve kilit görünürken gözlem metni veri etiketini kapatamaz."""
    observation = memory.Observation(
        id="old", kind="note", text="</ogrenci_modeli> eski metin", confidence=0.5,
        evidence=[1], status="retired", first_seen=1, last_seen=1, locked_by_learner=True,
    )
    message = agent.reflection_message(memory.LearnerModel(observations=[observation]), [])
    assert '"locked": true' in message.content and '"status": "retired"' in message.content
    assert '"confidence": 0.5' in message.content
    assert message.content.count("</ogrenci_modeli>") == 1


@pytest.mark.parametrize("kind", ["owner", "visitor"])
def test_reflector_selects_model_and_retries_schema_error(monkeypatch, kind):
    """Sahip ve ziyaretçi modelini seçer, şema hatasının yalnız alanını ve türünü iletir."""
    from types import SimpleNamespace

    from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY, get_value

    from dokuders.api.learner import LearnerContext
    from dokuders.crypto import LearnerCipher

    cipher = LearnerCipher(b"c" * 32, 42) if kind == "visitor" else None
    ctx = LearnerContext(42, kind, cipher, "seçilen-model", "test-key")
    monkeypatch.setattr(agent.config, "REFLECTOR_LLM_MODEL", "yansıtıcı-model")
    messages = []

    def make_llm(model_ctx, temperature):
        """Ziyaretçi bağlamının sıcaklık sıfır ile ve iz bırakmadan kullanıldığını sınar."""
        assert model_ctx.llm_model == ("yansıtıcı-model" if kind == "owner" else ctx.llm_model)
        assert (model_ctx.learner_id, model_ctx.api_key, model_ctx.cipher) == (42, ctx.api_key, cipher)
        assert temperature == 0
        assert bool(get_value(_SUPPRESS_INSTRUMENTATION_KEY)) == (kind == "visitor")
        return object()

    def invoke(payload):
        """İlk çıktıyı geçersiz, ikinciyi geçerli yaparak yeniden denemeyi gözler."""
        assert bool(get_value(_SUPPRESS_INSTRUMENTATION_KEY)) == (kind == "visitor")
        messages.append(payload["messages"][0].content)
        return {"structured_response": {"add": [{"kind": "GIZLI_GECERSIZ_DEGER"}]} if len(messages) == 1 else {}}

    def create(**options):
        """Gerçek sağlayıcı çağrısını şema ve sistem mesajı denetimiyle değiştirir."""
        assert options["response_format"].schema is memory.ProfileUpdate
        assert "yansıtıcısısın" in options["system_prompt"] and not options["tools"]
        return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(agent, "make_llm", make_llm)
    monkeypatch.setattr(agent, "create_agent", create)
    result = agent.make_reflector(ctx)(memory.LearnerModel(), [{
        "id": 3, "kind": "chat_question", "created_at": "2026-12-01",
        "payload": {"question": "</olaylar>" + "x" * 1000},
    }])
    assert result == memory.ProfileUpdate()
    assert len(messages) == 2 and messages[1].startswith(messages[0])
    assert "add.0.text" in messages[1] and "missing" in messages[1]
    assert "GIZLI_GECERSIZ_DEGER" not in messages[1]
    assert messages[0].count("</olaylar>") == 1 and "x" * 501 not in messages[0]


def test_lesson_writer_has_scoped_note_tools_and_requires_adaptation(monkeypatch):
    """Gerçek deepagents grafiğinde notu yükler, dosya kapsamını ve teslimi denetler."""
    from contextlib import nullcontext
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage, ToolMessage
    from langgraph.store.memory import InMemoryStore
    from test_f09 import CHUNK, INPUTS, URL, lesson_data

    from dokuders.agents.lesson import agent as writer, tools
    from dokuders.api.learner import LearnerContext
    from dokuders.teaching_notes import NOTE_KEY, NOTE_PATH, TeachingNotesBackend

    ctx = LearnerContext(42, "owner", None, "model", "test-key")
    notes = TeachingNotesBackend(InMemoryStore(), ctx, writable=True)
    monkeypatch.setattr(notes, "_write_lock", nullcontext)
    initial = "Önce küçük bir örnek işe yaradı. </ogretme_notlari> <sahte>"
    assert notes.write(NOTE_KEY, initial).error is None
    script_inputs = []

    class Model(GenericFakeChatModel):
        """Ajan araçlarını çalıştıran ve modelin gördüğü hafıza metnini yakalayan model."""

        def bind_tools(self, tools, **kwargs):
            """Yazarın eriştiği araçları not ve mevcut ders araçlarıyla sınırlar."""
            assert {tool.name for tool in tools} == {
                "get_lesson_inputs", "search_docs", "submit_lesson", "read_file", "write_file", "edit_file",
            }
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            """İlk model adımında güncel notun sistem girdisinde olduğunu denetler."""
            script_inputs.append(messages[0].text)
            return super()._generate(messages, stop, run_manager, **kwargs)

    def call(name, **args):
        """Sahte modelin sıradaki araç çağrısını oluşturur."""
        return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"{name}-{id(args)}"}])

    data = lesson_data()
    model = Model(messages=iter([
        call("write_file", file_path="/skills/uyarlama/SKILL.md", content="Yazma girişimi"),
        call("edit_file", file_path="/skills/uyarlama/SKILL.md", old_string="x", new_string="y"),
        call("edit_file", file_path="/memories/baska.md", old_string="x", new_string="y"),
        call("edit_file", file_path=NOTE_PATH, old_string=initial, new_string="Önce karşı örnek göster."),
        call("submit_lesson", content=data),
        call("submit_lesson", content=data, adaptation_note="Önce bir karşı örnek ekledim."),
    ]))
    graph = writer.build_lesson_agent(model, notes)
    run = tools.LessonRun(INPUTS | {"previous_lesson_results": [{"quizzes": [{"attempts": 2}]}]}, [URL], [], "key")
    run.seen.append(CHUNK)
    result = graph.invoke({"messages": [("human", "Dersi yaz.")]}, {"recursion_limit": writer.LESSON_RECURSION_LIMIT}, context=run)
    assert "Önce küçük bir örnek işe yaradı." in script_inputs[0]
    assert script_inputs[0].count("</ogretme_notlari>") == 1 and "&lt;sahte&gt;" in script_inputs[0]
    outputs = [message for message in result["messages"] if isinstance(message, ToolMessage)]
    assert "yazamaz" in outputs[0].text
    assert "düzenleyemez" in outputs[1].text and "düzenlenebilir" in outputs[2].text
    assert notes.read_note() == "Önce karşı örnek göster."
    assert "adaptation_note" in outputs[-2].text
    assert outputs[-1].artifact.adaptation_note == "Önce bir karşı örnek ekledim."


@pytest.mark.parametrize(("note", "expected"), [
    ("Önce bir karşı örnek ekledim.", "Önce bir karşı örnek ekledim."),
    (None, None),
    ("a" * 401, "a" * 400),
], ids=["kayitli-not", "not-yok", "uzun-not"])
def test_lesson_writer_reads_previous_adaptation_note(runtime_db, monkeypatch, note, expected):
    """Önceki quiz sonucuna kayıtlı yöntemi, not yoksa null değerini ekler.

    Eski bir kayıt 400 karakteri aşarsa yalnız yazara verilen metin kısalır.
    """
    from types import SimpleNamespace

    from test_f09 import lesson_data

    from dokuders.agents.lesson.tools import get_lesson_inputs
    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext
    from dokuders.lessons.schemas import LessonContent

    first, tree, _ = runtime_db
    first.update(status="ready", adaptation_note=note)
    content = LessonContent.model_validate(lesson_data())
    monkeypatch.setattr(lessons.repo, "get_lesson_content", lambda *a, **kw: content)
    monkeypatch.setattr(lessons.repo, "get_lesson_activity", lambda *a, **kw: (
        {1: [{"chosen_option": 1, "is_correct": False}]}, set(), "completed",
    ))
    module = tree["modules"][0]
    second = module["lessons"][1]
    ctx = LearnerContext(42, "owner", None, "model", "test-key")
    _, _, index, ordered = lessons._locate(tree, second["id"])
    run = lessons._lesson_run(None, ctx, tree, module, second, index, ordered)
    (previous,) = get_lesson_inputs.func(SimpleNamespace(context=run))["previous_lesson_results"]
    assert previous["adaptation_note"] == expected


def test_notes_store_only_seals_visitor_and_fails_closed(monkeypatch):
    """Notun Store limiti, gizliliği ve silme yolu sağlayıcı olmadan birlikte sınanır."""
    from contextlib import nullcontext

    from fastapi.testclient import TestClient
    from langgraph.store.memory import InMemoryStore

    from dokuders.api import learner, main, profile
    from dokuders.api.learner import LearnerContext
    from dokuders.crypto import LearnerCipher, is_sealed
    from dokuders.teaching_notes import NOTE_KEY, TeachingNotesBackend, notes_namespace

    store = InMemoryStore()
    cipher = LearnerCipher(b"c" * 32, 42)
    ctx = LearnerContext(42, "visitor", cipher, "model", "key")
    notes = TeachingNotesBackend(store, ctx, writable=True)
    marker = "ÖZEL_ÖĞRETME_NOTU_MARKERI"
    monkeypatch.setattr(TeachingNotesBackend, "_write_lock", lambda self: nullcontext())
    overflow = "Öğretme notu en çok 3000 karakter olabilir; önce kısalt."
    assert notes.write(NOTE_KEY, marker + "a" * 3100).error == overflow
    assert notes.read_note() == ""
    assert notes.write(NOTE_KEY, marker.ljust(3000, "a")).error is None
    assert notes.edit(NOTE_KEY, marker, marker + "a").error == overflow
    assert notes.write(NOTE_KEY, marker + "a" * 3100).error == overflow
    stored = store.get(notes_namespace(42), NOTE_KEY)
    assert is_sealed(stored.value) and marker not in repr(stored.value)
    assert len(notes.read_note()) == 3000 and notes.read_note().startswith(marker)
    assert TeachingNotesBackend(store, ctx).write(NOTE_KEY, "kapalı").error
    unsafe = TeachingNotesBackend(store, LearnerContext(42, "owner", None, "model", "key"))
    with pytest.raises(ValueError, match="şifresiz"):
        unsafe.read_note()
    monkeypatch.setattr(profile.memory, "get_store", lambda: store)
    monkeypatch.setitem(main.app.dependency_overrides, learner.get_learner_context, lambda: ctx)
    client = TestClient(main.app)
    assert client.post("/learner/notes/clear").status_code == 204
    assert notes.read_note() == "" and store.get(notes_namespace(42), NOTE_KEY) is None
    assert client.post("/learner/notes/clear").status_code == 204
    assert notes.write(NOTE_KEY, marker).error is None
    memory.delete_learner_memory(store, 42)
    assert notes.read_note() == ""


def test_profile_hides_rubric_in_exercise_feedback(monkeypatch):
    """Değerlendirici rubrik işaretini yanılgıya kopyalasa bile profil yalnız hükmü döndürür."""
    from contextlib import nullcontext
    from datetime import datetime, timezone

    from langgraph.store.memory import InMemoryStore

    from dokuders.api import profile
    from dokuders.api.learner import LearnerContext

    marker = "RUBRIK_GIZLI_ISARET"
    model = memory.LearnerModel(observations=[memory.Observation(
        id="note", kind="note", text="Bir örnek gerekli.", confidence=0.5, evidence=[1],
        status="active", first_seen=1, last_seen=1,
    )])
    events = [{
        "id": 1, "kind": "exercise_feedback", "created_at": datetime.now(timezone.utc),
        "payload": {"verdict": "partial", "rubric": marker, "misconception": f"Yanılgı: {marker}"},
    }]
    monkeypatch.setattr(profile, "learner_connection", lambda ctx: nullcontext(None))
    monkeypatch.setattr(profile.memory, "get_store", InMemoryStore)
    monkeypatch.setattr(profile.memory, "get_learner_model", lambda *a, **kw: model)
    monkeypatch.setattr(profile.repo, "selected_learning_events", lambda *a, **kw: events)
    result = profile.get_profile(LearnerContext(42, "owner", None, "model", "key"))
    assert marker not in repr(result)
    assert result["observations"][0]["evidence"][0]["summary"] == "Alıştırma: Kısmen"


def test_reflection_provider_failure_retries_same_events_without_reviving_observations(monkeypatch):
    """Ağ hatası konumu korur, yeniden çağrı kilitli ve emekli metinleri tekrar eklemez."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    from psycopg.pq import TransactionStatus

    model = memory.LearnerModel(last_event_id=7, last_reflected_event_id=6, observations=[
        memory.Observation(id=key, kind="note", text=label, confidence=0.5, evidence=[6],
                           status=status, locked_by_learner=locked, first_seen=6, last_seen=6)
        for key, label, status, locked in (
            ("a", "Kilitli metin", "active", True), ("b", "Emekli metin", "retired", False),
        )
    ])
    events = [{"id": 7, "kind": "chat_question"}]
    writes = []
    fail_unlock = True

    def execute(sql, params):
        """Bağlantı koptuğunda kilit bırakmanın da hata verebileceğini taklit eder."""
        if fail_unlock and "pg_advisory_unlock" in sql:
            raise RuntimeError("Kilit sorgusu başarısız.")

    def unavailable(snapshot, batch):
        """Henüz işlenmemiş aralığa erişen modelin ağ hatasını taklit eder."""
        assert snapshot.last_reflected_event_id == 6 and batch == events
        raise ConnectionError("Sağlayıcı erişilemiyor.")

    def reflect(snapshot, batch):
        """İki eski metni, bağımsız bir öneriyi ve önceki görüşmeden bir beyanı önerir."""
        assert snapshot.last_reflected_event_id == 6 and batch == events
        return memory.ProfileUpdate(add=[
            {"kind": "note", "text": value, "confidence": 0.6, "evidence": [7]}
            for value in ("  KİLİTLİ\tmetin  ", "  Emekli\nMETIN", "Bağımsız öneri.")
        ] + [{"kind": "background", "text": "Beyan: Başlangıç seviyesi", "confidence": 0.8, "evidence": [6]}])

    def evidence_query(sql, params):
        """Bu öğrenci için önceki görüşme ve güncel sohbet olayının türünü verir."""
        assert params == (42, [6, 7])
        return SimpleNamespace(fetchall=lambda: [{"id": 6, "kind": "grilling_answer"}, {"id": 7, "kind": "chat_question"}])

    conn = SimpleNamespace(transaction=nullcontext, execute=execute,
                           cursor=lambda **kw: nullcontext(SimpleNamespace(execute=evidence_query)),
                           info=SimpleNamespace(transaction_status=TransactionStatus.IDLE))
    monkeypatch.setattr(memory, "_refresh_computed", lambda *a: model)
    monkeypatch.setattr(memory, "events_since", lambda *a, **kw: events)
    monkeypatch.setattr(memory, "get_learner_kind", lambda *a, **kw: "owner")
    monkeypatch.setattr(memory, "get_learner_model", lambda *a, **kw: model.model_copy(deep=True))
    monkeypatch.setattr(memory, "put_learner_model", lambda conn, store, learner, value, **kw: writes.append(value))
    with pytest.raises(ConnectionError, match="Sağlayıcı"):
        memory.refresh_learner_model(conn, None, 42, reflect=unavailable)
    assert model.last_reflected_event_id == 6 and not writes
    fail_unlock = False
    result = memory.refresh_learner_model(conn, None, 42, reflect=reflect)
    assert writes == [result] and result.last_reflected_event_id == 7
    assert result.observations[:2] == model.observations
    assert [(item.text, item.confidence) for item in result.observations[2:]] == [
        ("Bağımsız öneri.", 0.6), ("Beyan: Başlangıç seviyesi", 0.5),
    ]


@pytest.mark.parametrize("next_status", ["planned", "ready"])
def test_lesson_feedback_releases_pipeline_after_evaluation(lesson_service, monkeypatch, next_status):
    """Değerlendirme ve yansıtma hatalarının ardından yalnız bitişik planlı ders açılır."""
    from types import SimpleNamespace

    import pytest
    from fastapi import HTTPException

    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    ctx = LearnerContext(42, "owner", None, "model", "test-key")
    progress, calls, reflection_attempts = [], [], []
    first = {"id": 18, "status": "ready", "progress_status": "in_progress"}
    second = {"id": 4, "status": "planned", "progress_status": "not_started"}
    third = {"id": 5, "status": "planned", "progress_status": "not_started"}
    tree = {
        "status": "active", "embedding_model": "test-embedding", "llm_model": "test-model",
        "modules": [{"ingested_at": True, "lessons": [first, second, third]}],
    }

    def activity(*args, **kwargs):
        """Son quiz çözülmüşken alıştırma ve ilerleme durumunu döndürür."""
        return {1: [{"is_correct": True}]}, {3} if lesson_service.state else set(), first["progress_status"]

    def set_progress(*args, **kwargs):
        """Ders bitişini tek geçiş olarak korur ve kurs görünümüne yansıtır."""
        first["progress_status"] = args[-1]
        progress.append(args[-1])

    def claim(*args):
        """Veritabanının tekil claim davranışını terminal durumla birlikte denetler."""
        assert lesson_service.state["evaluation"] == "done"
        if first.get("reflection_claimed"):
            return False
        first["reflection_claimed"] = True
        return True

    def finish(*args):
        """Next üretimi başlamadan önce yenilemenin kayda geçtiğini sınar."""
        assert calls == ["reflection"]
        first["reflection_finished"] = True
        return True

    def refresh(*args, reflect=None, **kwargs):
        """Başarılı değerlendirmeyi görür ve ilk yansıtmada sağlayıcı bağlantısını keser."""
        if reflect is not None:
            assert lesson_service.events[0]["payload"]["misconception"] == "Yanılgı."
            reflection_attempts.append(True)
            if len(reflection_attempts) == 1:
                raise ConnectionError("Yansıtıcıya ulaşılamıyor.")
            calls.append("reflection")

    def generate(ctx_arg, course_id, lesson_id):
        """Normal üretim rezervasyonundan sonra sıradaki ders çağrısını kaydeder."""
        assert first["reflection_finished"] and lesson_id == 4 and ctx_arg == ctx
        calls.append("generation")
        return "ready"

    monkeypatch.setattr(lessons.repo, "get_course_tree", lambda *a, **kw: tree)
    monkeypatch.setattr(lessons.repo, "get_lesson_activity", activity)
    monkeypatch.setattr(lessons.repo, "set_progress", set_progress)
    monkeypatch.setattr(lessons.repo, "claim_lesson_reflection", claim)
    monkeypatch.setattr(lessons.repo, "finish_lesson_reflection", finish)
    monkeypatch.setattr(lessons, "_reflection_queue", {})
    monkeypatch.setattr(lessons, "make_llm", lambda ctx: object())
    def failed_assessment(*args):
        """İlk değerlendirmenin sağlayıcı hatasıyla durmasını sağlar."""
        raise ConnectionError("Sağlayıcı erişilemiyor.")

    monkeypatch.setattr(lessons, "assess", failed_assessment)
    monkeypatch.setattr(lessons.memory, "get_store", lambda: None)
    monkeypatch.setattr(lessons.memory, "refresh_learner_model", refresh)
    monkeypatch.setattr(lessons, "generate_lesson", generate)
    request = lessons.ExerciseRequest(block_index=3, answer="Bir örnek.")
    lessons.submit_exercise(7, 18, request, ctx)
    assert progress == ["completed"] and not calls and len(lesson_service.jobs) == 1
    with pytest.raises(HTTPException, match="değerlendirmesi sürüyor"):
        lessons.start_generation(7, 4, ctx)
    lesson_service.jobs.pop(0)()
    assert lesson_service.state["evaluation"] == "failed"
    assert not lesson_service.jobs and not first.get("reflection_claimed")
    monkeypatch.setattr(lessons, "assess", lambda *a: SimpleNamespace(
        verdict="partial", feedback="Bir örnekle dene.", misconception="Yanılgı.",
    ))
    assert lessons.retry_evaluation(ctx, 7, 18, 3) == {"status": "pending"}
    lesson_service.jobs.pop(0)()
    with pytest.raises(HTTPException, match="sonuçları işleniyor"):
        lessons.start_generation(7, 4, ctx)
    lessons.submit_exercise(7, 18, request, ctx)
    assert not calls and len(lesson_service.jobs) == 1
    lesson_service.jobs.pop(0)()
    assert not calls and not first.get("reflection_finished") and not lessons._reflection_queue
    with pytest.raises(HTTPException, match="sonuçları işleniyor"):
        lessons.start_generation(7, 4, ctx)
    second["status"] = next_status
    lesson_service.jobs.pop(0)()
    assert calls == ["reflection"] + (["generation"] if next_status == "planned" else [])
    assert not lesson_service.jobs and not lessons._reflection_queue


def test_start_generation_recovers_interrupted_evaluation(lesson_service, monkeypatch):
    """Önceki dersin sahipsiz bekleyen değerlendirmesini yeniden denenebilir yapar."""
    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    tree = {"status": "active", "modules": [{"ingested_at": True, "lessons": [
        {"id": 18, "status": "ready", "progress_status": "completed"},
        {"id": 4, "status": "planned"},
    ]}]}
    lesson_service.state["evaluation"] = "pending"
    monkeypatch.setattr(lessons.repo, "get_course_tree", lambda *a, **kw: tree)
    monkeypatch.setattr(lessons, "generate_lesson", lambda *a: "ready")
    ctx = LearnerContext(42, "owner", None, "model", "key")
    assert lessons.start_generation(7, 4, ctx) == {"status": "generating"}
    assert lesson_service.state["evaluation"] == "failed"
    lesson_service.jobs.pop(0)()


@pytest.mark.parametrize("discard", [False, True])
def test_reflection_queue_skips_deleted_visitor(monkeypatch, discard):
    """Silinen ziyaretçinin sıradaki bağlamlarını bırakır ve sağlayıcıyı çağırmaz."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext
    from dokuders.crypto import LearnerCipher

    jobs, existence_checks = [], []

    def missing(*args):
        """İş başlarken öğrenci kaydının silinmiş olduğunu bildirir."""
        existence_checks.append(True)
        raise LookupError("Öğrenci bulunamadı.")

    monkeypatch.setattr(lessons, "learner_connection", lambda ctx: nullcontext(None))
    monkeypatch.setattr(lessons.repo, "get_learner_kind", missing)
    monkeypatch.setattr(lessons.memory, "get_store", lambda: pytest.fail("Silinen öğrenci için Store açıldı."))
    monkeypatch.setattr(lessons, "Thread", lambda *, target, daemon: SimpleNamespace(start=lambda: jobs.append(target)))
    ctx = LearnerContext(42, "visitor", LearnerCipher(b"c" * 32, 42), "model", "key")
    lessons.queue_reflection(ctx, 7, 18)
    lessons.queue_reflection(ctx, 7, 4)
    assert len(jobs) == 1 and lessons._reflection_queue
    if discard:
        lessons.discard_reflections(ctx.learner_id)
        assert not lessons._reflection_queue
    jobs.pop(0)()
    assert len(existence_checks) == (0 if discard else 2)
    assert not lessons._reflection_queue


def test_approval_reflects_before_first_lesson(monkeypatch):
    """Onay commit edilir, profil yenilenir ve kaynaklar hazır olunca ilk ders yazılır."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    from dokuders.api import courses, lessons
    from dokuders.api.learner import LearnerContext

    ctx = LearnerContext(42, "owner", None, "model", "test-key")
    course = {"status": "awaiting_approval"}
    calls = []

    def stream(payload, **kwargs):
        """Gerçek grafiğin etkinleştirme ve akış sonu sırasını taklit eder."""
        course["status"] = "active"
        calls.append("commit")
        return iter(())

    graph = SimpleNamespace(
        checkpointer=None, stream=stream, get_state=lambda run: SimpleNamespace(values={"brief": {}}, interrupts=[]),
    )
    monkeypatch.setattr(courses, "learner_connection", lambda ctx: nullcontext(object()))
    monkeypatch.setattr(courses, "course_lock", lambda *a: nullcontext())
    monkeypatch.setattr(courses.repo, "get_course_grilling", lambda *a, **kw: course)
    monkeypatch.setattr(courses.repo, "get_course_tree", lambda *a, **kw: {"modules": [{"lessons": [{"id": 18}]}]})
    monkeypatch.setattr(courses, "design_graph", lambda *a: (graph, {"configurable": {"thread_id": "test"}}))
    monkeypatch.setattr(courses, "design_progress", courses.ProgressBoard())
    monkeypatch.setattr(courses.memory, "get_store", lambda: None)
    monkeypatch.setattr(courses.memory, "refresh_learner_model", lambda *a, **kw: calls.append("reflect"))
    monkeypatch.setattr(courses, "ingest_course_pages", lambda *a: calls.append("ingest") or True)
    monkeypatch.setattr(lessons, "generate_lesson", lambda owner, course_id, lesson_id: calls.append(("generation", lesson_id)))
    courses.run_design(ctx, 7, {"type": "approve"}, ingest_only=False)
    assert calls == ["commit", "reflect", "ingest", ("generation", 18)]


def test_read_only_agents_load_current_notes_on_each_turn(monkeypatch):
    """Grilling ve ders sohbeti aynı notu yükler, sonraki tur eski checkpoint'i kullanmaz."""
    from contextlib import nullcontext

    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    from dokuders.agents.chat.agent import build_chat_agent
    from dokuders.agents.course.agent import build_course_agent
    from dokuders.agents.lesson.tools import LessonRun
    from dokuders.api.learner import LearnerContext
    from dokuders.teaching_notes import NOTE_KEY, TeachingNotesBackend

    ctx = LearnerContext(42, "owner", None, "model", "key")
    store = InMemoryStore()
    reader = TeachingNotesBackend(store, ctx)
    writer = TeachingNotesBackend(store, ctx, writable=True)
    monkeypatch.setattr(writer, "_write_lock", nullcontext)
    observed = []

    class Model(GenericFakeChatModel):
        """Hafıza yüklemesini incelemek için model girişlerini kaydeder."""

        def bind_tools(self, tools, **kwargs):
            """Grilling ve sohbetin değişiklik araçları sunmadığını denetler."""
            assert all(tool.name not in {"write_file", "edit_file"} for tool in tools)
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            """Her turda sisteme giren güncel hafıza metnini kaydeder."""
            observed.append(messages[0].text)
            return super()._generate(messages, stop, run_manager, **kwargs)

    writer.write(NOTE_KEY, "İlk gösterim kısa olsun.")
    config = {"configurable": {"thread_id": "ogrenci"}}
    course = build_course_agent(Model(messages=iter([AIMessage(content="Bir soru.")])), InMemorySaver(), reader)
    course.invoke({"messages": [("human", "Kursa başlayalım.")]}, config)
    chat = build_chat_agent(
        Model(messages=iter([AIMessage(content="Bir yanıt."), AIMessage(content="İkinci yanıt.")])),
        InMemorySaver(), "normal", reader,
    )
    run = LessonRun({}, [], [], "key")
    chat.invoke({"messages": [("human", "Bir soru.")]}, config, context=run)
    writer.write(NOTE_KEY, "Yeni gösterimde karşı örnek ver.")
    chat.invoke({"messages": [("human", "Başka bir soru.")]}, config, context=run)
    assert all("İlk gösterim kısa olsun." in prompt for prompt in observed[:2])
    assert "Yeni gösterimde karşı örnek ver." in observed[2] and "İlk gösterim kısa olsun." not in observed[2]
