"""Kaynak keşfi, müfredat tasarımı ve öğrenci onayını tek grafikte yürütür."""

import re
from pathlib import Path
from typing import Annotated, NotRequired

import psycopg
import yaml
from deepagents import create_deep_agent
from deepagents.middleware.subagents import SubAgent, SubAgentMiddleware
from langchain.agents.middleware import (
    AgentMiddleware,
    HumanInTheLoopMiddleware,
    after_model,
    before_model,
)
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.types import Command

from dokuders.agents.course import prompts
from dokuders.agents.course.agent import (
    COURSE_AGENT_DIR,
    CourseAgentState,
    ReadOnlyFilesystemBackend,
    learner_prompt_parts,
    serialize_tool_calls,
)
from dokuders.agents.course.tools import get_toc, page_outline
from dokuders.config import get_pg_dsn
from dokuders.db import repo
from dokuders.lessons.schemas import CourseBrief, Curriculum, ScopeReport
from dokuders.memory import LearnerModel, strip_prompt_tags

DESIGN_SYSTEM_PROMPT = getattr(prompts, "DESIGN_SYSTEM_PROMPT", None)
SKILL_PATHS = {
    name: COURSE_AGENT_DIR / "subagent_skills" / name / "SKILL.md"
    for name in ("kapsam-raporu", "mufredat")
}
MAX_PROPOSALS = 3
PROPOSAL_LIMIT = "Bu çalışmada en fazla üç müfredat önerisi sunulabilir."
NO_COVERAGE = "Dokümanda bu isteği karşılayan sayfa görülmedi; farklı bir hedefle yeniden başlat."
DELEGATION_PROGRESS = {
    "kaynak-kesifcisi": ("discovery", "Kaynak keşfi başladı"),
    "mufredat-tasarimcisi": ("curriculum", "Müfredat yazılıyor"),
}


def merge_sightings(current: list, new: list) -> list:
    """Alt ajanın geri verdiği tam listeyi ana ajandaki önceki kayıtlarla birleştirir."""
    merged = current.copy()
    for item in new:
        if item not in merged:
            merged.append(item)
    return merged


def merge_outlines(current: dict[str, list[str]], new: dict[str, list[str]]) -> dict[str, list[str]]:
    """Aynı URL için paralel veya sonraki okumaların başlıklarını birleştirir."""
    return current | {url: merge_sightings(current.get(url, []), headings) for url, headings in new.items()}


class DesignState(CourseAgentState):
    """Alt ajanlardan dönen taslakları ve gözlemleri checkpoint'te taşır."""

    # Deepagents 0.7.43, task'a özel olmayan kanalları kopyalar ve değişenleri Command ile geri yazar.
    # Böylece taslaklar sahip onayı beklerken de aynı kalıcı thread üzerinde kalır.
    toc_entries: Annotated[list[dict], merge_sightings]
    outline_headings_by_url: Annotated[dict[str, list[str]], merge_outlines]
    brief: NotRequired[dict]
    source: NotRequired[dict[str, str]]
    learner_model: NotRequired[str]
    scope_report: NotRequired[dict]
    curriculum: NotRequired[dict | None]
    previous_curriculum: NotRequired[dict]
    learner_feedback: NotRequired[str]
    proposal_count: NotRequired[int]


def load_skill_prompt(path: Path) -> str:
    """YAML başlığını doğrular ve tek amaçlı alt ajana yalnız beceri metnini verir."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        raise ValueError(f"Beceri dosyası bulunamadı: {path}") from None

    try:
        if not lines or lines[0].strip() != "---":
            raise ValueError
        end = lines.index("---", 1)
        metadata = yaml.safe_load("\n".join(lines[1:end]))
        body = "\n".join(lines[end + 1:]).strip()
        if not isinstance(metadata, dict) or not body or not all(
            isinstance(metadata.get(key), str) and metadata[key].strip()
            for key in ("name", "description")
        ):
            raise ValueError
    except (ValueError, yaml.YAMLError):
        raise ValueError(f"Beceri dosyasının frontmatter alanı geçersiz: {path}") from None
    return body


@tool
def read_design_inputs(runtime: ToolRuntime) -> dict:
    """Kurs özeti, kaynak, öğrenci modeli, kapsam, önceki öneri ve geri bildirimi veri olarak döndürür."""
    state = runtime.state
    return {
        "brief": state["brief"],
        "source": state["source"],
        "learner_model": state.get("learner_model", ""),
        "scope_report": state.get("scope_report"),
        "previous_curriculum": state.get("previous_curriculum"),
        "learner_feedback": state.get("learner_feedback"),
    }


@tool
def report_scope(report: ScopeReport, runtime: ToolRuntime) -> str | Command:
    """Kapsam raporunu, görülen sayfalar ve başlıklardan alınan kanıtıyla kaydeder."""
    state = runtime.state
    entries = state.get("toc_entries", [])
    pages = {(item["section"], item["title"], item["url"]) for item in entries}
    outlines = state.get("outline_headings_by_url", {})
    for item in report.covered:
        if any((page.section, page.title, page.url) not in pages for page in item.pages):
            return "Kapsanan sayfaların bölüm, başlık ve URL değerleri get_toc çıktısıyla eşleşmeli."
        urls = {page.url for page in item.pages}
        headings = {entry["title"] for entry in entries if entry["url"] in urls}
        headings.update(heading for url in urls for heading in outlines.get(url, []))
        if not set(item.evidence) <= headings:
            return "Kanıt olarak yalnız belirtilen sayfalarda get_toc ve page_outline ile görülen başlıkları kullan."

    merged = report.model_dump(mode="json")
    if previous := state.get("scope_report"):
        changed = {item.topic for item in [*report.covered, *report.missing]}
        for field in ("covered", "missing"):
            merged[field] = [item for item in previous[field] if item["topic"] not in changed] + merged[field]
    get_stream_writer()({
        "stage": "discovery",
        "text": f"Kapsam raporu hazır: {len(merged['covered'])} konu var, {len(merged['missing'])} konu yok",
    })
    return Command(update={
        "scope_report": merged,
        "curriculum": None,
        "messages": [ToolMessage(name="report_scope", tool_call_id=runtime.tool_call_id, content="ok")],
    })


def _unify_term_spelling(curriculum: Curriculum) -> Curriculum:
    """Başlık ve açıklamalardaki DAG/Dag gibi yazım farklarını sözlükteki terime eşitler.

    Yalnız biri tamamen büyük harfli olan yazımlar değişir; düz küçük harfli
    sözcükler, kod parçaları, URL'ler ve konu eşlemesinde kullanılan metinler kalır.
    """
    terms = {entry.term.casefold(): entry.term for entry in curriculum.glossary}
    # Kod parçası ve URL bütün olarak eşleşip aynen kalır; uzun terim kısasından önce denenir.
    names = "|".join(map(re.escape, sorted(terms, key=len, reverse=True)))
    pattern = re.compile(rf"`[^`]*`|https?://\S+|(?<!\w)({names})(?![\w(])", re.IGNORECASE)

    def spell(match: re.Match) -> str:
        """Eşleşen yazımın yerine, gerekiyorsa sözlükteki yazımı verir."""
        if match[1] is None:
            return match[0]
        found, term = match[0], terms.get(match[0].casefold(), match[0])
        return term if not found.islower() and (found.isupper() or term.isupper()) else found

    result = curriculum.model_copy(deep=True)
    for module in result.modules:
        module.title, module.summary = pattern.sub(spell, module.title), pattern.sub(spell, module.summary)
        for lesson in module.lessons:
            lesson.title, lesson.objective = pattern.sub(spell, lesson.title), pattern.sub(spell, lesson.objective)
    for entry in result.glossary:
        entry.explanation = pattern.sub(spell, entry.explanation)
    return result


@tool
def submit_curriculum(curriculum: Curriculum, runtime: ToolRuntime) -> str | Command:
    """Kapsanan her konunun bir modülde yer aldığını veya gerekçeyle ertelendiğini doğrular.

    Raporun sayfalarından en az biri modülde kullanıldığında konu müfredatta
    sayılır. Ortak sayfa, ona bağlı tüm konuları kapsar. Erteleme konu
    metni üzerinden eşleşir. Tutarsızlık varsa taslağı değiştirmeden
    modele düzeltmesi gereken sayfaları, modülleri veya konu adlarını bildirir.
    """
    report = runtime.state.get("scope_report")
    if report is None:
        return "Önce kaynak keşfi ile bir kapsam raporu oluştur."
    covered = {}
    for item in report["covered"]:
        covered.setdefault(item["topic"], set()).update(page["url"] for page in item["pages"])
    allowed = set().union(*covered.values())
    urls = {url for module in curriculum.modules for url in module.page_urls}
    if any(not module.page_urls for module in curriculum.modules) or not urls <= allowed:
        return "Her modül yalnız kapsam raporundaki kapsanan sayfalardan URL içermeli."
    if any(entry.source_url not in urls for entry in curriculum.glossary):
        return "Sözlük kaynakları müfredattaki modül sayfalarına ait olmalı."

    included = {topic for topic, pages in covered.items() if pages & urls}
    deferred = {item.topic for item in curriculum.deferred}
    errors = []
    for topic in sorted(covered.keys() - included - deferred):
        pages = ", ".join(sorted(covered[topic]))
        errors.append(f"Müfredatta veya ertelenenlerde «{topic}» eksik. Konunun sayfaları ({pages}).")
    if unknown := deferred - covered.keys():
        errors.append(
            f"Eşleşmeyen ertelemeler ({', '.join(sorted(unknown))}). "
            f"Geçerli konular ({', '.join(sorted(covered)) or 'yok'})."
        )
    for topic in sorted(included & deferred):
        matches = [
            f"«{module.title}» ({url})"
            for module in curriculum.modules
            for url in module.page_urls
            if url in covered[topic]
        ]
        remove_pages = "bu sayfayı modülden çıkar" if len(matches) == 1 else "bu sayfaları ilgili modüllerden çıkar"
        errors.append(
            f"«{topic}» hem müfredatta hem ertelenenlerde. Modül ve sayfa eşleşmeleri ({', '.join(matches)}). "
            f"Ertelemek istiyorsan {remove_pages} ya da konuyu ertelenenlerden çıkar."
        )
    if errors:
        return " ".join([*errors, "Müfredatı düzeltip yeniden gönder."])

    lessons = sum(len(module.lessons) for module in curriculum.modules)
    text = f"Müfredat yazıldı: {len(curriculum.modules)} modül, {lessons} ders"
    if deferred:
        text += f", {len(deferred)} konu sonraki adıma kaldı"
    get_stream_writer()({"stage": "curriculum", "text": text})
    return Command(update={
        "curriculum": _unify_term_spelling(curriculum).model_dump(mode="json"),
        "messages": [ToolMessage(name="submit_curriculum", tool_call_id=runtime.tool_call_id, content="ok")],
    })


report_scope.handle_validation_error = "Kapsam raporunu geçerli alanlarla yeniden gönder."
submit_curriculum.handle_validation_error = "Müfredatı geçerli alanlarla yeniden gönder."


@tool
def propose_curriculum(runtime: ToolRuntime) -> str | ToolMessage:
    """Öğrencinin onayladığı rapor ve müfredatı kaydeder ve kursu onaylar."""
    state = runtime.state
    if state.get("proposal_count", 0) > MAX_PROPOSALS:
        return PROPOSAL_LIMIT
    report = state.get("scope_report")
    if report is not None and not report["covered"]:
        return NO_COVERAGE
    if not state.get("curriculum") or report is None:
        return "Önce kapsam raporunu ve müfredatı ilgili alt ajanlarla kaydet."

    # Bağlam çalıştırıcıdan gelir, checkpoint veya araç şemasına yazılmaz.
    run = runtime.config["configurable"]
    ctx = run["__learner_context"]
    course_id = run["course_id"]
    with psycopg.connect(get_pg_dsn()) as conn:
        args = (conn, ctx.learner_id, course_id)
        repo.save_curriculum(*args, Curriculum.model_validate(state["curriculum"]))
        repo.save_scope_report(*args, ScopeReport.model_validate(state["scope_report"]))
        repo.approve_course(*args)
    return ToolMessage(name="propose_curriculum", tool_call_id=runtime.tool_call_id, content="ok", artifact=True)


class NoFilesystemTools(AgentMiddleware):
    """Becerileri derlemede yüklenen tasarım ajanlarına dosya aracı eklemez."""

    name = "FilesystemMiddleware"


class ReviewCurriculum(HumanInTheLoopMiddleware):
    """Yerleşik HITL kararını tek öneri ve checkpoint'teki sayaçla sınırlar."""

    name = "HumanInTheLoopMiddleware"

    @staticmethod
    def _process_decision(decision, tool_call, config):
        """Ham geri bildirimi HITL mesajından durum güncellemesine taşır."""
        call, message = HumanInTheLoopMiddleware._process_decision(decision, tool_call, config)
        if decision["type"] == "reject":
            message.artifact = decision["message"]
        return call, message

    def after_model(self, state, runtime):
        """Araçları sıraya alır ve yalnız geçerli bir taslak için onay ister."""
        message = state["messages"][-1]
        selected = serialize_tool_calls(message, {"task", "propose_curriculum"})
        update = {"messages": [selected]} if selected is not message else {}
        if not isinstance(selected, AIMessage) or not selected.tool_calls:
            return update or None

        call = selected.tool_calls[0]
        if call["name"] == "task":
            if progress := DELEGATION_PROGRESS.get(call["args"].get("subagent_type")):
                stage, text = progress
                get_stream_writer()({"stage": stage, "text": text})
        elif call["name"] == "propose_curriculum":
            count = state.get("proposal_count", 0) + 1
            if count > MAX_PROPOSALS:
                return {"proposal_count": count, "messages": [selected, ToolMessage(
                    name="propose_curriculum", tool_call_id=call["id"], status="error", content=PROPOSAL_LIMIT,
                )]}
            if state.get("curriculum") and (state.get("scope_report") or {}).get("covered"):
                # HITL interrupt'ı burada durur. Sayaç karar işlenince ilerler.
                review = super().after_model({**state, "messages": [selected.model_copy()]}, runtime)
                update.update(review)
                if isinstance(rejected := review["messages"][-1], ToolMessage):
                    update["learner_feedback"] = rejected.artifact
                    update["previous_curriculum"] = state["curriculum"]
                    update["curriculum"] = None
            update["proposal_count"] = count
        return update or None


@before_model(can_jump_to=["end"])
def stop_after_proposal(state, runtime):
    """Onayda, öneri sınırında veya boş kapsamda modeli yeniden çağırmaz."""
    message = state["messages"][-1]
    report = state.get("scope_report")
    if (report is not None and not report["covered"]) or state.get("proposal_count", 0) > MAX_PROPOSALS or (
        isinstance(message, ToolMessage) and message.name == "propose_curriculum" and message.artifact is True
    ):
        return {"jump_to": "end"}
    return None


@after_model
def serialize_design_submission(state, runtime):
    """Rapor ve müfredat yazılarını paralel araç çağrılarından ayırır."""
    message = state["messages"][-1]
    edited = serialize_tool_calls(message, {"report_scope", "submit_curriculum"})
    return {"messages": [edited]} if edited is not message else None


def build_design_agent(llm, checkpointer):
    """Tasarım grafiğini iki uzman alt ajan ve insan onayıyla kurar."""
    if DESIGN_SYSTEM_PROMPT is None:
        raise RuntimeError("Kurs tasarım ajanının sistem prompt'u bulunamadı.")
    backend = ReadOnlyFilesystemBackend(root_dir=COURSE_AGENT_DIR, virtual_mode=True)
    specs: list[SubAgent] = [
        SubAgent(
            name=name, description=description, system_prompt=load_skill_prompt(SKILL_PATHS[skill]),
            tools=[read_design_inputs, *tools], model=llm,
            middleware=[NoFilesystemTools(), serialize_design_submission],
            interrupt_on={},
        )
        for name, description, skill, tools in (
            ("kaynak-kesifcisi", "Dokümanda bulunan ve bulunmayan konuları raporlar.", "kapsam-raporu",
             [get_toc, page_outline, report_scope]),
            ("mufredat-tasarimcisi", "Kapsam raporundan müfredat ve sözlük yazar.", "mufredat",
             [submit_curriculum]),
        )
    ]
    review = {"propose_curriculum": {"allowed_decisions": ["approve", "reject"]}}
    return create_deep_agent(
        model=llm, tools=[propose_curriculum], system_prompt=DESIGN_SYSTEM_PROMPT,
        subagents=specs, backend=backend, state_schema=DesignState, checkpointer=checkpointer,
        interrupt_on=review,
        middleware=[
            NoFilesystemTools(),
            # Varsayılan genel amaçlı alt ajanı, yalnız bu iki spec'i kullanan bağla değiştir.
            SubAgentMiddleware(backend=backend, subagents=specs, state_schema=DesignState),
            ReviewCurriculum(interrupt_on=review), stop_after_proposal,
        ],
    )


def first_design_message(model: LearnerModel, brief: CourseBrief, docs_url: str) -> str:
    """Öğrenci modeli ve etiketlerden arındırılmış brief'i sunucu kaynağıyla birleştirir."""
    parts = learner_prompt_parts(model)
    parts.append(f"<kurs_ozeti>{strip_prompt_tags(brief.model_dump_json())}</kurs_ozeti>")
    parts.append(f"Kaynak (sunucu): {brief.source_slug} {docs_url}")
    return "\n\n".join(parts)
