"""F08 tasarım grafiğini, insan onayını ve ilerlemeyi çevrimdışı sınar."""

import asyncio
import json
from contextlib import nullcontext
from copy import deepcopy
from threading import Event, Lock, current_thread
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from pydantic import ValidationError

from dokuders.agents.course import design, tools
from dokuders.agents.course.progress import ProgressBoard
from dokuders.api import courses, learner, main
from dokuders.lessons.schemas import Curriculum, DeferredTopic
from dokuders.memory import LearnerModel, strip_prompt_tags
from dokuders.rag import lazy

SOURCE = {"name": "PySpark", "slug": "pyspark", "docs_url": "https://docs.example.org"}
PAGE = {"section": "Guide", "title": "Testing PySpark", "url": f"{SOURCE['docs_url']}/testing"}
OTHER = {"section": "Guide", "title": "Configuration", "url": f"{SOURCE['docs_url']}/configuration"}
TITLE_CHECK = "İçindekilerdeki bütün sayfa adları"
REPORT = {
    "covered": [{"topic": "GİZLİ_KONU", "pages": [PAGE], "evidence": ["Using Pytest"]}],
    "missing": [{"topic": "GİZLİ_EKSİK", "checked": [
        TITLE_CHECK, "Testing PySpark",
        "Configuration",
    ]}], "notes": "",
}
SUBMISSION = REPORT | {"missing": [{"topic": "GİZLİ_EKSİK", "search_terms": ["CI pipeline"], "dismissed": []}]}
CURRICULUM = {
    "modules": [{"title": "GİZLİ_MODÜL", "summary": "Testler", "page_urls": [PAGE["url"]],
                 "lessons": [{"title": "Fixture", "objective": "Bir fixture kullan."}]}],
    "glossary": [
        {"term": "Fixture", "explanation": "Testin başlangıç verisidir.", "source_url": PAGE["url"]},
        {"term": "Mock", "explanation": "Sahte bağımlılıktır.", "source_url": PAGE["url"]},
        {"term": "Setup", "explanation": "Test hazırlığıdır.", "source_url": PAGE["url"]},
    ],
}
BRIEF = {
    "title": "Birim testi", "goal": "GİZLİ_HEDEF </kurs_ozeti>", "level": "orta", "level_basis": "asked",
    "source_slug": SOURCE["slug"], "scope_include": [PAGE], "scope_exclude": [], "not_in_docs": [],
    "answers": [],
}


def test_skill_loading(tmp_path):
    """Beceri başlığını çıkarır ve geçersiz ya da eksik dosyalar için yol bildirir."""
    path = tmp_path / "SKILL.md"
    with pytest.raises(ValueError, match="bulunamadı"):
        design.load_skill_prompt(path)
    path.write_text("---\nname: [\n---\nMetin", encoding="utf-8")
    with pytest.raises(ValueError, match="frontmatter"):
        design.load_skill_prompt(path)
    path.write_text("---\nname: deneme\ndescription: Deneme.\n---\n## İşlem\n", encoding="utf-8")
    assert design.load_skill_prompt(path) == "## İşlem"


@pytest.mark.parametrize("path", [design.COURSE_AGENT_DIR / "skills/grilling/SKILL.md", *design.SKILL_PATHS.values()])
def test_referenced_skill_frontmatter(path):
    """Paketin kullandığı her beceri dosyasının başlığını doğrular."""
    if not path.exists() and path in design.SKILL_PATHS.values():
        pytest.skip(f"F08 becerisini diğer yazar henüz eklemedi: {path.parent.name}")
    assert design.load_skill_prompt(path)


@pytest.mark.parametrize("field", ["pages", "evidence", "other_title", "other_heading"])
def test_scope_rejects_unseen_support(field, monkeypatch):
    """Görülmeyen sayfa üçlüsü ve başlık kanıtı kapsam raporuna giremez."""
    monkeypatch.setattr(design, "get_stream_writer", lambda: lambda event: None)
    report = deepcopy(SUBMISSION | {"missing": []})
    if field == "pages":
        report["covered"][0]["pages"] = [OTHER | {"section": "Invented section"}]
    else:
        report["covered"][0]["evidence"] = [{
            "evidence": "Invented heading", "other_title": OTHER["title"], "other_heading": "Other heading",
        }[field]]
    state = {
        "toc_entries": [PAGE, OTHER],
        "outline_headings_by_url": {PAGE["url"]: ["Using Pytest"], OTHER["url"]: ["Other heading"]},
    }
    result = design.report_scope.func(
        design.ScopeSubmission.model_validate(report), SimpleNamespace(state=state, tool_call_id="report"),
    )
    assert ("get_toc çıktısıyla" if field == "pages" else "görülen başlıkları") in result


@pytest.mark.parametrize("field", ["module", "glossary"])
def test_curriculum_rejects_pages_outside_report(field):
    """Görülmüş olsa bile kapsanmayan sayfayı modül veya sözlük kaynağı saymaz."""
    curriculum = deepcopy(CURRICULUM)
    if field == "module":
        curriculum["modules"][0]["page_urls"] = [OTHER["url"]]
    else:
        curriculum["glossary"][0]["source_url"] = OTHER["url"]
    state = {"scope_report": REPORT, "toc_entries": [PAGE, OTHER]}
    result = design.submit_curriculum.func(Curriculum.model_validate(curriculum), SimpleNamespace(state=state))
    assert ("kapsam raporundaki kapsanan sayfa" if field == "module" else "modül sayfalarına") in result


def test_curriculum_uses_glossary_spelling():
    """DAG/Dag farkı sözlüğe eşitlenir; kod, küçük harfli sözcük ve URL'ler değişmez."""
    data = deepcopy(CURRICULUM)
    data["glossary"][0]["term"] = "Dag"
    data["glossary"][1]["term"] = "Model"
    module = data["modules"][0]
    module["title"] = "DAG’ı yüklemek ve bir model yazmak"
    module["lessons"][0]["objective"] = "`with DAG as d` ve DAG() ile DAG kurmak, https://x.org/DAG"
    result = design._unify_term_spelling(Curriculum.model_validate(data)).modules[0]
    assert result.title == "Dag’ı yüklemek ve bir model yazmak"
    assert result.lessons[0].objective == "`with DAG as d` ve DAG() ile Dag kurmak, https://x.org/DAG"
    assert result.page_urls == module["page_urls"]


@pytest.mark.parametrize(("field", "value"), [
    ("topic", ""), ("topic", " \t"), ("reason", ""), ("reason", " \n "), ("reason", "a" * 241),
])
def test_deferred_topic_rejects_invalid_text(field, value):
    """Boş konu ve gerekçeyi, ayrıca öğrenciye gösterilemeyecek kadar uzun gerekçeyi reddeder."""
    data = {"topic": "Yapılandırma", "reason": "Önce testleri tamamla."}
    with pytest.raises(ValidationError) as error:
        DeferredTopic.model_validate(data | {field: value})
    assert error.value.errors()[0]["loc"] == (field,)


def test_deferred_topic_strips_outer_whitespace():
    """Konu eşleşmesinden ve gerekçe gösteriminden önce kenar boşlukları temizlenir."""
    item = DeferredTopic(topic="  Yapılandırma\n", reason="\t Önce testleri tamamla.  ")
    assert (item.topic, item.reason) == ("Yapılandırma", "Önce testleri tamamla.")


def test_curriculum_rejects_duplicate_deferred_topic():
    """Aynı konu farklı gerekçe veya kenar boşluğuyla ikinci kez ertelenemez."""
    deferred = [
        {"topic": "Yapılandırma", "reason": "Önce testleri tamamla."},
        {"topic": "  Yapılandırma", "reason": "Bu konu sonraki adıma kaldı."},
    ]
    with pytest.raises(ValidationError, match="Yapılandırma") as error:
        Curriculum.model_validate(CURRICULUM | {"deferred": deferred})
    assert error.value.errors()[0]["loc"] == ("deferred",)


@pytest.mark.parametrize(("deferred", "details"), [
    ([], ("Müfredatta veya ertelenen", "Yapılandırma", OTHER["url"], f"{OTHER['url']}/advanced")),
    (["yapılandırma"], ("yapılandırma", "Geçerli konular (GİZLİ_KONU, Yapılandırma)")),
    (["GİZLİ_EKSİK"], ("GİZLİ_EKSİK", "Geçerli konular (GİZLİ_KONU, Yapılandırma)")),
    (["Uydurma konu"], ("Uydurma konu", "Geçerli konular (GİZLİ_KONU, Yapılandırma)")),
])
def test_curriculum_rejects_inconsistent_topic_coverage(deferred, details, monkeypatch):
    """Eksik konu için sayfayı, eşleşmeyen erteleme için geçerli konu adlarını bildirir."""
    monkeypatch.setattr(design, "get_stream_writer", lambda: lambda event: None)
    advanced = OTHER | {"title": "Advanced Configuration", "url": f"{OTHER['url']}/advanced"}
    report = REPORT | {"covered": [
        *REPORT["covered"], {"topic": "Yapılandırma", "pages": [OTHER, advanced], "evidence": [OTHER["title"]]},
    ]}
    curriculum = Curriculum.model_validate(CURRICULUM | {
        "deferred": [{"topic": item, "reason": "Bu konuyu sonraki adımda ele alacağız."} for item in deferred],
    })
    result = design.submit_curriculum.func(curriculum, SimpleNamespace(
        state={"scope_report": report}, tool_call_id="submit",
    ))
    assert isinstance(result, str)
    for detail in details:
        assert detail in result


def test_curriculum_explains_deferred_topic_on_shared_page():
    """Modüle alınan ortak sayfa iki konuyu da kapsar ve ertelemenin nasıl düzeltileceği bildirilir."""
    report = REPORT | {"covered": [
        *REPORT["covered"], {"topic": "Test kurulumu", "pages": [PAGE], "evidence": [PAGE["title"]]},
    ]}
    curriculum = Curriculum.model_validate(CURRICULUM | {
        "deferred": [{"topic": "Test kurulumu", "reason": "Önce fixture kullanımı."}],
    })
    result = design.submit_curriculum.func(curriculum, SimpleNamespace(state={"scope_report": report}))
    assert isinstance(result, str)
    assert "Test kurulumu" in result and "GİZLİ_MODÜL" in result and PAGE["url"] in result
    assert "bu sayfayı modülden çıkar ya da konuyu ertelenenlerden çıkar" in result


def test_curriculum_keeps_deferred_topics_and_reports_count(monkeypatch):
    """Tek ortak sayfayla kapsanan konuyu kabul eder ve ertelenen konuyu taslağa ekler."""
    events = []
    monkeypatch.setattr(design, "get_stream_writer", lambda: events.append)
    report = REPORT | {"covered": [
        REPORT["covered"][0] | {"pages": [OTHER, PAGE]},
        {"topic": "Yapılandırma", "pages": [OTHER], "evidence": [OTHER["title"]]},
    ]}
    deferred = [{"topic": "Yapılandırma", "reason": "Bu konuyu sonraki adımda ele alacağız."}]
    result = design.submit_curriculum.func(Curriculum.model_validate(CURRICULUM | {"deferred": deferred}),
                                          SimpleNamespace(state={"scope_report": report}, tool_call_id="submit"))
    assert result.update["curriculum"]["deferred"] == deferred
    assert events == [{"stage": "curriculum", "text": "Müfredat yazıldı: 1 modül, 1 ders, 1 konu sonraki adıma kaldı"}]


@pytest.mark.parametrize("legacy", [False, True])
def test_design_and_course_api_return_deferred(monkeypatch, legacy):
    """Öneri alanını checkpoint'ten, kurs alanını kaydedilmiş ağaçtan okur."""
    deferred = [] if legacy else [{"topic": "Yapılandırma", "reason": "Bu konuyu sonraki adımda ele alacağız."}]
    curriculum = CURRICULUM if legacy else CURRICULUM | {"deferred": deferred}
    state = SimpleNamespace(
        values={"curriculum": curriculum, "scope_report": REPORT},
        interrupts=[SimpleNamespace(value={"action_requests": [{"name": "propose_curriculum"}]})],
    )
    tree = {"title": "Test kursu", "goal": "Test yaz", "scope_report": REPORT, "modules": [], "glossary": [],
            "deferred": deferred, "is_showcase": False}
    ctx = learner.LearnerContext(42, "owner", "offline", "test")
    conn = SimpleNamespace(transaction=nullcontext, execute=lambda *args: None)
    monkeypatch.setenv("PG_DSN", "offline")
    monkeypatch.setattr(courses.psycopg, "connect", lambda *a, **kw: nullcontext(conn))
    monkeypatch.setattr(courses, "design_progress", ProgressBoard())
    monkeypatch.setattr(courses, "design_graph", lambda *a: (SimpleNamespace(get_state=lambda _: state), {}))
    monkeypatch.setattr(courses.repo, "get_course_grilling", lambda *a, **kw: {"status": "grilling", "brief": BRIEF})
    monkeypatch.setattr(courses.repo, "get_course_tree", lambda *a, **kw: tree)
    api = main.create_api()
    api.dependency_overrides[learner.get_learner_context] = lambda: ctx
    client = TestClient(api)
    proposal = client.get("/courses/5/design")
    course = client.get("/courses/5")
    assert proposal.status_code == course.status_code == 200
    assert proposal.json()["curriculum"]["deferred"] == course.json()["deferred"] == deferred


def test_progress_board_caps_entries():
    """En yeni elli genel ilerleme satırını ve bitiş durumunu korur."""
    board = ProgressBoard()
    board.set_status(5, "designing")
    for position in range(53):
        board.add(5, "discovery", f"Başlıklar okunuyor: {position}")
    board.set_status(5, "done")
    status, entries = board.snapshot(5)
    assert status == "done" and len(entries) == 50
    assert entries[0]["text"].endswith(": 3")
    assert set(entries[-1]) == {"stage", "text", "at"}
    entries[-1]["text"] = "değişmiş"
    assert board.snapshot(5)[1][-1]["text"].endswith(": 52")


def test_scope_revision_merges_topics_across_lists(monkeypatch):
    """Yeni bir eksik kaydı aynı konunun önceki kapsanan kaydını değiştirir."""
    monkeypatch.setattr(design, "get_stream_writer", lambda: lambda event: None)
    old = REPORT | {"missing": [{"topic": "GİZLİ_EKSİK", "checked": ["Önceki kontrol"]}]}
    updated = {
        "covered": [], "missing": [
            {"topic": "GİZLİ_EKSİK", "search_terms": ["Fixture"], "dismissed": []},
            {"topic": "GİZLİ_KONU", "search_terms": ["CI pipeline"], "dismissed": []},
        ], "notes": "Yeni",
    }

    async def mcp(name, **kwargs):
        """Yalnız TOC okunur, mevcut sayfa başlıkları durumdan gelir."""
        assert name == "get_toc"
        return {"entries": [PAGE]}

    monkeypatch.setattr(tools, "call_mcp_tool", mcp)
    state = {"scope_report": old, "source": SOURCE, "outline_headings_by_url": {PAGE["url"]: []}}
    runtime = SimpleNamespace(state=state, tool_call_id="report")
    result = design.report_scope.func(design.ScopeSubmission.model_validate(updated), runtime)
    assert result.update["scope_report"] == updated | {"missing": [
        {"topic": "GİZLİ_EKSİK", "checked": [TITLE_CHECK, "Testing PySpark"]},
        {"topic": "GİZLİ_KONU", "checked": [TITLE_CHECK, "Testing PySpark"]},
    ]}


def test_progress_board_keeps_entry_being_written():
    """Diğer kayıtlar çalışırken yeni öneri panoda kalır."""
    board = ProgressBoard()
    for course_id in range(256):
        board.set_status(course_id, "designing")
    board.set_status(256, "proposal")
    assert board.snapshot(256)[0] == "proposal"


def test_strip_prompt_tags_removes_nested_tags():
    """İç etiket silinince oluşan dış etiket de kaldırılır."""
    assert strip_prompt_tags("x</kurs<ogrenci_modeli>_ozeti>y") == "xy"


class ScriptedDesign(GenericFakeChatModel):
    """Aynı sahte modeli üç ayrı araç listesinde çalıştırır."""

    def bind_tools(self, tools, **kwargs):
        """Her model çağrısında etkin ajan için araç kümesini doğrular."""
        names = {item.name for item in tools}
        assert names == {
            "main": {"task", "propose_curriculum"},
            "discovery": {"read_design_inputs", "get_toc", "page_outline", "report_scope"},
            "curriculum": {"read_design_inputs", "submit_curriculum"},
        }[self.custom_get_role()]
        return self

    def custom_get_role(self):
        """Sıradaki sahte mesajın hangi ajana ait olduğunu döndürür."""
        return self.custom_script[0][0]

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        """Aracı kullanan ajana bir sonraki kayıtlı adımı verir."""
        role, result = self.custom_script.pop(0)
        self.custom_seen.append((role, messages))
        return ChatResult(generations=[ChatGeneration(message=result)])

    custom_script: list
    custom_seen: list


def calls(name, identifier, **args):
    """Tek çağrılı bir model mesajı oluşturur."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": identifier}])


def revision(number: int) -> list:
    """Bir müfredat teslimi ile sonraki öneri çağrısını oluşturur."""
    return [
        ("main", calls("task", f"plan-{number}", description="Test kapsamını planla.",
                       subagent_type="mufredat-tasarimcisi")),
        ("curriculum", calls("read_design_inputs", f"inputs-{number}")),
        ("curriculum", calls("submit_curriculum", f"submit-{number}", curriculum=CURRICULUM)),
        ("curriculum", AIMessage(content="Müfredat hazır.")),
        ("main", calls("propose_curriculum", f"proposal-{number}")),
    ]


@pytest.fixture
def design_script(monkeypatch, tmp_path):
    """Beceri, gerçek grafik ve MCP istemcisinin çevrimdışı girdilerini yükler."""
    paths = {}
    for name in design.SKILL_PATHS:
        path = tmp_path / name
        path.write_text(f"---\nname: {name}\ndescription: Test.\n---\nTest adımı.", encoding="utf-8")
        paths[name] = path
    monkeypatch.setattr(design, "SKILL_PATHS", paths)
    monkeypatch.setattr(design, "DESIGN_SYSTEM_PROMPT", "Tasarımı araçlarla yürüt.")
    monkeypatch.setattr(tools, "list_sources", lambda: [SOURCE])

    async def mcp(name, **kwargs):
        """TOC ve outline yanıtlarını gövde isteği kabul etmeden döndürür."""
        if name == "get_toc":
            assert kwargs["url"] == SOURCE["docs_url"]
            return {"entries": [PAGE, OTHER]}
        assert name == "page_outline" and kwargs["url"] in {PAGE["url"], OTHER["url"]}
        return {"headings": [{"level": 2, "text": "Using Pytest"}] if kwargs["url"] == PAGE["url"] else []}

    monkeypatch.setattr(tools, "call_mcp_tool", mcp)
    return [
        ("main", calls("task", "discover", description="Kapsamı keşfet.", subagent_type="kaynak-kesifcisi")),
        ("discovery", calls("read_design_inputs", "inputs-discovery")),
        ("discovery", calls("get_toc", "toc", url=SOURCE["docs_url"])),
        ("discovery", calls("page_outline", "outline", url=PAGE["url"])),
        ("discovery", calls("report_scope", "report", report=SUBMISSION)),
        ("discovery", AIMessage(content="Kapsam kaydedildi.")),
        *revision(1),
    ]


def test_design_interrupt_reject_and_cap(design_script):
    """Gerçek grafik alt ajanları çalıştırır ve dördüncü öneride HITL açmaz."""
    llm = ScriptedDesign(messages=iter(()), custom_script=[
        *design_script, *revision(2), *revision(3), *revision(4),
    ], custom_seen=[])
    saver = InMemorySaver()
    run = {"configurable": {"thread_id": "course:design", "design_source": SOURCE["slug"]}}
    graph = design.build_design_agent(llm, saver)
    node_tools = graph.nodes["tools"].bound.tools_by_name
    assert set(node_tools) == {"task", "propose_curriculum"}
    assert '"general-purpose"' not in node_tools["task"].description
    chunks = list(graph.stream(
        {"messages": [("human", "Özel hedef")], "brief": BRIEF,
         "source": {"slug": SOURCE["slug"], "docs_url": SOURCE["docs_url"]}, "learner_model": "Öğrenci profili"}, config=run, stream_mode=["updates", "custom"], subgraphs=True,
    ))
    texts = [data["text"] for _, mode, data in chunks if mode == "custom"]
    assert texts == [
        "Kaynak keşfi başladı", "İçindekiler okunuyor: PySpark", "Başlıklar okunuyor: Testing PySpark",
        "Eksik konuların başlıkları kontrol ediliyor",
        "Kapsam raporu hazır: 1 konu var, 1 konu yok", "Müfredat yazılıyor", "Müfredat yazıldı: 1 modül, 1 ders",
    ]

    for number in range(1, 4):
        # Yeni graph örneği de aynı kesintiyi ve saklanan iki çıktıyı okuyabilmeli.
        graph = design.build_design_agent(llm, saver)
        state = graph.get_state(run)
        assert courses.pending_proposal(state.interrupts)
        assert state.values.get("proposal_count", 0) == number - 1
        assert state.values["scope_report"] == REPORT and state.values["curriculum"] == CURRICULUM | {"deferred": []}
        graph.invoke(Command(resume={"decisions": [{"type": "reject", "message": "GİZLİ_GERİBİLDİRİM"}]}), config=run)

    state = graph.get_state(run)
    assert not state.interrupts and not state.next
    assert state.values["proposal_count"] == 4
    assert any(isinstance(item, ToolMessage) and item.content == design.PROPOSAL_LIMIT for item in state.values["messages"])
    inputs = {
        messages[-1].tool_call_id: json.loads(messages[-1].content)
        for _, messages in llm.custom_seen
        if isinstance(messages[-1], ToolMessage) and messages[-1].name == "read_design_inputs"
    }
    initial = {
        "brief": BRIEF, "source": {"slug": SOURCE["slug"], "docs_url": SOURCE["docs_url"]},
        "learner_model": "Öğrenci profili", "scope_report": None, "previous_curriculum": None,
        "learner_feedback": None,
    }
    assert inputs["inputs-discovery"] == initial
    assert inputs["inputs-1"] == initial | {"scope_report": REPORT}
    assert inputs["inputs-2"] == initial | {
        "scope_report": REPORT, "previous_curriculum": CURRICULUM | {"deferred": []},
        "learner_feedback": "GİZLİ_GERİBİLDİRİM",
    }
    assert any(
        "GİZLİ_GERİBİLDİRİM" in str(messages[-1].content)
        for role, messages in llm.custom_seen if role == "main"
    )


@pytest.mark.parametrize("empty_scope", [False, True])
def test_design_api_background_approve_and_retry(monkeypatch, design_script, empty_scope):
    """API öneri numarasıyla karar alır ve anahtarı checkpoint'e koymadan yüklemeyi sürdürür."""
    from openinference.instrumentation.langchain import LangChainInstrumentor
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    if empty_scope:
        for index, (role, reply) in enumerate(design_script):
            if reply.tool_calls and reply.tool_calls[0]["name"] == "report_scope":
                design_script[index] = (role, calls("report_scope", "report", report=SUBMISSION | {"covered": []}))
                design_script = design_script[:index + 2]
                break
    saver = InMemorySaver()
    captured = []
    model = ScriptedDesign(messages=iter(()), custom_script=[*design_script, *revision(2)], custom_seen=[])
    key = "PRIVATE_API_KEY"
    ctx = learner.LearnerContext(42, "owner", "offline", key)
    saved = {
        "thread_id": "api-thread", "brief": BRIEF, "status": "grilling", "design_attempt": 0,
        "source_slug": SOURCE["slug"], "docs_url": SOURCE["docs_url"], "llm_model": "offline",
    }
    tree = {"modules": [{"ingested_at": None, "lessons": []}]}
    setup_lock = Lock()
    ingestion_started = Event()
    ingestion_release = Event()
    workers = []
    fail_worker = Event()
    worker_failed = Event()

    def make_llm(ctx):
        """Karar işi akışa girmeden önce model kurulumunu keser."""
        if worker_failed.is_set() or (fail_worker.is_set() and current_thread() in workers):
            worker_failed.set()
            raise RuntimeError("Worker failed before streaming")
        return model

    def get(conn, learner_id, course_id, **kwargs):
        """Sahip olunan kursun güncel SQL görünümünü taklit eder."""
        if (learner_id, course_id) != (42, 5):
            raise LookupError
        return saved.copy()

    def retry(conn, learner_id, course_id):
        """SQL'deki yeni tasarım numarasını ayırır."""
        saved["design_attempt"] += 1

    def approve(*args, **kwargs):
        """Onaylı kursu yüklemeye açar."""
        saved["status"] = "active"
        captured.append("approved")

    def ingest(ctx, course_id, progress):
        """HTTP yanıtı sırasında yüklemeyi bekletir ve sonucu DB ağacına yansıtır."""
        assert ctx.api_key == "PRIVATE_API_KEY"
        progress("ingestion", "Sayfa yükleniyor (1/1): Testing PySpark")
        ingestion_started.set()
        assert ingestion_release.wait(5)
        tree["modules"][0]["ingested_at"] = "now"
        progress("ingestion", "Hazır")
        return True

    def start_thread(*args, **kwargs):
        """Gerçek arka plan işiyle aynı thread'i kullanır ve test sonu join için tutar."""
        worker = real_thread(*args, **kwargs)
        workers.append(worker)
        return worker

    def join():
        """Arka plan işinin sonraki HTTP adımına kadar bitmesini bekler."""
        workers[-1].join(5)
        assert not workers[-1].is_alive()

    real_thread = courses.Thread
    monkeypatch.setattr(courses, "Thread", start_thread)
    monkeypatch.setenv("PG_DSN", "offline")
    monkeypatch.setattr(courses.psycopg, "connect", lambda *a, **kw: nullcontext(
        SimpleNamespace(execute=lambda *args: None, transaction=lambda: setup_lock),
    ))
    monkeypatch.setattr(courses, "make_llm", make_llm)
    monkeypatch.setattr(courses, "design_progress", ProgressBoard())
    monkeypatch.setattr(courses.memory, "checkpointer_for", lambda *args: saver)
    monkeypatch.setattr(courses.memory, "get_store", lambda: None)
    monkeypatch.setattr(courses.memory, "get_learner_model", lambda *a, **kw: LearnerModel())
    monkeypatch.setattr(courses.memory, "refresh_learner_model", lambda *a, **kw: None)
    monkeypatch.setattr(courses.repo, "get_course_grilling", get)
    monkeypatch.setattr(courses.repo, "restart_course_design", retry)
    monkeypatch.setattr(courses.repo, "save_curriculum", lambda *a, **kw: captured.append(a[-1].model_dump()))
    monkeypatch.setattr(courses.repo, "save_scope_report", lambda *a, **kw: captured.append(a[-1].model_dump()))
    monkeypatch.setattr(courses.repo, "approve_course", approve)
    monkeypatch.setattr(courses.repo, "get_course_tree", lambda *a, **kw: tree)
    monkeypatch.setattr(courses.repo, "log_event", lambda *a, **kw: captured.append((a[-2], a[-1])))
    monkeypatch.setattr(courses, "ingest_course_pages", ingest)
    monkeypatch.setitem(main.app.dependency_overrides, learner.get_learner_context, lambda: ctx)
    monkeypatch.setattr("dokuders.observability.PHOENIX_URL", "http://phoenix")
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = LangChainInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    path = "/courses/5/design"
    try:
        client = TestClient(main.app)
        assert client.get("/courses/6/design").status_code == 404
        expired = client.get(path).json()
        assert expired["status"] == "error" and expired["restart_url"] == f"{path}/restart"
        assert client.post(expired["restart_url"]).json() == {"status": "designing"}
        join()
        proposal = client.get(path).json()
        if empty_scope:
            assert proposal == {
                "status": "error",
                "message": "Dokümanda bu isteği karşılayan sayfa görülmedi; farklı bir hedefle yeniden başlat.",
                "restart_url": f"{path}/restart",
            }
            assert model.custom_script[0][1].tool_calls[0]["id"] == "plan-2"
            assert not captured
            return
        assert proposal["status"] == "proposal" and proposal["proposal_number"] == 1
        assert "GİZLİ_" not in str(proposal["progress"])
        first = model.custom_seen[0][1][-1].content
        assert first.count("</kurs_ozeti>") == 1 and "Kaynak (sunucu): pyspark" in first
        payload = {"decision": "reject", "message": "GİZLİ_GERİBİLDİRİM", "proposal_number": 1}
        for message in ("", "   ", None):
            assert client.post(f"{path}/decision", json=payload | {"message": message}).status_code == 422
        assert client.post(f"{path}/decision", json=payload | {"proposal_number": 4}).status_code == 409
        fail_worker.set()
        assert client.post(f"{path}/decision", json=payload).json() == {"status": "designing"}
        join()
        assert worker_failed.is_set()
        restored = client.get(path).json()
        assert restored["status"] == "proposal" and restored["proposal_number"] == 1
        assert restored["curriculum"] == CURRICULUM | {"deferred": []} and restored["error"]
        fail_worker.clear()
        worker_failed.clear()
        assert client.post(f"{path}/decision", json=payload).json() == {"status": "designing"}
        join()
        assert client.get(path).json()["proposal_number"] == 2
        assert client.post(f"{path}/decision", json=payload).status_code == 409
        assert client.post(f"{path}/decision", json={"decision": "approve", "proposal_number": 2}).json() == {
            "status": "designing",
        }
        assert ingestion_started.wait(5)
        progress = client.get(path).json()
        assert progress["status"] == "ingesting" and "GİZLİ_" not in str(progress)
        ingestion_release.set()
        join()
        assert client.get(path).json() == {"status": "ready", "course_tree": tree}
        assert captured == [
            ("curriculum_decision", {"decision": "reject", "message": "GİZLİ_GERİBİLDİRİM"}),
            ("curriculum_decision", {"decision": "reject", "message": "GİZLİ_GERİBİLDİRİM"}),
            ("curriculum_decision", {"decision": "approve", "message": None}),
            CURRICULUM | {"deferred": []}, REPORT, "approved",
        ]
        thread_id = "api-thread:design:1"
        assert list(saver.list({"configurable": {"thread_id": thread_id}}))
        checkpoint_bytes = b"".join(
            payload for checkpoint, metadata, _ in saver.storage[thread_id][""].values() for _, payload in (checkpoint, metadata)
        )
        checkpoint_bytes += b"".join(payload for index, (_, payload) in saver.blobs.items() if index[0] == thread_id)
        checkpoint_bytes += b"".join(
            payload for index, writes in saver.writes.items() if index[0] == thread_id
            for _, _, (_, payload), _ in writes.values()
        )
        assert "GİZLİ_GERİBİLDİRİM".encode() in checkpoint_bytes
        assert b"LearnerContext" not in checkpoint_bytes and key.encode() not in checkpoint_bytes
        assert exporter.get_finished_spans()
    finally:
        ingestion_release.set()
        for worker in workers:
            worker.join(5)
        instrumentor.uninstrument()

def test_design_worker_cap_and_duplicate_start(monkeypatch):
    """Aynı kurs ikinci iş açamaz ve tasarım ile yükleme dört yeri paylaşır."""
    board = ProgressBoard()
    release = Event()
    workers = []
    ctx = learner.LearnerContext(42, "owner", "offline", "offline")
    real_thread = courses.Thread

    def capture_worker(*args, **kwargs):
        """Gerçek iş parçacığını iş bitiminde beklemek için kaydeder."""
        worker = real_thread(*args, **kwargs)
        workers.append(worker)
        return worker

    def run(ctx, course_id, decision, ingest_only):
        """Kapasite sınaması boyunca ayrılmış bir yeri açık tutar."""
        assert release.wait(5)
        board.set_status(course_id, "done")

    monkeypatch.setattr(courses, "Thread", capture_worker)
    monkeypatch.setattr(courses, "run_design", run)
    monkeypatch.setattr(courses, "design_progress", board)
    monkeypatch.setattr(courses, "learner_connection", lambda ctx: nullcontext(None))
    monkeypatch.setattr(courses, "course_lock", lambda conn, ctx: nullcontext())
    monkeypatch.setattr(courses.repo, "get_course_grilling", lambda *a, **kw: {
        "status": "grilling", "brief": BRIEF, "thread_id": "test", "design_attempt": 0,
    })
    monkeypatch.setitem(main.app.dependency_overrides, learner.get_learner_context, lambda: ctx)

    try:
        for course_id in range(4):
            ingest_only = course_id == 0
            status = "ingesting" if ingest_only else "designing"
            assert courses.start_design(ctx, course_id, ingest_only=ingest_only) == {"status": status}
        assert courses.start_design(ctx, 0) == {"status": "ingesting"}
        assert len(workers) == 4
        client = TestClient(main.app)
        response = client.post("/courses/4/design/restart")
        assert response.status_code == 429
        assert response.json() == {"detail": "Sunucu meşgul, birazdan tekrar dene."}
        assert len(workers) == 4 and board.snapshot(4)[0] is None
        release.set()
        for worker in workers:
            worker.join(5)
        assert courses.start_design(ctx, 4) == {"status": "designing"}
    finally:
        release.set()
        for worker in workers:
            worker.join(5)


def test_lazy_ingestion_skips_present_and_continues_after_failure(monkeypatch, caplog):
    """Yükleyici paylaşılan sayfayı atlar, hatalı modülü bekletir ve sonraki modülü damgalar."""
    from unittest.mock import MagicMock


    failed = {"section": "Guide", "title": "Failure", "url": f"{SOURCE['docs_url']}/failure"}
    new = {"section": "Guide", "title": "New Page", "url": f"{SOURCE['docs_url']}/new"}
    extra = {"section": "Guide", "title": "Extra Page", "url": f"{SOURCE['docs_url']}/extra"}
    report = deepcopy(REPORT)
    report["covered"][0]["pages"].extend([failed, new, extra])
    tree = {"status": "active", "embedding_model": "saved-model", "brief": BRIEF, "scope_report": report, "modules": [
        {"id": 1, "ingested_at": None, "page_urls": [PAGE["url"]]},
        {"id": 2, "ingested_at": None, "page_urls": [failed["url"]]},
        {"id": 3, "ingested_at": None, "page_urls": [PAGE["url"], new["url"], extra["url"]]},
    ]}
    connection = MagicMock()
    runner = connection.return_value.__enter__.return_value
    cursor = runner.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = ("collection-id",)
    writes = []
    reads = []
    billed = []
    progress = []

    def execute(sql, params):
        """Gerçek URL sorgusunda yalnız hazır sayfa için embedding var kabul eder."""
        if "cmetadata->>'url'" in sql:
            assert params[0] == tree["embedding_model"]
            return SimpleNamespace(fetchone=lambda: (1,) if params[1] == PAGE["url"] else None)
        return None

    async def fetch(url):
        """İlk yeni sayfada içerik sızdırabilecek bir sağlayıcı hatası üretir."""
        reads.append(url)
        if url == failed["url"]:
            raise ValueError("GİZLİ_HATA")
        return "# New Page\n\nLearn to run the test."

    def vectorstore(model, collection):
        """Sahibin kursuna bağlı koleksiyonun embedding istemcisini verir."""
        assert model == collection == "saved-model"
        return SimpleNamespace(embeddings=SimpleNamespace(embed_documents=lambda text: billed.append(text) or [[0.1]]))

    def database_execute(sql, params):
        """Sayfa kilidinin alındığını ve URL sorgusunun sonucunu döndürür."""
        if "pg_try_advisory_xact_lock" in sql:
            return SimpleNamespace(fetchone=lambda: (True,))
        return execute(sql, params)

    runner.execute.side_effect = database_execute
    monkeypatch.setenv("PG_DSN", "offline")
    monkeypatch.setattr(lazy.psycopg, "connect", connection)
    monkeypatch.setattr(lazy.repo, "get_course_tree", lambda *a, **kw: tree)
    monkeypatch.setattr(lazy.repo, "mark_module_ingested", lambda *a: writes.append(a[-1]))
    monkeypatch.setattr(lazy, "fetch_page_via_mcp", fetch)
    monkeypatch.setattr(lazy, "get_vectorstore", vectorstore)
    ctx = learner.LearnerContext(42, "owner", "offline", "server-key")

    assert lazy.ingest_course_pages(ctx, 5, lambda stage, text: progress.append(text)) is False
    assert reads == [failed["url"], new["url"], extra["url"]]
    assert writes == [1, 3]
    assert billed == [["New Page\n\n# New Page\n\nLearn to run the test."]] * 2
    assert progress == [
        "Sayfa yükleniyor (2/4): Failure", "Sayfa yükleniyor (3/4): New Page",
        "Sayfa yükleniyor (4/4): Extra Page",
    ]
    assert "Belge sayfası yüklenemedi" in caplog.text
    assert failed["url"] not in caplog.text and "GİZLİ_HATA" not in caplog.text


def test_lazy_ingestion_skips_page_after_lock_timeout(monkeypatch, caplog):
    """Kilit alınamayan sayfa atlanır ve URL içermeyen bir uyarı yazılır."""
    from unittest.mock import MagicMock

    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = (False,)
    times = iter((0, 0, 0, 29, 29, 30))
    monkeypatch.setattr(lazy, "monotonic", lambda: next(times))
    monkeypatch.setattr(lazy, "sleep", lambda delay: None)
    ingest = MagicMock()
    progress = MagicMock()

    assert not lazy._ingest_page(conn, "model", PAGE["url"], ingest, progress, PAGE["title"], 1, 1)
    assert PAGE["url"] not in caplog.text and "zaman aşımına uğradı" in caplog.text
    assert conn.transaction.return_value.__exit__.called
    assert conn.execute.call_count == 2
    assert all("pg_try_advisory_xact_lock" in call.args[0] for call in conn.execute.call_args_list)
    ingest.assert_not_called()
    progress.assert_not_called()


def test_mcp_outline_returns_headings_only(monkeypatch):
    """MCP başlık aracının yanıtında belge gövdesi bulunmaz."""
    from dokuders.mcp_server import server

    monkeypatch.setattr(server, "fetch_text", lambda url: ("# Heading\n\nBody text", "text/markdown"))
    assert asyncio.run(server.page_outline(PAGE["url"])) == {"headings": [{"level": 1, "text": "Heading"}]}


@pytest.mark.parametrize("outcome", ["covered", "dismissed", "absent", "partial", "unreadable", "toc_error", "titles_only"])
def test_scope_checks_unopened_pages(monkeypatch, outcome):
    """Eksik konu beyanını gerçek başlıklar ve okuma durumuna göre denetler."""
    parent = PAGE | {"title": "Data guide"}
    child = OTHER | {"section": "Guide > Data guide", "title": "Getting Started"}
    dev = {"section": "Development", "title": "Development Testing", "url": SOURCE["docs_url"] + "/dev/testing"}
    attempts = []

    async def mcp(name, **kwargs):
        """Kaynağın içindekilerini ve açılmamış iki sayfanın başlıklarını verir."""
        if name == "get_toc":
            assert kwargs["url"] == SOURCE["docs_url"]
            if outcome == "toc_error":
                raise RuntimeError("Dizin açılamadı.")
            return {"entries": [parent, child, dev], "total_matches": 3}
        assert name == "page_outline"
        url = kwargs["url"]
        attempts.append(url)
        if outcome in {"partial", "unreadable"}:
            raise RuntimeError("Sayfa açılamadı.")
        heading = {child["url"]: "Creating DataFrames", dev["url"]: "Running Tests using GitHub Actions"}[url]
        return {"headings": [{"level": 2, "text": heading}]}

    monkeypatch.setattr(tools, "call_mcp_tool", mcp)
    monkeypatch.setattr(design, "get_stream_writer", lambda: lambda event: None)
    state = {
        "source": SOURCE, "brief": BRIEF | {"scope_include": [parent] if outcome != "titles_only" else []},
        "toc_entries": [parent], "outline_headings_by_url": {parent["url"]: ["Overview"]},
    }
    runtime = SimpleNamespace(state=state, tool_call_id="report")
    if outcome == "unreadable":
        state["outline_headings_by_url"] = {}
    covered = [{"topic": "Veri rehberi", "pages": [parent], "evidence": ["Overview"]}]
    missing = {"topic": "Veri çerçevesi oluşturma", "search_terms": ["create dataframe"], "dismissed": []}
    if outcome == "dismissed":
        missing = {
            "topic": "CI hattı", "search_terms": ["continuous integration", "github actions"],
            "dismissed": [
                {"url": dev["url"], "heading": "Running Tests using GitHub Actions",
                 "reason": "Kütüphanenin kendi test sürecini anlatıyor."},
            ],
        }
    elif outcome in {"absent", "partial", "unreadable", "toc_error", "titles_only"}:
        missing["search_terms"] = ["create deployment"]
    if outcome == "titles_only":
        covered = []
    submission = {"covered": covered if outcome != "unreadable" else [], "missing": [missing], "notes": ""}
    result = design.report_scope.func(design.ScopeSubmission.model_validate(submission), runtime)
    assert isinstance(result, Command)
    if outcome == "covered":
        [message] = result.update["messages"]
        assert message.status == "error"
        assert all(value in message.content for value in (*child.values(), "Creating DataFrames"))
        assert result.update["outline_headings_by_url"][child["url"]] == ["Creating DataFrames"]
        state["outline_headings_by_url"].update(result.update["outline_headings_by_url"])
        state["toc_entries"] += result.update["toc_entries"]
        covered.append({"topic": missing["topic"], "pages": [child], "evidence": ["Creating DataFrames"]})
        result = design.report_scope.func(
            design.ScopeSubmission.model_validate(submission | {"missing": []}), runtime,
        )
        assert result.update["scope_report"]["covered"] == covered
    elif outcome in {"unreadable", "toc_error"}:
        assert result.update["scope_report"]["missing"] == []
        assert result.update["scope_report"]["notes"] == "«Veri çerçevesi oluşturma» kontrol edilemedi."
    else:
        [item] = result.update["scope_report"]["missing"]
        assert set(item) == {"topic", "checked"}
        checked = " ".join(item["checked"])
        assert not any(token in checked for token in ("get_toc", "page_outline", "query=", "https://"))
        if outcome == "dismissed":
            assert "Running Tests using GitHub Actions" in checked
            assert "Kütüphanenin kendi test sürecini anlatıyor." in checked
        elif outcome == "titles_only":
            assert "bütün sayfa adları" in checked and not attempts
        elif outcome == "partial":
            assert "1 sayfa açılamadı" in item["checked"]
            assert "Getting Started" not in checked
            assert child["url"] not in {entry["url"] for entry in result.update["toc_entries"]}
        else:
            assert "Getting Started" in checked
    if outcome != "unreadable":
        assert parent["url"] not in attempts


def test_scope_prioritizes_summary_matches_at_outline_limit(monkeypatch):
    """Özet eşleşmesi bölümdeki diğer sayfalardan önce okunur ve çağrı sınırı korunur."""
    peers = [OTHER | {"url": f"{OTHER['url']}/{index}"} for index in range(30)]
    match = OTHER | {"section": "Other", "url": OTHER["url"] + "/match", "summary": "Transformations"}
    attempts = []

    async def mcp(name, **kwargs):
        """Yalnız özeti eşleşen sayfanın başlığında aranan terimi verir."""
        if name == "get_toc":
            return {"entries": [PAGE, *peers, match]}
        url = kwargs["url"]
        attempts.append(url)
        return {"headings": [{"text": "Transformations"}] if url == match["url"] else []}

    monkeypatch.setattr(tools, "call_mcp_tool", mcp)
    monkeypatch.setattr(design, "get_stream_writer", lambda: lambda event: None)
    runtime = SimpleNamespace(state={"source": SOURCE, "brief": BRIEF}, tool_call_id="report")
    report = design.ScopeSubmission.model_validate({
        "covered": [], "missing": [{"topic": "Dönüşüm", "search_terms": ["transformation"], "dismissed": []}],
        "notes": "",
    })
    result = design.report_scope.func(report, runtime)
    [message] = result.update["messages"]
    assert message.status == "error" and "Transformations" in message.content
    assert len(attempts) == 25 and attempts[0] == match["url"]


@pytest.mark.parametrize("terms", [[], ["a"] * 5, ["one two three four"], ["123"], ["çığ"]])
def test_scope_search_term_validation_reaches_model(terms):
    """Terim sınırlarını araç şemasına taşımadan düzeltme mesajında gösterir."""
    schema = json.dumps(design.report_scope.tool_call_schema.model_json_schema())
    assert "minItems" not in schema and "maxItems" not in schema
    submission = SUBMISSION | {"missing": [SUBMISSION["missing"][0] | {"search_terms": terms}]}
    response = design.report_scope.invoke({
        "type": "tool_call", "name": "report_scope", "id": "report", "args": {"report": submission},
    })
    assert response.status == "error"
    assert "1–4" in response.content and "1–3" in response.content and "ASCII" in response.content


def test_scope_preserves_unresolved_notes(monkeypatch):
    """Güncelleme yalnız çözülen konuların önceki kontrol notunu kaldırır."""
    monkeypatch.setattr(design, "get_stream_writer", lambda: lambda event: None)

    async def mcp(name, **kwargs):
        """Başlık kontrolü için önceden okunmuş sayfayı döndürür."""
        assert name == "get_toc"
        return {"entries": [PAGE]}

    monkeypatch.setattr(tools, "call_mcp_tool", mcp)
    state = {
        "source": SOURCE, "toc_entries": [PAGE],
        "outline_headings_by_url": {PAGE["url"]: ["Using Pytest"]},
        "scope_report": REPORT | {
            "notes": "Eski açıklama. «GİZLİ_KONU», «Başka konu» kontrol edilemedi. "
            "«GİZLİ_EKSİK» kontrol edilemedi. «Diğer konu» kontrol edilemedi.",
        },
    }
    result = design.report_scope.func(
        design.ScopeSubmission.model_validate(SUBMISSION | {"notes": "Yeni açıklama. «GİZLİ_KONU» kontrol edilemedi."}),
        SimpleNamespace(state=state, tool_call_id="report"),
    )
    assert result.update["scope_report"]["notes"] == (
        "Yeni açıklama. «Başka konu» kontrol edilemedi. «Diğer konu» kontrol edilemedi."
    )


def test_scope_caps_matches_and_stops_rejecting(monkeypatch):
    """Yalnız gösterilen eşleşmeleri ve okunan sayfaları saklar, dördüncü raporu kabul eder."""
    monkeypatch.setattr(design, "get_stream_writer", lambda: lambda event: None)
    pages = [PAGE | {"url": f"{PAGE['url']}/{index}"} for index in range(40)]
    pages.append(pages[25] | {"title": "Testing PySpark reference"})

    async def mcp(name, **kwargs):
        """Çok sayıda TOC eşleşmesi ve yalnız bir okunabilir sayfa verir."""
        if name == "get_toc":
            return {"entries": pages}
        if kwargs["url"] == pages[24]["url"]:
            return {"headings": []}
        raise RuntimeError("Sayfa açılamadı.")

    monkeypatch.setattr(tools, "call_mcp_tool", mcp)
    state = {"source": SOURCE, "messages": []}
    report = design.ScopeSubmission.model_validate({
        "covered": [], "notes": "",
        "missing": [
            {"topic": "PySpark testi", "search_terms": ["Testing PySpark"], "dismissed": []},
            {"topic": "Başka konu", "search_terms": ["fixture"], "dismissed": []},
        ],
    })
    for index in range(4):
        result = design.report_scope.func(report, SimpleNamespace(state=state, tool_call_id=str(index)))
        [message] = result.update["messages"]
        if index == 0:
            assert message.content.count("«PySpark testi»") == 15
            assert "ve 26 eşleşme daha, daha belirli terim ver" in message.content
            assert [entry["url"] for entry in result.update["toc_entries"]] == [
                page["url"] for page in [*pages[:15], pages[24]]
            ]
        if index < 3:
            assert message.status == "error"
        state["messages"].append(message)
        state.update({key: value for key, value in result.update.items() if key != "messages"})
    assert message.content == "ok"
    assert state["scope_report"]["missing"] == [{"topic": "Başka konu", "checked": [TITLE_CHECK]}]
    assert state["scope_report"]["notes"] == "«PySpark testi» kontrol edilemedi."


def test_same_word_matches_inflections_only():
    """Aynı sözcüğün çekimleri eşleşir, ortak başlangıçlı farklı sözcükler eşleşmez."""
    for first, second in (("create", "creating"), ("creation", "creating"), ("transformations", "transform"), ("query", "queries")):
        assert design._same_word(first, second)
    for first, second in (("state", "station"), ("interactive", "interface"), ("part", "partition")):
        assert not design._same_word(first, second)
