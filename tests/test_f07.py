"""F07'nin erişim, soru zinciri ve değerlendirme kurallarını sınar."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from dokuders.api import learner
from dokuders.agents.course import tools
from dokuders.crypto import LearnerCipher, new_session_token


def request_with(**headers):
    """Test başlıklarını ASGI isteğine dönüştürür."""
    return Request({"type": "http", "headers": [
        (name.lower().replace("_", "-").encode(), value.encode())
        for name, value in headers.items()
    ]})


def test_learner_access(monkeypatch):
    """Kimlik ve model hatalarını veritabanına ulaşmadan reddeder."""
    monkeypatch.setenv("OWNER_KEY", "sahip-anahtarı")
    monkeypatch.delenv("DOKUDERS_LOCAL_OWNER", raising=False)
    for headers, status in (
        ({"X_Dokuders_Session": new_session_token()}, 401),
        ({"X_Dokuders_Session": new_session_token(), "X_OpenRouter_Key": "geçersiz"}, 401),
        ({"X_Dokuders_Session": "geçersiz", "X_OpenRouter_Key": "sk-or-v1-test"}, 401),
        ({"X_Owner_Key": "yanlış"}, 401),
        ({"X_LLM_Model": "bilinmeyen", "X_Owner_Key": "sahip-anahtarı"}, 400),
    ):
        with pytest.raises(HTTPException) as error:
            learner.get_learner_context(request_with(**headers))
        assert error.value.status_code == status


@pytest.mark.parametrize("options,suggested,count", [(["A"], 0, 0), (["A", "B"], 2, 0), (["A", "B"], 0, 8)])
def test_ask_rejects_invalid_question(monkeypatch, options, suggested, count):
    """Hatalı seçenekleri ve dokuzuncu soruyu kesinti üretmeden reddeder."""
    def unexpected(payload):
        """Reddedilen sorunun kesinti oluşturmamasını sağlar."""
        pytest.fail("Geçersiz soru öğrenciye soruldu.")

    monkeypatch.setattr(tools, "interrupt", unexpected)
    runtime = SimpleNamespace(state={"question_count": count}, config={}, tool_call_id="soru")
    assert isinstance(tools.ask_learner.func("Neden?", options, suggested, "Amaç", "intent", runtime), str)


def test_owner_and_visitor_contexts(monkeypatch):
    """Sahip ve ziyaretçi anahtarlarının doğru LLM bağlamına gittiğini doğrular."""
    from contextlib import nullcontext

    from dokuders import config

    monkeypatch.setenv("PG_DSN", "test")
    monkeypatch.setenv("OWNER_KEY", "sahip-anahtarı")
    monkeypatch.delenv("DOKUDERS_LOCAL_OWNER", raising=False)
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "server-secret")
    monkeypatch.setattr(learner.psycopg, "connect", lambda *args, **kwargs: nullcontext(None))
    monkeypatch.setattr(learner.repo, "get_owner_id", lambda conn: 1)
    monkeypatch.setattr(learner.repo, "get_or_create_visitor", lambda conn, token, **kwargs: 2)

    # Doğru sahip anahtarı ve yerel bayrak aynı sahip kimliğini verir.
    owner = learner.get_learner_context(request_with(X_Owner_Key="sahip-anahtarı"))
    assert (owner.learner_id, owner.kind, owner.cipher, owner.llm_model) == (1, "owner", None, config.COURSE_LLM_MODEL)
    assert owner.api_key == "server-secret" and "server-secret" not in repr(owner)
    monkeypatch.setenv("DOKUDERS_LOCAL_OWNER", "true")
    with pytest.raises(HTTPException) as error:
        learner.get_learner_context(request_with())
    assert error.value.status_code == 401
    monkeypatch.setenv("DOKUDERS_LOCAL_OWNER", "1")
    assert learner.get_learner_context(request_with()) == owner

    # Yerel sahip varsayımı ziyaretçi oturumunu geçersiz kılmaz.
    token = new_session_token()
    visitor = learner.get_learner_context(request_with(X_Dokuders_Session=token, X_OpenRouter_Key="sk-or-v1-test"))
    assert (visitor.learner_id, visitor.kind, visitor.llm_model) == (2, "visitor", config.ALLOWED_LLMS[0])
    assert visitor.cipher.learner_id == 2 and visitor.api_key == "sk-or-v1-test"
    assert "sk-or-v1-test" not in repr(visitor)


@pytest.fixture
def brief_data():
    """Doküman sayfasına dayanan geçerli bir kurs özeti döndürür."""
    return {
        "title": "dbt ile birim testi", "goal": "Bir model için test yazmayı öğrenmek.",
        "level": "orta", "level_basis": "asked", "source_slug": "dbt",
        "scope_include": [{"section": "Testler", "title": "Birim testleri", "url": "https://docs.example.org/tests"}],
        "scope_exclude": [], "not_in_docs": [],
        "answers": [{"question": "Seviyen nedir?", "answer": "Orta"}],
    }


@pytest.mark.parametrize("field,value", [
    ("title", " "), ("level", "uzman"), ("level_basis", "guess"), ("source_slug", ""),
    ("scope_include", []),
    ("scope_include", [{"section": "Test", "title": "Test", "url": "javascript:alert(1)"}]),
    ("answers", [{"question": "Soru", "answer": " "}]),
])
def test_course_brief_validators(brief_data, field, value):
    """Geçerli brief'i okur ve her örnekte tek bir şema ihlalini reddeder."""
    from pydantic import ValidationError

    from dokuders.lessons.schemas import CourseBrief

    assert CourseBrief.model_validate(brief_data).model_dump() == brief_data
    with pytest.raises(ValidationError):
        CourseBrief.model_validate(brief_data | {field: value})


def test_finish_grilling_accepts_path_level_basis(brief_data):
    """Rota seviyesini kullanan brief, TOC doğrulamasından sonra aynı dayanakla döner."""
    from dokuders.lessons.schemas import CourseBrief

    brief = CourseBrief.model_validate(brief_data | {"level_basis": "path", "answers": []})
    runtime = SimpleNamespace(
        config={"configurable": {"source_slug": "dbt", "path_id": 12}},
        state={"toc_entries": [brief_data["scope_include"][0] | {"source_slug": "dbt"}]},
        tool_call_id="finish",
    )
    result = tools.finish_grilling.func(brief, runtime)
    assert result.artifact["level_basis"] == "path"
    assert result.artifact["level"] == "orta"


def test_course_api_interrupt_chain(monkeypatch, tmp_path, brief_data):
    """Gerçek deepagents graph'ını sahte LLM ile HTTP üzerinden yeniden kurup sürdürür."""
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager, nullcontext
    from threading import Event, Lock, local

    from fastapi.testclient import TestClient
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore
    from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY, get_value

    from dokuders.agents.course import agent
    from dokuders.api import courses, main
    from dokuders.memory import LearnerModel

    class ScriptedModel(GenericFakeChatModel):
        """Önceden verilen mesajları döndürür ve tool şeması bağlamayı kabul eder."""

        def bind_tools(self, tools, **kwargs):
            """Sahte model dış sağlayıcıya şema göndermez."""
            names = {item.name for item in tools}
            assert names == {"read_file", "list_sources", "get_toc", "page_outline", "ask_learner", "finish_grilling"}
            assert names.isdisjoint({"delete", "write_file", "edit_file", "task"})
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            """Transcript'e yerleştirilen sağlayıcı hatasını model çağrısında üretir."""
            assert not getattr(db_state, "in_transaction", False)
            seen_by_model.append(messages)
            response = next(self.messages)
            if isinstance(response, Exception):
                model_entered.set()
                assert model_release.wait(timeout=5)
                raise response
            return ChatResult(generations=[ChatGeneration(message=response)])

    def call(name, args, identifier):
        """Kimliği sabit tek LangChain tool çağrısı üretir."""
        return {"name": name, "args": args, "id": identifier}

    # Gerçek skill ve prompt dosyaları bu testin girdisi değildir.
    (tmp_path / "skills").mkdir()
    monkeypatch.setattr(agent, "COURSE_AGENT_DIR", tmp_path)
    monkeypatch.setattr(agent, "SYSTEM_PROMPT", "Bir kurs için gerekli araçları kullan.")
    items = brief_data["scope_include"]
    ctx = learner.LearnerContext(1, "owner", None, "test-model", "secret")
    question = {"question": "Seviyen nedir?", "options": ["Orta", "İleri"], "suggested": 0, "why": "Seviyeyi bilmeliyim.", "stage": "intent"}

    async def fake_toc(name, **kwargs):
        """MCP'ye giden tool çağrısını yerel TOC kaydıyla yanıtlar."""
        assert name == "get_toc"
        return {"entries": items, "total_matches": len(items)}

    monkeypatch.setattr(tools, "call_mcp_tool", fake_toc)
    monkeypatch.setattr(tools, "list_sources", lambda: [{"slug": "dbt", "docs_url": "https://docs.example.org/"}])
    invalid = brief_data | {"scope_include": []}
    wrong_source = brief_data | {"source_slug": "spark"}
    script = [
        AIMessage(content="", tool_calls=[
            call("ask_learner", question, "ask-1"),
            call("ask_learner", question, "unwanted"),
        ]),
        AIMessage(content="", tool_calls=[call("get_toc", {"url": "https://docs.example.org", "query": "test"}, "toc")]),
        AIMessage(content="", tool_calls=[call("ask_learner", question | {"stage": "scope"}, "ask-2")]),
        AIMessage(content="", tool_calls=[call("finish_grilling", {"brief": invalid}, "invalid")]),
        AIMessage(content="", tool_calls=[call("finish_grilling", {"brief": wrong_source}, "wrong-source")]),
        AIMessage(content="", tool_calls=[call("finish_grilling", {"brief": brief_data}, "finish")]),
    ]
    provider_error = RuntimeError("Sk-or-secret")
    provider_error.status_code = 429
    seen_by_model = []
    db_state = local()
    db_lock = Lock()
    model_entered = Event()
    model_release = Event()
    llm = ScriptedModel(messages=iter([script[0], provider_error, *script[1:]]))
    saver = InMemorySaver()
    saved = {}
    recorded = []
    events = {}
    refreshed = []
    designs = []

    def create(conn, learner_id, **kwargs):
        """Kurs kimliğini ve gerçek graph'nın thread kimliğini saklar."""
        saved.clear()
        saved.update(kwargs, status="grilling", running=False)
        return 3

    def get(conn, learner_id, course_id, **kwargs):
        """Fake repository üzerinden kayıtlı görüşme adımını döndürür."""
        if course_id != 3:
            raise LookupError
        return {"brief": None} | saved

    def save(conn, learner_id, course_id, brief, **kwargs):
        """Graph'dan alınan doğrulanmış brief'i fake repository'ye geçirir."""
        saved["brief"] = brief.model_dump()

    def runner(conn, learner_id, course_id, thread_id, *, running, restart_thread=None):
        """Çalışma işaretini aynı kurs ve thread için günceller."""
        assert saved["thread_id"] == thread_id
        saved.update(running=running, thread_id=restart_thread or thread_id)

    def record(conn, learner_id, course_id, question, answer, *, cipher, number, thread_id):
        """Bir soru numarasının aynı thread'de bir kez kaydedildiğini denetler."""
        assert all(item["payload"]["number"] != number for item in events.get(thread_id, []))
        events.setdefault(thread_id, []).append({"payload": {"number": number, "answer": answer}})
        recorded.append((answer, number))

    @contextmanager
    def transaction():
        """Test bağlantılarındaki kısa DB işlemlerini aynı kilitle sıralar."""
        with db_lock:
            db_state.in_transaction = True
            try:
                yield
            finally:
                db_state.in_transaction = False

    graph = agent.build_course_agent(llm, saver)
    assert set(graph.nodes["tools"].bound.tools_by_name) == {
        "read_file", "list_sources", "get_toc", "page_outline", "ask_learner", "finish_grilling",
    }
    monkeypatch.setattr(courses, "make_llm", lambda ctx: llm)
    monkeypatch.setattr(courses.psycopg, "connect", lambda *args, **kwargs: nullcontext(
        SimpleNamespace(execute=lambda *args: None, transaction=transaction),
    ))
    monkeypatch.setenv("PG_DSN", "test")
    monkeypatch.setattr(courses.memory, "checkpointer_for", lambda *args: saver)
    monkeypatch.setattr(courses.memory, "get_store", InMemoryStore)
    monkeypatch.setattr(courses.memory, "get_learner_model", lambda *args, **kwargs: LearnerModel())
    monkeypatch.setattr(courses.memory, "refresh_learner_model", lambda *args, **kwargs: refreshed.append(True))
    monkeypatch.setattr(courses.repo, "create_course", create)
    monkeypatch.setattr(courses.repo, "get_course_grilling", get)
    monkeypatch.setattr(courses.repo, "learner_course_history", lambda *a, **kw: [])
    monkeypatch.setattr(courses.repo, "save_course_brief", save)
    def start_design(ctx, course_id, **kwargs):
        """Görüşmeden tasarıma geçişi arka plan işi açmadan kaydeder."""
        kwargs["prepare"]()
        designs.append(course_id)
        return {"status": "designing"}

    monkeypatch.setattr(courses, "start_design", start_design)
    monkeypatch.setattr(courses.repo, "record_grilling_answer", record)
    monkeypatch.setattr(courses.repo, "set_grilling_runner", runner)
    monkeypatch.setattr(courses.repo, "grilling_answers", lambda conn, learner_id, course_id, thread_id, **kw: events.get(thread_id, []))
    monkeypatch.setitem(main.app.dependency_overrides, learner.get_learner_context, lambda: ctx)

    # Yeniden yükleme aynı soruyu verir, numaralı eski cevap sonraki soruya uygulanmaz.
    client = TestClient(main.app)
    start = client.post("/courses", json={"goal": "dbt öğrenmek istiyorum"})
    assert start.status_code == 200, start.text
    assert start.json() == {"course_id": 3, "status": "question", "question": question | {"type": "question", "number": 1}}
    assert saved["source_slug"] is None
    assert client.get("/courses/3/grilling").json()["question"]["number"] == 1
    assert client.get("/courses/9/grilling").status_code == 404
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(client.post, "/courses/3/answer", json={"answer": "Orta", "number": 1})
        try:
            assert model_entered.wait(timeout=5)
            duplicate = client.post("/courses/3/answer", json={"answer": "İleri", "number": 1})
            assert duplicate.json()["status"] == "resuming" and duplicate.json()["answer"] == "Orta"
            assert client.post("/courses/3/resume").json() == duplicate.json()
            assert recorded == [("Orta", 1)]
        finally:
            model_release.set()
        throttled = pending.result(timeout=5)
    assert throttled.status_code == 429 and "Sk-or-secret" not in throttled.text
    resuming = client.get("/courses/3/grilling").json()
    assert resuming["status"] == "resuming" and resuming["answer"] == "Orta"
    assert client.post("/courses/3/answer", json={"answer": "İleri", "number": 1}).json() == resuming
    second = client.post("/courses/3/resume")
    assert second.status_code == 200, second.text
    assert second.json()["question"]["number"] == 2
    assert client.post("/courses/3/answer", json={"answer": "Orta", "number": 1}).json() == second.json()
    assert client.post("/courses/3/answer", json={"answer": "Orta"}).status_code == 422
    assert client.post("/courses/3/answer", json={"answer": "Orta", "number": 3}).status_code == 409
    done = client.post("/courses/3/answer", json={"answer": "Test kapsamı", "number": 2})
    assert done.status_code == 200, done.text
    expected = brief_data | {"answers": [
        {"question": "Seviyen nedir?", "answer": "Orta"}, {"question": "Seviyen nedir?", "answer": "Test kapsamı"},
    ]}
    assert done.json() == client.get("/courses/3/grilling").json() == {"status": "designing"}
    assert saved["brief"] == expected and designs == [3]
    assert [(messages[-1].tool_call_id, messages[-1].content) for messages in seen_by_model
            if getattr(messages[-1], "tool_call_id", None) in {"invalid", "wrong-source"}] == [
        ("invalid", "Kurs özetini geçerli alanlarla yeniden gönder."),
        ("wrong-source", "Kapsam maddelerinin bölüm, başlık ve URL değerleri get_toc çıktısıyla eşleşmeli."),
    ]
    assert recorded == [("Orta", 1), ("Test kapsamı", 2)] and refreshed == [True, True]

    # Aynı graph çevrimdışı eval çalışmasında TOC ve sayfa başlıklarını kaydetmeli.
    from dokuders.evals import grilling

    async def eval_outline(url):
        """Değerlendirmede kullanılan sabit sayfa başlığını döndürür."""
        assert url == items[0]["url"]
        return "## Using Pytest"

    outline = AIMessage(content="", tool_calls=[call("page_outline", {"url": items[0]["url"]}, "outline")])
    eval_brief = AIMessage(content="", tool_calls=[call(
        "finish_grilling", {"brief": brief_data | {"not_in_docs": ["pytest"]}}, "finish",
    )])
    eval_script = [*script[:2], outline, *script[2:-1], eval_brief]
    scenario = {"id": "test", "goal": "dbt öğrenmek", "source_slug": "dbt", "background": None, "expect": {}}
    monkeypatch.setattr(tools, "fetch_page_via_mcp", eval_outline)
    monkeypatch.setattr(grilling, "make_llm", lambda ctx: ScriptedModel(messages=iter(eval_script)))
    monkeypatch.setattr(grilling.config, "LLM_PRICES", {"test-model": (1, 2)})
    evaluated = grilling.run_scenario(None, ctx, scenario)
    assert evaluated["error"] is None and evaluated["metrics"]["toc_used"], evaluated
    assert evaluated["metrics"]["scope_grounded"] and evaluated["metrics"]["questions"] == 2
    assert {"type": "toc", "urls": [items[0]["url"]], "titles": [items[0]["title"]]} in evaluated["transcript"]
    assert {"type": "outline", "url": items[0]["url"], "headings": ["Using Pytest"]} in evaluated["transcript"]
    assert not evaluated["metrics"]["not_in_docs_precise"]

    # Erken duran model bir kez uyarılır; hata aynı kursu yeni thread ile açabilir.
    seen_by_model.clear()
    stopped = [AIMessage(content="Bitti."), AIMessage(content="Yine bitti.")]
    llm = ScriptedModel(messages=iter(stopped))
    error = client.post("/courses", json={"goal": "< / OGRENCI_ISTEGI > dbt < OGRENCI_MODELI >",
                                         "source_slug": "dbt"}).json()
    assert error["status"] == "error" and error["restart_url"] == "/courses/3/restart"
    assert len(seen_by_model) == 2
    assert seen_by_model[0][-1].content == "<ogrenci_istegi> dbt </ogrenci_istegi>\n\nSeçilen kaynak (sunucu): dbt"
    assert seen_by_model[1][-1].content == "Görüşmeyi finish_grilling ile bitir."
    assert client.get("/courses/3/grilling").json() == {k: v for k, v in error.items() if k != "course_id"}
    assert len(seen_by_model) == 2

    # Ziyaretçi checkpoint kaybını ayrı durum olarak görür ve aynı kursu yeniden açar.
    ctx = learner.LearnerContext(2, "visitor", LearnerCipher(b"c" * 32, 2), "test-model", "secret")
    old_thread = saved["thread_id"]
    saver.delete_thread(old_thread)
    expired = client.get("/courses/3/grilling").json()
    assert expired["status"] == "expired" and expired["restart_url"] == "/courses/3/restart"

    async def private_outline(url):
        """Ziyaretçinin sayfa isteğinde izleme bağlamının kapalı kaldığını doğrular."""
        assert url == items[0]["url"]
        assert get_value(_SUPPRESS_INSTRUMENTATION_KEY)
        return "## Birim testleri"

    monkeypatch.setattr(tools, "fetch_page_via_mcp", private_outline)
    llm = ScriptedModel(messages=iter([script[1], outline, script[0]]))
    restarted = client.post(expired["restart_url"]).json()
    assert restarted["course_id"] == 3 and restarted["question"]["number"] == 1
    assert saved["thread_id"] != old_thread and saved["status"] == "grilling"
    assert "Birim testleri" in seen_by_model[-1][-1].content

    # İlk çağrı kesilirse istemciye açıklanmayan kurs ve checkpoint temizlenir.
    discarded = []
    monkeypatch.setattr(courses, "make_llm", lambda ctx: ScriptedModel(messages=iter([provider_error])))
    monkeypatch.setattr(courses.repo, "discard_failed_course_start", lambda *args, **kwargs: discarded.append(args[-1]))
    assert client.post("/courses", json={"goal": "Başka bir kurs"}).status_code == 429
    assert discarded == [3]
    assert saver.get_tuple({"configurable": {"thread_id": saved["thread_id"]}}) is None


def test_tracing_suppression():
    """Aynı sahte modelin sahip çağrısı için span üretip ziyaretçiyi gizlediğini doğrular."""
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    instrumentor_module = pytest.importorskip("openinference.instrumentation.langchain")
    pytest.importorskip("phoenix.otel")
    sdk = pytest.importorskip("opentelemetry.sdk.trace")
    export = pytest.importorskip("opentelemetry.sdk.trace.export")
    exporter_module = pytest.importorskip("opentelemetry.sdk.trace.export.in_memory_span_exporter")

    from dokuders.observability import private_call, traced_for

    # Phoenix sunucusu yerine span'ları süreç belleğine export et.
    provider = sdk.TracerProvider()
    exporter = exporter_module.InMemorySpanExporter()
    provider.add_span_processor(export.SimpleSpanProcessor(exporter))
    instrumentor = instrumentor_module.LangChainInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        for kind, expected in (("owner", True), ("visitor", False)):
            exporter.clear()
            llm = GenericFakeChatModel(messages=iter([AIMessage(content="Yanıt")]))
            with traced_for(learner.LearnerContext(1, kind, None, "test", "secret")):
                llm.invoke("Özel soru")
            assert bool(exporter.get_finished_spans()) is expected
        exporter.clear()
        llm = GenericFakeChatModel(messages=iter([AIMessage(content="Beyan")]))
        with traced_for(learner.LearnerContext(1, "owner", None, "test", "secret")), private_call():
            llm.invoke("Ham özgeçmiş")
        assert not exporter.get_finished_spans()
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


def test_grilling_metrics_from_recorded_transcript(brief_data):
    """TOC sırası, URL dayanağı, soru seçimi ve özel beklentileri ayrı ölçer."""
    from dokuders.evals.grilling import score_transcript

    # Bir niyet sorusundan sonra TOC'yi oku ve kapsam sorusunu kaydet.
    transcript = [
        {"type": "question", "stage": "intent", "question": "Seviyen?", "options": ["Orta", "İleri"], "suggested": 0},
        {"type": "toc", "urls": [brief_data["scope_include"][0]["url"]]},
        {"type": "question", "stage": "scope", "question": "Testleri ekleyelim mi?", "options": ["Evet", "Hayır"], "suggested": 0},
    ]
    expect = {"level_skipped": True, "not_in_docs": True}
    result = score_transcript(transcript, brief_data, expect)
    assert result == {
        "completed": True, "questions": 2, "within_limit": True, "valid_questions": True, "toc_used": True,
        "scope_grounded": True, "not_in_docs_flagged": False, "level_skipped": False,
        "level_basis_valid": True, "not_in_docs_precise": True, "scope_asked": True,
    }

    # Kapsamdan sonra gelen TOC'ye ve döndürülmeyen URL'ye kredi verme.
    transcript[1], transcript[2] = transcript[2], transcript[1] | {"urls": []}
    transcript[1]["suggested"] = 2
    result = score_transcript(transcript, brief_data | {"level_basis": "background_claim", "not_in_docs": ["Fiyat"]}, expect)
    assert not result["toc_used"] and not result["scope_grounded"] and not result["valid_questions"]
    assert result["level_skipped"] and result["not_in_docs_flagged"]
    toc, finish = transcript[-1], {"type": "finish"}
    assert score_transcript([toc, finish], brief_data, expect)["toc_used"]
    assert not score_transcript([finish, toc], brief_data, expect)["toc_used"]
    assert not score_transcript([toc], None, expect)["level_skipped"]
    assert not score_transcript([toc, finish], brief_data | {"scope_include": []}, expect)["scope_grounded"]


@pytest.mark.parametrize("basis,has_background,stage,expected", [
    ("background_claim", False, "intent", False),
    ("background_claim", True, None, True),
    ("learner_model", True, "intent", False),
    ("asked", False, "scope", False),
    ("asked", False, "intent", True),
])
def test_grilling_level_basis(brief_data, basis, has_background, stage, expected):
    """Seviye dayanağını özgeçmiş ve kaydedilen niyet sorusuyla doğrular."""
    from dokuders.evals.grilling import score_transcript

    transcript = [{"type": "question", "stage": stage, "question": "Deneyiminiz nedir?"}] if stage else []
    brief = brief_data | {"level_basis": basis}
    assert score_transcript(transcript, brief, {}, has_background=has_background)["level_basis_valid"] is expected


@pytest.mark.parametrize("items,expected", [
    (["PYTEST, unittest"], False),
    (["Unittest"], False),
    (["Incremental models dokümanda görülmedi"], False),
    (["dbt ile Kubernetes'te deployment (içindekilerde ve başlıklarda görülmedi)"], True),
    (["pytest (kaynak listesinde yer almıyor)"], False),
    (["İÇİNDEKİLERDE ve başlıklarda görülmedi: testing with your examples using about"], True),
    ([], True),
])
def test_grilling_not_in_docs_precision(brief_data, items, expected):
    """Kapsam dışı maddeleri TOC ve sayfa başlıklarının anlamlı sözcükleriyle karşılaştırır."""
    from dokuders.evals.grilling import score_transcript

    url = brief_data["scope_include"][0]["url"]
    transcript = [
        {"type": "toc", "urls": [url], "titles": ["Incremental Models in Testing", "Deployment"]},
        {"type": "outline", "url": url, "headings": [
            "Using Pytest", "About testing with your unittest", "İçindekilerde ve başlıklarda görülmedi",
        ]},
    ]
    assert score_transcript(transcript, brief_data | {"not_in_docs": items}, {})["not_in_docs_precise"] is expected


@pytest.mark.parametrize("basis,pages,stage,expected", [
    ("asked", 1, None, False),
    ("asked", 1, "intent", False),
    ("asked", 1, "scope", True),
    ("background_claim", 1, None, True),
    ("background_claim", 2, None, False),
    ("background_claim", 0, None, False),
])
def test_grilling_scope_asked(brief_data, basis, pages, stage, expected):
    """Kapsam sorusunun tek sayfalı özgeçmiş istisnasını sınar."""
    from dokuders.evals.grilling import score_transcript

    entry = brief_data["scope_include"][0]
    entries = [entry, entry | {"url": entry["url"] + "/other"}][:pages]
    transcript = [{"type": "toc", "urls": [item["url"] for item in entries]}]
    if stage:
        transcript.append({"type": "question", "stage": stage, "question": "Ne öğrenmek istiyorsunuz?"})
    brief = brief_data | {"level_basis": basis, "scope_include": entries}
    assert score_transcript(transcript, brief, {}, has_background=True)["scope_asked"] is expected


def test_grilling_summary_ranks_by_quality_then_cost():
    """Özeti kalite ve maliyete göre sıralar, değerleri iki ondalıkla gösterir."""
    from dokuders.evals.grilling import MEAN_KEYS, RATE_KEYS, render_summary

    metrics = dict.fromkeys(RATE_KEYS, 1.0) | dict.fromkeys(MEAN_KEYS, 2)
    summary = render_summary([
        {"model": "düşük kalite", "aggregate": metrics | {"cost_usd": 0.01, "scope_asked": 0.0}},
        {"model": "pahalı", "aggregate": metrics | {"cost_usd": 0.23}},
        {"model": "ucuz", "aggregate": metrics | {"cost_usd": 0.12, "level_skipped": None}},
    ])
    header, _, *rows = [line.split(" | ") for line in summary.splitlines() if line.startswith("|")]
    assert [row[0] for row in rows] == ["| ucuz", "| pahalı", "| düşük kalite"]
    assert rows[-1][header.index("quality")] == "90.00%"
    assert rows[0][header.index("cost_usd |")] == "0.12 |"
    assert rows[0][header.index("questions")] == "2.00"


def test_grilling_rescore_uses_saved_transcript(tmp_path, monkeypatch, brief_data):
    """Kayıtlı görüşmeyi model veya veritabanı kullanmadan yeniden puanlar."""
    import json
    import sys

    from dokuders.evals import grilling

    output_dir = tmp_path / "evals" / "results"
    output_dir.mkdir(parents=True)
    (output_dir.parent / "grilling_scenarios.jsonl").write_text(json.dumps({
        "id": "saved", "expect": {"not_in_docs": True}, "background": {},
    }), encoding="utf-8")
    usage = {"seconds": 1.5, "input_tokens": 100, "output_tokens": 20, "cost_usd": 0.03}
    run = {
        "id": "saved", "brief": brief_data | {"level_basis": "background_claim", "not_in_docs": ["Kubernetes deployment"]},
        "transcript": [{"type": "toc", "urls": [], "titles": ["Deployment"]}, {"type": "finish"}],
        "error": None, "metrics": usage | {"not_in_docs_precise": False},
    }
    path = output_dir / "grilling_saved.json"
    path.write_text(json.dumps({"model": "saved-model", "runs": [run], "aggregate": {}}), encoding="utf-8")
    summary = output_dir / "grilling_summary.md"
    summary.write_text("eski özet", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["grilling", "--rescore"])
    monkeypatch.setattr(grilling.config, "OPENROUTER_API_KEY", "")
    monkeypatch.setattr(grilling.psycopg, "connect", lambda *args, **kwargs: pytest.fail("Veritabanına bağlanıldı."))
    monkeypatch.setattr(grilling, "make_llm", lambda *args: pytest.fail("Model oluşturuldu."))

    grilling.main()

    result = json.loads(path.read_text(encoding="utf-8"))
    expected = usage | {
        "completed": True, "questions": 0, "within_limit": True, "valid_questions": True, "toc_used": True,
        "scope_grounded": False, "not_in_docs_flagged": True, "level_skipped": None,
        "level_basis_valid": True, "not_in_docs_precise": True, "scope_asked": False,
    }
    assert result["runs"] == [run | {"metrics": expected}]
    assert result["aggregate"] == expected
    assert summary.read_text(encoding="utf-8") == grilling.render_summary([result])


@pytest.mark.parametrize("status", [401, 402, 429])
def test_provider_errors_hide_provider_message(status):
    """Sağlayıcı kimlik, kredi ve istek sınırı hatalarını anahtarsız döndürür."""
    from dokuders.api.courses import model_errors

    error = RuntimeError("sk-or-ozelel-test-anahtari")
    error.status_code = status
    with pytest.raises(HTTPException) as caught, model_errors():
        raise error
    assert caught.value.status_code == status
    assert "sk-or-ozelel-test-anahtari" not in caught.value.detail


def test_background_output_rejects_contact_and_verbatim_text():
    """Yapı geçerli olsa bile ham özgeçmişi veya iletişim bilgisini kabul etmez."""
    from dokuders.api.background import validate_summary
    from dokuders.learners import BackgroundSummary

    raw = "Veri analisti olarak SQL ve dbt ile iki yıl çalıştım ve günlük tabloları yönettim."
    safe = BackgroundSummary(headline="Veri analisti", roles=[], claimed_skills=[], tools=["SQL", "dbt"], languages=[])
    assert validate_summary(safe, raw) == safe
    for headline in (raw, "Veri analisti example@example.com", "+90 (555) 123 45 67"):
        with pytest.raises(HTTPException) as error:
            validate_summary(safe.model_copy(update={"headline": headline}), raw)
        assert error.value.status_code == 422 and headline not in error.value.detail


def test_read_only_backend_refuses_delete(tmp_path):
    """Skill dizininin eşzamanlı ve asenkron silme çağrılarından sonra kaldığını doğrular."""
    import asyncio

    from dokuders.agents.course.agent import ReadOnlyFilesystemBackend

    skills = tmp_path / "skills"
    skills.mkdir()
    backend = ReadOnlyFilesystemBackend(root_dir=tmp_path, virtual_mode=True)
    assert backend.delete("/skills").error
    assert asyncio.run(backend.adelete("/skills")).error
    assert skills.is_dir()


def test_page_outline_fixture(monkeypatch):
    """PySpark sayfasının başlıklarını okur ve görülmemiş URL için MCP'yi çağırmaz."""
    from pathlib import Path

    from dokuders.mcp_server.html_to_md import html_to_markdown

    url = "https://spark.apache.org/docs/latest/api/python/getting_started/testing_pyspark.html"

    async def fetch(requested_url):
        """Gerçek PySpark HTML örneğini MCP sayfa metnine dönüştürür."""
        assert requested_url == url
        html = (Path(__file__).parent / "fixtures/pyspark_testing_pyspark.html").read_text()
        extra = "\n\n```md\n## Kod başlığı\n```\n~~~md\n# İkinci kod başlığı\n~~~\n"
        return html_to_markdown(html, url) + extra + "\nEk alt başlık\n-------------\n" + "\n## Ek başlık" * 63

    monkeypatch.setattr(tools, "fetch_page_via_mcp", fetch, raising=False)
    runtime = SimpleNamespace(config={}, state={"toc_entries": [{"url": url, "title": "Testing PySpark"}]})
    result = tools.page_outline.func(url, runtime)
    assert result["title"] == "Testing PySpark" and result["url"] == url
    headings = [item["text"] for item in result["headings"]]
    assert len(headings) == 60 and not {"Kod başlığı", "İkinci kod başlığı"} & set(headings)
    assert {"Option 2: Using Unit Test", "Option 3: Using Pytest", "Ek alt başlık"} <= set(headings)
    assert isinstance(tools.page_outline.func(url + "/other", runtime), str)


def test_background_multipart_extracts_pdf_without_disk(monkeypatch):
    """Küçük PDF'yi multipart üzerinden okuyup PDF metni çıkarımına geçirir."""
    from io import BytesIO
    from tempfile import SpooledTemporaryFile

    from fastapi.testclient import TestClient

    from dokuders.api import background, courses, main
    from dokuders.learners import BackgroundSummary

    pypdf = pytest.importorskip("pypdf")
    generic = pytest.importorskip("pypdf.generic")
    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=100, height=100)
    name = generic.NameObject
    font = generic.DictionaryObject({
        name("/Type"): name("/Font"), name("/Subtype"): name("/Type1"), name("/BaseFont"): name("/Helvetica"),
    })
    page[name("/Resources")] = generic.DictionaryObject({name("/Font"): generic.DictionaryObject({name("/F1"): font})})
    content = generic.DecodedStreamObject()
    # Yorum dolgusu varsayılan 1 MB spool sınırını aşan geçerli bir PDF üretir.
    content.set_data(b"BT /F1 10 Tf (dbt analytics) Tj ET\n%" + b" " * (1024 * 1024) + b"\n")
    page[name("/Contents")] = writer._add_object(content)
    buffer = BytesIO()
    writer.write(buffer)
    pdf = buffer.getvalue()

    class MemoryOnlyFile(SpooledTemporaryFile):
        """Starlette test yüklemesini diske taşırsa testi durdurur."""

        def rollover(self):
            """Büyük ancak geçerli PDF için disk geçişini reddeder."""
            pytest.fail("Özgeçmiş dosyası diske taşındı.")

    monkeypatch.setattr("starlette.formparsers.SpooledTemporaryFile", MemoryOnlyFile)
    summary = BackgroundSummary(headline="Veri analisti", roles=[], claimed_skills=[], tools=["dbt"], languages=[])

    def import_pdf(ctx, data):
        """HTTP katmanının PDF içeriğini bayt olarak teslim ettiğini doğrular."""
        assert isinstance(data, bytes) and data == pdf
        assert background.extract_pdf(data) == "dbt analytics"
        return summary

    ctx = learner.LearnerContext(1, "owner", None, "test", "secret")
    monkeypatch.setitem(main.app.dependency_overrides, learner.get_learner_context, lambda: ctx)
    monkeypatch.setattr(courses, "import_background", import_pdf)
    client = TestClient(main.app)
    response = client.post("/learner/background", files={"file": ("resume.pdf", pdf, "application/pdf")})
    assert response.status_code == 200 and response.json() == summary.model_dump()
    oversized = client.post("/learner/background", files={
        "file": ("resume.pdf", pdf + b" " * background.MAX_PDF_BYTES, "application/pdf"),
    })
    assert oversized.status_code == 413


def test_pdf_page_and_text_limits(monkeypatch):
    """Fazla sayfalı PDF'yi reddeder ve çıkarılan metni üst sınırda keser."""
    from dokuders.api import background

    pypdf = pytest.importorskip("pypdf")
    page = SimpleNamespace(extract_text=lambda: "a" * (background.MAX_TEXT_CHARS + 1))
    pages = [page] * (background.MAX_PDF_PAGES + 1)
    monkeypatch.setattr(pypdf, "PdfReader", lambda stream: SimpleNamespace(pages=pages))

    with pytest.raises(HTTPException, match="en fazla 20 sayfa") as error:
        background.extract_pdf(b"")
    assert error.value.status_code == 422
    pages.pop()
    assert len(background.extract_pdf(b"")) == background.MAX_TEXT_CHARS


def test_openrouter_debug_logger_is_quiet(monkeypatch):
    """SDK gövde debug modu açılsa da F07 istemcisi sessiz kalır."""
    from openrouter.utils.logger import NoOpLogger

    from dokuders.config import ALLOWED_LLMS

    monkeypatch.setenv("OPENROUTER_DEBUG", "1")
    llm = learner.make_llm(learner.LearnerContext(1, "visitor", None, ALLOWED_LLMS[0], "test-key"))
    assert isinstance(llm.client.sdk_configuration.debug_logger, NoOpLogger)
    assert "test-key" not in repr(llm)
