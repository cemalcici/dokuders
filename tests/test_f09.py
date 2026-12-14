"""Ders üretimi ve öğrenci etkileşimlerini çevrimdışı sınar."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from dokuders.lessons.schemas import LessonContent
from dokuders.rag.search import Hit

URL = "https://docs.example.org/current"
EARLIER = "https://docs.example.org/earlier"
SOURCE = {"url": URL, "heading": "Fixture"}
CHUNK = {**SOURCE, "text": "```python\nx1 = 1\nx2 = 2\nx3 = 3\nx4 = 4\nx5 = 5\n```"}
INPUTS = {"glossary": [{"term": "Fixture"}], "module": {"pages": [{"url": URL}]}}
OPTION = {"text": "Bir seçim", "explanation": "Bu seçenek başlangıç verisini kullanır."}


def lesson_data():
    """Dört blok türünü ve geçerli kaynaklarını hazırlar."""
    return deepcopy({
        "title": "Fixture", "summary": "Başlangıç verisi",
        "blocks": [
            {"type": "explanation", "markdown": "Test verisini hazırla.", "sources": [SOURCE]},
            {"type": "quiz", "question": "Nasıl?", "options": [OPTION, OPTION | {"text": "İkinci"}, OPTION | {"text": "Üçüncü"}],
             "correct_option": 0, "concepts": ["fixture"], "sources": [SOURCE]},
            {"type": "code", "language": "python", "code": "x1 = 1\nx2 = 2\nx3 = 3\nx4 = 4\nx6 = 6",
             "predict_prompt": "Ne olur?", "explanation": "Sonuç saklanır.", "concepts": ["Fixture"], "sources": [SOURCE]},
            {"type": "exercise", "prompt": "Bir örnek yaz.", "rubric": "- Veriyi hazırla.\n- Testte kullan.",
             "concepts": ["Fixture"], "sources": [SOURCE]},
        ],
    })


@pytest.mark.parametrize(("rule", "message"), [
    (1, "kaynak"), (2, "kod"), (3, "%80"), (4, "sözlüğ"),
    (5, "seçenek"), (6, "rubrik"), (7, "600"), (8, "3. blok için yalnız kurs sözlüğ"),
])
def test_submit_validation(rule, message):
    """Her kurala uyan dersi kabul eder ve kural tek başına bozulunca düzeltme ister."""
    from dokuders.agents.lesson.tools import LessonRun, submit_lesson

    data = lesson_data()
    run = LessonRun(INPUTS, [URL], [EARLIER], "key")
    run.seen.extend([CHUNK, {**CHUNK, "url": EARLIER, "heading": "Diğer", "text": "x1 = 1"}])
    runtime = SimpleNamespace(context=run, tool_call_id="submit")
    assert submit_lesson.func(LessonContent.model_validate(data), runtime).content == "ok"
    blocks = data["blocks"]
    if rule == 1:
        blocks[0]["sources"] = [SOURCE | {"heading": "Görülmedi"}]
    elif rule == 2:
        blocks.pop(2)
    elif rule == 3:
        blocks[2]["sources"] = [{"url": EARLIER, "heading": "Diğer"}]
    elif rule == 4:
        blocks[1]["concepts"] = ["Bilinmiyor"]
    elif rule == 8:
        blocks[2]["concepts"] = ["Bilinmiyor"]
    elif rule == 5:
        blocks[1]["options"].pop()
    elif rule == 6:
        blocks[-1]["rubric"] = "- Tek madde"
    else:
        blocks[0]["markdown"] = "sözcük " * 601
    assert message in submit_lesson.func(LessonContent.model_validate(data), runtime).lower()


@pytest.mark.parametrize(("code", "heading", "accepted"), [
    ("```\n~~~", "Fixture", False),
    ("}", "Fixture", False),
    ("x1 = 1\n[{}];\na = 1", "Fixture", False),
    ("x1 = 1\nx2 = 2", "Diğer", False),
    ("x1 = 1\nx2 = 2", "Fixture", True),
])
def test_code_needs_meaningful_lines_under_cited_heading(code, heading, accepted):
    """Yalnız anlamlı satırları ve bloğun kendi başlıklarını kanıt kabul eder."""
    from dokuders.agents.lesson.tools import LessonRun, submit_lesson

    data = lesson_data()
    data["blocks"][2].update(code=code, sources=[SOURCE | {"heading": heading}])
    run = LessonRun(INPUTS, [URL], [], "key")
    run.seen.extend([CHUNK | {"text": CHUNK["text"] + "\n~~~\n}\n[{}];\na = 1"}, {
        "url": URL, "heading": "Diğer", "text": "Başka bir bölüm.",
    }])
    result = submit_lesson.func(LessonContent.model_validate(data), SimpleNamespace(context=run, tool_call_id="submit"))
    assert (getattr(result, "content", None) == "ok") is accepted


def test_empty_glossary_allows_lesson_submission():
    """Eski boş sözlükle quiz ve alıştırma teslim edilebilir."""
    from dokuders.agents.lesson.tools import LessonRun, submit_lesson

    run = LessonRun(INPUTS | {"glossary": []}, [URL], [], "key")
    run.seen.append(CHUNK)
    assert submit_lesson.func(
        LessonContent.model_validate(lesson_data()), SimpleNamespace(context=run, tool_call_id="submit"),
    ).content == "ok"


def test_search_filters_before_ranking(monkeypatch):
    """Önce geçerli modülü, sonra kalan sayı için eski modülleri sorgular."""
    from langchain_core.documents import Document

    from dokuders.agents.lesson import tools

    filters = []

    def similarity(vector, k, *, filter):
        """PGVector filtresini alıp istenen kapsamdan tek sonuç döndürür."""
        assert vector == [1.0]
        filters.append((k, filter))
        url = filter["url"]["$in"][0]
        return [(Document(page_content=CHUNK["text"] if url == URL else url,
                          metadata={"url": url, "heading": "", "chunk_index": 0}), 0.2)]

    monkeypatch.setattr(tools, "get_vectorstore", lambda model, collection, *, api_key: SimpleNamespace(
        similarity_search_with_score_by_vector=similarity,
        embeddings=SimpleNamespace(
            embed_query=lambda query: [1.0] if api_key == "key" else pytest.fail("Öğrenci anahtarı kullanılmadı"),
        ),
    ))
    run = tools.LessonRun(INPUTS, [URL], [EARLIER, URL], "key")
    result = tools.search_docs.func("fixture", SimpleNamespace(context=run), 2)
    assert [row["url"] for row in result] == [URL, EARLIER]
    assert [row["has_code"] for row in result] == [True, False]
    assert result == run.seen
    assert filters == [(50, {"url": {"$in": [URL]}}), (50, {"url": {"$in": [EARLIER]}})]


def test_search_adds_matching_headings(monkeypatch):
    """Başlığı sorguyla eşleşen bölüm vektör sırasında geride kalsa da sonuçlara girer."""
    from dokuders.agents.lesson import tools

    titles = ["Testing PySpark", "Option 1: Using Only Built-in Functions", "Option 2: Using Unit Test",
              "Putting It All Together!", "Build an Application", "Option 3: Using Pytest"]
    pool = [Hit(str(i), URL, f"Guide > {title}", i, title, 0.2 + i / 25, i + 1) for i, title in enumerate(titles)]
    monkeypatch.setattr(tools, "get_vectorstore", lambda *a, **kw: SimpleNamespace(
        embeddings=SimpleNamespace(embed_query=lambda q: [1.0]),
    ))
    monkeypatch.setattr(tools, "vector_search", lambda *a, **kw: pool)

    def search(query):
        """Geçerli modülde ilk iki parçayı ister."""
        return tools.search_approved_pages(tools.LessonRun(INPUTS, [URL], [EARLIER], "key"), query, 2)

    hits = search("Using Pytest fixture")
    assert [hit.heading.split(" > ")[1] for hit in hits] == [titles[0], titles[1], titles[5]]
    assert [hit.heading_match for hit in hits] == [False, False, True]
    # Birden çok başlıkta geçen sözcük ayırt etmez, çok uzaktaki bölüm eklenmez.
    assert len(search("using option")) == 2
    pool[5] = Hit("5", URL, f"Guide > {titles[5]}", 5, "", 0.6, 6)
    assert len(search("Using Pytest fixture")) == 2


def test_lesson_graph_retries_and_stops(monkeypatch):
    """Hatalı teslimi düzeltir ve kabulden sonra model çağrısını bitirir."""
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage, ToolMessage

    from dokuders.agents.lesson import agent, tools
    from dokuders.api.lessons import _LessonStepCounter

    class Model(GenericFakeChatModel):
        """Grafiğe sıralı araç çağrıları verir."""
        def bind_tools(self, tools, **kwargs):
            """Modelin eriştiği araçların tam listesini denetler."""
            assert {tool.name for tool in tools} == {"get_lesson_inputs", "search_docs", "submit_lesson", "read_file"}
            return self

    def call(name, **args):
        """Sahte modelin araç çağrısını kurar."""
        return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": name}])

    valid = lesson_data()
    invalid = deepcopy(valid)
    invalid["blocks"][1]["options"].pop()
    monkeypatch.setattr(agent, "LESSON_SYSTEM_PROMPT", "Ders yaz.")
    monkeypatch.setattr(tools, "get_vectorstore", lambda *a, **kw: SimpleNamespace(
        embeddings=SimpleNamespace(embed_query=lambda q: [1.0]),
    ))
    monkeypatch.setattr(tools, "vector_search", lambda *a, **kw: [Hit("chunk", CHUNK["url"], CHUNK["heading"], 0, CHUNK["text"], 0.2, 1)])
    model = Model(messages=iter([
        call("get_lesson_inputs"), call("search_docs", query="fixture"),
        call("submit_lesson", content=invalid), call("submit_lesson", content=valid),
    ]))
    graph = agent.build_lesson_agent(model)
    counter = _LessonStepCounter()
    result = graph.invoke(
        {"messages": [("human", "Dersi yaz.")]},
        {"recursion_limit": agent.LESSON_RECURSION_LIMIT, "callbacks": [counter]},
        context=tools.LessonRun(INPUTS, [URL], [], "key"),
    )
    assert 4 < counter.steps < agent.LESSON_RECURSION_LIMIT
    submissions = [m for m in result["messages"] if isinstance(m, ToolMessage) and m.name == "submit_lesson"]
    assert "3–4" in submissions[0].content
    assert submissions[1].content == "ok"
    assert submissions[1].artifact == tools.LessonSubmission(LessonContent.model_validate(valid), None)


@pytest.fixture
def runtime_db(monkeypatch):
    """Sıralı müfredatı ve dersin kalıcı durumunu ağ bağlantısı olmadan taklit eder."""
    from contextlib import nullcontext

    from langgraph.store.memory import InMemoryStore

    from dokuders.api import lessons

    lesson = {
        "id": 18, "title": "Fixture", "objective": "Veri hazırla", "position": 1,
        "status": "planned", "generation_error": None, "progress_status": "not_started",
    }
    tree = {
        "title": "Testler", "goal": "Test yaz", "level": "orta", "brief": {"level_basis": "asked"},
        "embedding_model": "üretim-embedding", "llm_model": "kayıtlı-model", "status": "active", "is_showcase": False,
        "scope_report": {"covered": [{"pages": [SOURCE | {"title": "Test verisi"}]}]},
        "modules": [
            {"id": 2, "position": 1, "title": "Test verisi", "summary": "Kurulum", "page_urls": [URL],
             "ingested_at": "now", "lessons": [lesson, lesson | {"id": 4, "title": "Sonraki", "position": 2}]},
        ],
        "glossary": [{"term": "Fixture", "explanation": "Başlangıç verisi.", "source_url": URL}],
    }
    transitions = []
    conn = object()

    def claim(*args, **kwargs):
        """Üretim ayrılırken kalıcı durumun önce yazıldığını taklit eder."""
        assert lesson["status"] in {"planned", "failed"}
        lesson["status"] = "generating"
        transitions.append("generating")
        return True

    def save(conn, learner_id, lesson_id, content, *, adaptation_note):
        """Başarılı ajan çalışmasından doğrulanmış şemayı bekler."""
        assert lesson["status"] == "generating" and isinstance(content, LessonContent)
        lesson["status"] = "ready"
        transitions.append("ready")

    def fail(conn, learner_id, lesson_id, status, *, error):
        """Başarısız çalışmadan yalnız ekrana uygun hata metnini alır."""
        assert lesson["status"] == "generating"
        lesson.update(status=status, generation_error=error)
        transitions.append(status)

    monkeypatch.setattr(lessons, "learner_connection", lambda ctx: nullcontext(conn))
    monkeypatch.setattr(lessons.repo, "get_course_tree", lambda *a, **kw: tree)
    monkeypatch.setattr(lessons.repo, "claim_lesson_generation", claim)
    monkeypatch.setattr(lessons.repo, "save_lesson_content", save)
    monkeypatch.setattr(lessons.repo, "set_lesson_status", fail)
    monkeypatch.setattr(lessons.memory, "get_store", InMemoryStore)
    monkeypatch.setattr(lessons.memory, "get_learner_model", lambda *a, **kw: lessons.memory.LearnerModel())
    monkeypatch.setattr(lessons, "lesson_progress", lessons.ProgressBoard())
    monkeypatch.setattr(lessons, "_design_workers", set())
    return lesson, tree, transitions


def test_generation_and_owner_tracing(runtime_db, monkeypatch):
    """Gerçek ders grafiği Phoenix etkinse sahibin izlerini üretir."""
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from openinference.instrumentation.langchain import LangChainInstrumentor
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from dokuders.agents.lesson import agent, tools
    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    class Model(GenericFakeChatModel):
        """Ders ajanına kaynak araması ve teslim çağrısı verir."""

        def bind_tools(self, tools, **kwargs):
            """Modeli araca bağlı sahte istemci olarak döndürür."""
            return self

    def call(name, **args):
        """Sahte modelin sıradaki araç çağrısını kurar."""
        return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": name}])

    lesson, _, transitions = runtime_db
    lesson["title"] = "ÖZEL_BAŞLIK"
    monkeypatch.setattr("dokuders.observability.PHOENIX_URL", "http://phoenix")
    ctx = LearnerContext(42, "owner", "istek-modeli", "anahtar")
    model = Model(messages=iter([
        call("get_lesson_inputs"), call("search_docs", query="fixture"), call("submit_lesson", content=lesson_data()),
    ]))

    def make_llm(context):
        """Üretimde kayıtlı ders modelinin ve aynı öğrenci anahtarının kullanıldığını doğrular."""
        assert context.llm_model == "kayıtlı-model" and context.api_key == ctx.api_key
        return model

    monkeypatch.setattr(lessons, "make_llm", make_llm)
    monkeypatch.setattr(agent, "LESSON_SYSTEM_PROMPT", "Dersi yaz.")
    disposed = []
    monkeypatch.setattr(tools, "get_vectorstore", lambda *a, **kw: SimpleNamespace(
        embeddings=SimpleNamespace(embed_query=lambda query: [1.0]),
        _engine=SimpleNamespace(dispose=lambda: disposed.append(True)),
    ))
    monkeypatch.setattr(tools, "vector_search", lambda *a, **kw: [Hit("chunk", CHUNK["url"], CHUNK["heading"], 0, CHUNK["text"], 0.2, 1)])
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = LangChainInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        assert lessons.generate_lesson(ctx, 7, 18) == "ready"
        assert transitions == ["generating", "ready"]
        assert disposed == [True]
        assert lessons.generate_lesson(ctx, 7, 18) == "ready"
        assert transitions == ["generating", "ready"]
        spans = exporter.get_finished_spans()
        entries = lessons.lesson_progress.snapshot(18)[1]
        assert [entry["stage"] for entry in entries] == ["writing", "search", "ready"]
        assert spans and "ÖZEL_BAŞLIK" in str(entries)
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


@pytest.mark.parametrize("recursion", [False, True])
def test_generation_fails_without_exposing_details(runtime_db, monkeypatch, caplog, recursion):
    """Teslim gelmezse veya adım sınırı aşılırsa güvenli hata kaydeder."""
    from langgraph.errors import GraphRecursionError

    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    lesson, _, transitions = runtime_db
    disposed = []

    def invoke(payload, config, *, context):
        """Girdileri doğrular ve iki başarısız bitiş biçimini üretir."""
        assert config["recursion_limit"] == 60
        context.store = SimpleNamespace(_engine=SimpleNamespace(dispose=lambda: disposed.append(True)))
        counter, = config["callbacks"]
        for step in (1, 2, 2):
            counter.on_chain_start(None, {"secret": "ÖZEL_MODEL_METNİ"}, metadata={"langgraph_step": step})
        assert context.inputs["learner_model"] == ""
        assert context.inputs["next_lessons"] == [{"title": "Sonraki"}]
        assert context.inputs["module"]["pages"] == [{"url": URL, "title": "Test verisi"}]
        if recursion:
            raise GraphRecursionError("ÖZEL_MODEL_METNİ")
        return {"messages": [SimpleNamespace(content="ÖZEL_MODEL_METNİ")]}

    monkeypatch.setattr(lessons, "make_llm", lambda ctx: None)
    monkeypatch.setattr(lessons, "build_lesson_agent", lambda model, notes=None: SimpleNamespace(invoke=invoke))
    ctx = LearnerContext(42, "owner", "model", "key")
    assert lessons.generate_lesson(ctx, 7, 18) == "failed"
    assert transitions == ["generating", "failed"]
    assert lesson["generation_error"] and "ÖZEL_MODEL_METNİ" not in lesson["generation_error"]
    assert ("adım sınırı" in lesson["generation_error"]) is recursion
    assert "(2 adım)" in caplog.text and "ÖZEL_MODEL_METNİ" not in caplog.text
    assert disposed == [True]


def test_generation_background_guard_and_cap(runtime_db, monkeypatch):
    """Aynı dersi ikinci kez sıraya eklemez ve tasarım işlerinin sınırını paylaşır."""
    from fastapi import HTTPException

    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    jobs = []
    monkeypatch.setattr(lessons, "Thread", lambda *, target, daemon: SimpleNamespace(start=lambda: jobs.append(target)))
    ctx = LearnerContext(42, "owner", "model", "key")
    assert lessons.start_generation(7, 18, ctx) == {"status": "generating"}
    assert lessons.start_generation(7, 18, ctx) == {"status": "generating"}
    assert len(jobs) == 1
    lessons._design_workers.update({100, 200, 300})
    with pytest.raises(HTTPException) as error:
        lessons.start_generation(7, 4, ctx)
    assert error.value.status_code == 429
    calls = []
    monkeypatch.setattr(lessons, "generate_lesson", lambda *args: calls.append(args))
    jobs[0]()
    assert calls == [(ctx, 7, 18)]
    assert lessons._design_workers == {100, 200, 300}


@pytest.mark.parametrize("ingested", [False, True])
def test_first_lesson_runs_after_ingestion_in_same_worker(runtime_db, monkeypatch, ingested):
    """Yansıtma, yükleme ve ilk ders aynı işte müfredat sırasını izler."""
    from contextlib import nullcontext
    from threading import current_thread

    from dokuders.api import courses, lessons
    from dokuders.api.learner import LearnerContext

    _, tree, _ = runtime_db
    tree["modules"].append({"lessons": [{"id": 1, "position": 1}], "position": 2})
    calls = []
    ctx = LearnerContext(42, "owner", "model", "key")
    monkeypatch.setattr(courses, "learner_connection", lambda ctx: nullcontext(None))
    monkeypatch.setattr(courses, "course_lock", lambda *a: nullcontext())
    monkeypatch.setattr(courses.repo, "get_course_grilling", lambda *a, **kw: {"status": "active"})
    monkeypatch.setattr(courses, "design_progress", courses.ProgressBoard())
    monkeypatch.setattr(courses.memory, "refresh_learner_model", lambda *a, **kw: calls.append(
        ("reflect", current_thread()),
    ))

    def ingest(context, course_id, progress):
        """Yükleme sonucunu bırakır ve çağrı sırasını kaydeder."""
        calls.append(("ingest", context, course_id, current_thread()))
        return ingested

    monkeypatch.setattr(courses, "ingest_course_pages", ingest)
    monkeypatch.setattr(lessons, "generate_lesson", lambda *args: calls.append(("lesson", *args, current_thread())))
    courses.run_design(ctx, 7, None, ingest_only=True)
    expected = [("reflect", current_thread()), ("ingest", ctx, 7, current_thread())]
    if ingested:
        expected.append(("lesson", ctx, 7, 18, current_thread()))
    assert calls == expected


@pytest.mark.parametrize("progress_failure", [False, True])
def test_first_lesson_failure_keeps_design_ready(runtime_db, monkeypatch, progress_failure):
    """İlk dersin iç adımı hata verince ders hatası ve hazır tasarım ayrı kalır."""
    from contextlib import nullcontext

    from dokuders.api import courses, lessons
    from dokuders.api.learner import LearnerContext

    _, tree, transitions = runtime_db
    ctx = LearnerContext(42, "owner", "model", "key")
    course = {"status": "active"}
    progress = []
    monkeypatch.setattr(courses, "learner_connection", lambda ctx: nullcontext(None))
    monkeypatch.setattr(courses, "course_lock", lambda *a: nullcontext())
    monkeypatch.setattr(courses.repo, "get_course_grilling", lambda *a, **kw: course)
    monkeypatch.setattr(courses, "design_progress", courses.ProgressBoard())
    monkeypatch.setattr(courses.memory, "refresh_learner_model", lambda *a, **kw: None)
    monkeypatch.setattr(courses, "ingest_course_pages", lambda *a: True)
    monkeypatch.setattr(lessons, "make_llm", lambda ctx: None)

    def unavailable(model, notes=None):
        """Tasarım ilerlemesini ders yazılırken okur ve model kurulumunu keser."""
        progress.append(courses.design_status(None, ctx, 7, course)["progress"][-1]["text"])
        raise RuntimeError("Model başlatılamadı.")

    if progress_failure:
        set_status = lessons.lesson_progress.set_status

        def unavailable_progress(lesson_id, status, **kwargs):
            """Ders hatası kaydedildikten sonra dışarı taşan bir hatayı üretir."""
            if status == "failed":
                raise RuntimeError("Ders ilerleme panosu güncellenemedi.")
            set_status(lesson_id, status, **kwargs)

        monkeypatch.setattr(lessons.lesson_progress, "set_status", unavailable_progress)

    monkeypatch.setattr(lessons, "build_lesson_agent", unavailable)
    courses.run_design(ctx, 7, None, ingest_only=True)
    assert progress == ["İlk ders yazılıyor…"]
    assert transitions == ["generating", "failed"]
    assert courses.design_progress.snapshot(7)[0] == "done"
    assert courses.design_status(None, ctx, 7, course) == {"status": "ready", "course_tree": tree}
    failed = lessons.get_lesson(7, 18, ctx)
    assert failed["status"] == "failed" and failed["error"] == "Model çağrısı tamamlanamadı."
    jobs = []
    monkeypatch.setattr(lessons, "Thread", lambda *, target, daemon: SimpleNamespace(start=lambda: jobs.append(target)))
    assert lessons.start_generation(7, 18, ctx) == {"status": "generating"}
    assert len(jobs) == 1


def test_lesson_routes_and_completion(runtime_db, monkeypatch):
    """Yanlış, doğru ve kilitli quiz ile tek tamamlanmayı HTTP üzerinden doğrular."""
    from contextlib import nullcontext

    from fastapi.testclient import TestClient

    from dokuders.api import learner, lessons, main

    lesson, _, _ = runtime_db
    lesson["status"] = "ready"
    content = LessonContent.model_validate(lesson_data())
    attempts, submitted, progress_writes, refreshed, events = {}, set(), [], [], []
    ctx = learner.LearnerContext(42, "owner", "model", "key")
    monkeypatch.setitem(main.app.dependency_overrides, learner.get_learner_context, lambda: ctx)
    monkeypatch.setattr(lessons.repo, "lesson_transaction", lambda *a, **kw: nullcontext())
    monkeypatch.setattr(lessons.repo, "get_lesson_content", lambda *a, **kw: content)
    monkeypatch.setattr(lessons.repo, "get_lesson_activity", lambda *a, **kw: (
        attempts, submitted, progress_writes[-1] if progress_writes else "not_started",
    ))
    monkeypatch.setattr(lessons.repo, "set_progress", lambda *a, **kw: progress_writes.append(a[-1]))
    monkeypatch.setattr(lessons.memory, "refresh_learner_model", lambda *a, **kw: refreshed.append(a[2]))
    monkeypatch.setattr(lessons.repo, "add_exercise_submission", lambda *a, **kw: submitted.add(a[-2]))
    monkeypatch.setattr(lessons.repo, "get_exercise_evaluations", lambda *a, **kw: {})
    monkeypatch.setattr(lessons, "_start_evaluation", lambda *a: lessons._release_background_job(("evaluation", *a[-2:])))
    monkeypatch.setattr(lessons.repo, "log_event", lambda *a, **kw: events.append((a[-2], a[-1], kw)))

    def record(conn, learner_id, lesson_id, index, choice, **kwargs):
        """Denemeleri hafızada kaydeder ve doğru denemeden sonraki seçimi reddeder."""
        history = attempts.setdefault(index, [])
        if any(attempt["is_correct"] for attempt in history):
            raise lessons.repo.LessonConflict("Bu quiz zaten doğru cevaplandı.")
        block = content.blocks[index]
        attempt = {"chosen_option": choice, "is_correct": choice == block.correct_option, "attempt_no": len(history) + 1}
        history.append(attempt)
        result = {key: attempt[key] for key in ("is_correct", "attempt_no")}
        result["explanation"] = block.options[choice].explanation
        if attempt["is_correct"]:
            result["correct_option"] = choice
        return result

    monkeypatch.setattr(lessons.repo, "record_quiz_attempt", record)
    client = TestClient(main.app)
    path = "/courses/7/lessons/18"
    loaded = client.get(path).json()
    assert loaded["progress"] == "in_progress" and loaded["next_lesson_id"] == 4
    assert loaded["attempts"] == {"1": []} and loaded["exercise"] == {
        key: {"submitted": False, "evaluation": "none", "verdict": None, "feedback": None} for key in ("2", "3")
    }
    assert all(key not in str(loaded["content"]) for key in ("correct_option", "rubric", "Sonuç saklanır."))
    assert client.post(f"{path}/code-reveal", json={"block_index": 2, "prediction": "  "}).status_code == 422
    assert not events
    assert client.post(f"{path}/code-reveal", json={"block_index": 2, "prediction": "Bir değer"}).json() == {
        "explanation": "Sonuç saklanır.",
    }
    assert events[0][:2] == ("code_prediction", {"block_index": 2, "prediction": "Bir değer"})
    assert client.post(f"{path}/code-reveal", json={"block_index": 2, "prediction": "Başka değer"}).json() == {
        "explanation": "Sonuç saklanır.",
    }
    assert len(events) == 1

    wrong = client.post(f"{path}/quiz", json={"block_index": 1, "chosen_option": 1})
    assert wrong.json() == {"is_correct": False, "attempt_no": 1, "explanation": OPTION["explanation"]}
    right = client.post(f"{path}/quiz", json={"block_index": 1, "chosen_option": 0})
    assert right.json() == {
        "is_correct": True, "attempt_no": 2, "correct_option": 0, "explanation": OPTION["explanation"],
    }
    assert client.post(f"{path}/quiz", json={"block_index": 1, "chosen_option": 1}).status_code == 409
    assert not refreshed and progress_writes == ["in_progress"]
    for _ in range(2):
        response = client.post(f"{path}/exercise", json={"block_index": 3, "answer": "Test verisi."})
        assert response.json()["status"] == "submitted"
    assert progress_writes == ["in_progress", "completed"] and refreshed == [42]
    assert client.get(path).json()["progress"] == "completed"
    assert progress_writes == ["in_progress", "completed"]


def test_reflex_load_keeps_answers_out_of_state(monkeypatch, owner_key):
    """Sahte servisten ders yükleyen Reflex state'ini serileştirip gizli alanları arar."""
    import asyncio

    from reflex.istate.data import ReflexURL, RouterData
    from reflex.state import State

    from dokuders.web import learning

    root = State(_reflex_internal_init=True)
    root.router = RouterData(url=ReflexURL("http://localhost/dokuders/kurs/7/ders/18"))
    asyncio.run(root.get_state(learning.CourseState))._owner_key = owner_key
    content = LessonContent.model_validate(lesson_data())
    payload = {
        "status": "ready", "title": "Fixture", "module_title": "Test verisi", "objective": "Veri hazırla",
        "content": content.model_dump(), "attempts": {1: []}, "exercise": {3: {"submitted": False, "evaluation": "none", "verdict": None, "feedback": None}}, "progress": "in_progress",
    }

    def get(identity, operation, *args, **kwargs):
        """Dinamik yoldaki kimlikleri doğrular ve fazla alan içeren sahte yanıtı döndürür."""
        if operation is learning.service.chat_history:
            assert kwargs == {"course_id": 7, "lesson_id": 18}
            return []
        assert operation is learning.service.get_lesson and args == (7, 18)
        return payload

    monkeypatch.setattr(learning, "call_service", get)

    async def load():
        """Kurs görüşmesiyle aynı kök ağaçta ders sayfasını yükler."""
        state = await root.get_state(learning.LearningState)
        await learning.LearningState.load_learning.fn(state)
        return state

    state = asyncio.run(load())
    assert state.view_status == "ready" and len(state.blocks) == 4
    state_text = str(state.dict())
    for secret in ("correct_option", "rubric", OPTION["explanation"], "Sonuç saklanır.", "Veriyi hazırla."):
        assert secret not in state_text


@pytest.mark.parametrize("skill", ["anlatim", "quiz", "kod-blogu", "alistirma", "uyarlama"])
def test_lesson_skill_frontmatter(skill):
    """Ders yazarının her becerisi pakette bulunmalı ve başlığındaki ad klasörüyle eşleşmeli.

    Eksik dosya atlanmaz, hata verir: ajan beceriyi klasör adıyla yükler, ad uyuşmazsa ya da
    dosya yoksa ders yazarı o beceriyi sessizce kaybeder.
    """
    import yaml

    from dokuders.agents.course.design import load_skill_prompt
    from dokuders.agents.lesson.agent import LESSON_AGENT_DIR

    path = LESSON_AGENT_DIR / "skills" / skill / "SKILL.md"
    assert path.is_file(), f"{skill} becerisi eksik: {path}"
    assert load_skill_prompt(path)
    metadata = yaml.safe_load(path.read_text(encoding="utf-8").split("---")[1])
    assert metadata["name"] == skill


def test_code_prediction_records_only_first_attempt_per_block(runtime_db, monkeypatch):
    """Her kod bloğunun yalnız ilk tahminini öğrenme olayına yazar."""
    from contextlib import nullcontext

    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    marker = "GİZLİ_TAHMİN"
    ctx = LearnerContext(42, "owner", "model", "key")
    stored = []

    def execute(sql, args):
        """Gerçek log_event yazısının PostgreSQL parametrelerini yakalar."""
        if "SELECT payload" in sql:
            assert args == (42, 18)
        assert "INSERT INTO learning_events" in sql
        stored.append(args)
        return SimpleNamespace(fetchone=lambda: {"id": 1})

    conn = SimpleNamespace(cursor=lambda **kwargs: nullcontext(SimpleNamespace(execute=execute)))
    monkeypatch.setattr(lessons, "learner_connection", lambda ctx: nullcontext(conn))
    monkeypatch.setattr(lessons.repo, "lesson_transaction", lambda *a, **kw: nullcontext())
    monkeypatch.setattr(lessons.repo, "_event_transaction", lambda *a: nullcontext())
    monkeypatch.setattr(lessons.repo, "_owned_lesson", lambda *a, **kw: {"course_id": 7})
    content = LessonContent.model_validate(lesson_data())
    content.blocks.append(content.blocks[2])
    submitted, started = set(), []
    monkeypatch.setattr(lessons.repo, "get_lesson_content", lambda *a, **kw: content)
    monkeypatch.setattr(lessons.repo, "get_lesson_activity", lambda *a: ({}, submitted, "in_progress"))
    monkeypatch.setattr(lessons.repo, "add_exercise_submission", lambda *a: submitted.add(a[-2]))
    monkeypatch.setattr(lessons, "_start_evaluation", lambda *a: started.append(a[-1]))
    request = lessons.PredictionRequest(block_index=2, prediction=marker)
    assert lessons.reveal_code(7, 18, request, ctx) == {"explanation": "Sonuç saklanır."}
    assert lessons.reveal_code(7, 18, request.model_copy(update={"prediction": "Sonraki"}), ctx) == {
        "explanation": "Sonuç saklanır.",
    }
    assert len(stored) == 1
    learner_id, kind, payload, course_id, lesson_id, source_course_id = stored[0]
    assert source_course_id is None
    assert (learner_id, kind, course_id, lesson_id) == (42, "code_prediction", 7, 18)
    assert payload.obj == request.model_dump()
    other = request.model_copy(update={"block_index": 4})
    assert lessons.reveal_code(7, 18, other, ctx) == {"explanation": "Sonuç saklanır."}
    assert len(stored) == 2
    assert stored[1][2].obj == other.model_dump()
    assert started == [2, 4]


def test_interrupted_generation_can_be_retried(runtime_db, monkeypatch):
    """Üretim bağlantısı kapanmışsa sayfada hatayı ve tekrar denemeyi açar."""
    from dokuders.api import lessons
    from dokuders.api.learner import LearnerContext

    lesson, _, _ = runtime_db
    lesson["status"] = "generating"
    ctx = LearnerContext(42, "owner", "model", "key")

    def recover(conn, learner_id, lesson_id, *, error):
        """Üretim kilidinin kaybolduğunu veritabanı yerine bildirir."""
        assert (learner_id, lesson_id) == (42, 18)
        lesson.update(status="failed", generation_error=error)
        return True

    monkeypatch.setattr(lessons.repo, "recover_lesson_generation", recover, raising=False)
    step = lessons.get_lesson(7, 18, ctx)
    assert step["status"] == "failed" and step["error"] and step["content"] is None


@pytest.mark.parametrize("chunk_url, text", [
    (URL, "Markdown'da ``` işareti anılır."),
    (EARLIER, "```python\na = 1\n```"),
])
def test_only_current_module_fences_require_code(chunk_url, text):
    """Satır içi ters tırnaklar ve önceki modülün kodu zorunlu örnek doğurmaz."""
    from dokuders.agents.lesson.tools import LessonRun, submit_lesson

    data = lesson_data()
    data["blocks"].pop(2)
    run = LessonRun(INPUTS, [URL], [EARLIER], "key")
    run.seen.extend([SOURCE | {"text": "Fixture başlangıç verisidir."}, {"url": chunk_url, "heading": "Kod", "text": text}])
    runtime = SimpleNamespace(context=run, tool_call_id="submit")
    assert submit_lesson.func(LessonContent.model_validate(data), runtime).content == "ok"


def test_reflex_ignores_answer_from_previous_lesson(monkeypatch):
    """Sekme ders değiştirince gecikmiş bir quiz olayı yeni derse yazılmaz."""
    import asyncio

    from reflex.state import State

    from dokuders.web import learning

    monkeypatch.setattr(learning, "call_service", lambda *a: pytest.fail("Önceki dersin cevabı servise gitti."))

    async def choose():
        """Yeni ders yüklendikten sonra eski dersin tıklamasını gönderir."""
        root = State(_reflex_internal_init=True)
        state = await root.get_state(learning.LearningState)
        state.viewing_lesson = 18
        state.view_status = "ready"
        await learning.LearningState.choose.fn(state, 17, 1, 0)
        assert state.view_status == "ready" and not state.working and state.view_error == ""

    asyncio.run(choose())


def test_reflex_option_marks_follow_own_attempts():
    """Şık işaretleri yalnız öğrencinin denemelerinden gelir; çözülmeden doğru şık işaretlenmez."""
    from dokuders.web import learning

    state = learning.LearningState(_reflex_internal_init=True)
    content = LessonContent.model_validate(lesson_data()).model_dump()
    wrong = {"attempt_no": 1, "chosen_option": 2, "is_correct": False}
    payload = {"status": "ready", "title": "Fixture", "module_title": "Test", "objective": "Hazırla",
               "content": content, "attempts": {1: [wrong]}, "exercise": {3: {"submitted": False, "evaluation": "none", "verdict": None, "feedback": None}}, "progress": "in_progress"}
    state._show_lesson(payload)
    assert [option.mark for option in state.blocks[1].options] == ["", "", "yanlis"]
    payload["attempts"] = {1: [wrong, {"attempt_no": 2, "chosen_option": 0, "is_correct": True}]}
    state._show_lesson(payload)
    assert [option.mark for option in state.blocks[1].options] == ["dogru", "", "yanlis"]


@pytest.mark.parametrize(("rubric", "nudge"), [
    ("- `filter` kullanır.\n- `count` kullanır.", True),
    ("- `filter` kullanır.\n- `count` ile `city` sayılır.", True),
    ("- `DataFrame` üzerinde `filter` kullanır.\n- Sonucu açıklar.", False),
    ("- `filter` kullanır.\n- `new_step` kullanır.", False),
    ("- `city` kullanır.\n- `town` kullanır.", False),
    ("- `not_in_code` kullanır.\n- Sonucu açıklar.", False),
    ("- spark.read.text ile okur.\n- filter() ile Spark içeren satırları seçer.", True),
    ("- filter ile satır seçer.\n- count ile sayar.", True),
])
def test_submit_lesson_nudges_repeated_example(rubric, nudge):
    """Rubrik dersteki kodu tekrar ediyorsa en çok iki kez yeni adım ister, sonra kabul eder."""
    from dokuders.agents.lesson.tools import LessonRun, submit_lesson

    data = lesson_data()
    data["blocks"][-1]["rubric"] = rubric
    data["blocks"][2]["code"] += '\nlines = spark.read.text(path)\nlines.filter("a").count()  # not_in_code'
    content = LessonContent.model_validate(data)
    for extra in ("", "\nnew_step() yeni bir adım sağlar.\n```python\na1(a2(a3(a4(a5(a6())))))\n```"):
        run = LessonRun(INPUTS, [URL], [], "key")
        run.seen.append(CHUNK | {"text": data["blocks"][2]["code"] + extra})
        runtime = SimpleNamespace(context=run, tool_call_id="submit")
        result = submit_lesson.func(content, runtime)
        if nudge:
            assert "kaynaklardan" in result and "adım veya karar" in result
            assert result.split("`")[1::2] == (["a1", "a2", "a3", "a4", "a5"] if extra else [])
            assert "kaynaklardan" in submit_lesson.func(content, runtime)
        else:
            assert result.content == "ok"
        assert submit_lesson.func(content, runtime).content == "ok"
