"""Kaynak keşfi, müfredat tasarımı ve öğrenci onayını tek grafikte yürütür."""

import asyncio
import re
from os.path import commonprefix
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
from pydantic import BaseModel, Field, field_validator

from dokuders.agents.course import prompts
from dokuders.agents.course import tools as course_tools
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
from dokuders.lessons.schemas import (
    BriefText,
    CourseBrief,
    CoveredTopic,
    Curriculum,
    ScopeReport,
    explain_errors,
)
from dokuders.memory import LearnerModel, strip_prompt_tags

DESIGN_SYSTEM_PROMPT = getattr(prompts, "DESIGN_SYSTEM_PROMPT", None)
SKILL_PATHS = {
    name: COURSE_AGENT_DIR / "subagent_skills" / name / "SKILL.md"
    for name in ("kapsam-raporu", "mufredat")
}
MAX_PROPOSALS = 3
MAX_SCOPE_REJECTIONS = 3
MAX_SCOPE_MATCHES = 15
SEARCH_TERMS_RULE = "search_terms için 1–4 terim yaz. Her terim 1–3 sözcük ve en az bir ASCII harf içermeli."
_UNCHECKED_NOTE = re.compile(r"«[^»]+»(?:, «[^»]+»)* kontrol edilemedi\.")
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


class DismissedHeading(BaseModel):
    """Konuya benzeyen bir başlığı ve neden kapsam dışında kaldığını belirtir."""

    url: BriefText
    heading: BriefText
    reason: BriefText

    @field_validator("reason")
    @classmethod
    def plain_reason(cls, reason: str) -> str:
        """Öğrenciye gösterilecek gerekçeyi tek satırda ve araç ayrıntılarından arındırılmış tutar."""
        reason = re.sub(
            r"`?\b(?:get_toc|page_outline|read_design_inputs|report_scope)\b`?(?:\s+(?:ve|ile)\b)?|\bquery\s*=",
            "", reason, flags=re.IGNORECASE,
        ).lstrip(" :,;")
        return " ".join(reason.split()) or "Konu kapsamına alınmadı."


class MissingTopicCheck(BaseModel):
    """Eksik olduğu düşünülen bir konunun başlık aramasını tarif eder."""

    topic: BriefText
    search_terms: list[BriefText] = Field(description=SEARCH_TERMS_RULE)
    dismissed: list[DismissedHeading]

    @field_validator("search_terms")
    @classmethod
    def validate_search_terms(cls, terms: list[str]) -> list[str]:
        """Arama terimlerinin sayısını ve sözcüklerini doğrular."""
        if not 1 <= len(terms) <= 4 or any(
            not 1 <= len(re.findall(r"\w+", term)) <= 3 or not re.search(r"[A-Za-z]", term) for term in terms
        ):
            raise ValueError(SEARCH_TERMS_RULE)
        return terms


class ScopeSubmission(BaseModel):
    """Araç girdisini saklanan kapsam raporundan ayrı tutar."""

    covered: list[CoveredTopic]
    missing: list[MissingTopicCheck]
    notes: str


# Aynı kökten gelen İngilizce sözcüklerin ortak başlangıçtan sonra alabileceği ekler.
_ENDINGS = {"", "e", "s", "es", "ed", "ing", "ning", "ting", "y", "ies"}
# İsim ekleri yalnız uzun köklerde sayılır; state ile station aynı sözcük değildir.
_NOUN_ENDINGS = _ENDINGS | {"ion", "ions", "ation", "ations"}


def _same_word(first: str, second: str) -> bool:
    """create, creating ve creation gibi aynı sözcüğün farklı biçimlerini eşleştirir."""
    shared = len(commonprefix([first, second]))
    return first == second or any(
        {first[cut:], second[cut:]} <= (_NOUN_ENDINGS if cut >= 5 else _ENDINGS) for cut in range(3, shared + 1)
    )


def _matches_terms(text: str, terms: list[str]) -> bool:
    """Bir terimin bütün sözcükleri aynı başlıkta geçiyorsa eşleştirir."""
    words = re.findall(r"\w+", text.casefold())
    for term in terms:
        tokens = re.findall(r"\w+", term.casefold())
        if tokens and all(any(_same_word(word, token) for word in words) for token in tokens):
            return True
    return False


def _entry_path(entry: dict) -> str:
    """TOC maddesinin alt sayfalarında kullanılacak bölüm yolunu kurar."""
    return " > ".join(filter(None, (entry["section"], entry["title"])))


def _parent_paths(section: str) -> set[str]:
    """Bölümün kendisini ve üst bölüm yollarını verir."""
    parts = section.split(" > ")
    return {" > ".join(parts[:depth]) for depth in range(1, len(parts) + 1)}


async def _check_missing_topics(
    state: dict, covered: list[CoveredTopic], missing: list[MissingTopicCheck], match_limit: int,
):
    """Kaynak dizinini ve öncelikli sayfaları okuyarak eksik konu kayıtlarını üretir."""
    source = state["source"]
    try:
        toc = await course_tools.call_mcp_tool("get_toc", url=source["docs_url"], query="", limit=10_000)
        raw_entries = toc["entries"]
    except Exception:
        return [], [item.topic for item in missing], [], [], {}

    entries = [
        {key: entry[key].strip() for key in ("section", "title", "url")} |
        {"summary": entry.get("summary", ""), "source_slug": source["slug"]}
        for entry in raw_entries
    ]
    seeds = [
        *state.get("brief", {}).get("scope_include", []),
        *(page.model_dump() for item in covered for page in item.pages),
        *(page for item in (state.get("scope_report") or {}).get("covered", []) for page in item["pages"]),
    ]
    seed_urls = {entry["url"] for entry in seeds}
    seed_titles = {entry["title"].casefold() for entry in seeds}
    sections = {entry["section"] for entry in seeds}
    peers = [entry for entry in entries if entry["section"] in sections]
    peer_paths = {_entry_path(entry) for entry in peers}
    parents = {section: _parent_paths(section) for section in {entry["section"] for entry in entries}}
    peer_children = [entry for entry in entries if parents[entry["section"]] & peer_paths]
    outlines = state.get("outline_headings_by_url", {})
    candidates = []
    priorities = {}
    for item in missing:
        dismissed_urls = {heading.url for heading in item.dismissed}
        direct = [
            entry for entry in entries
            if entry["url"] in dismissed_urls or any(
                _matches_terms(text, item.search_terms)
                for text in (entry["title"], entry["summary"], *outlines.get(entry["url"], []))
            )
        ]
        near = {_entry_path(entry) for entry in [*seeds, *direct]}
        ranked = {}
        for priority, group in enumerate((
            direct,
            # Aynı adlı sayfa başka bölümde de olabilir (ör. kütüphanenin kendi geliştirme belgesi).
            [entry for entry in entries if entry["url"] in seed_urls or entry["title"].casefold() in seed_titles],
            [entry for entry in entries if entry["section"] in sections or parents[entry["section"]] & near],
            peer_children,
        )):
            for entry in group:
                url = entry["url"]
                ranked.setdefault(url, priority)
                priorities[url] = min(priorities.get(url, priority), priority)
        candidates.append(ranked)

    # shortcut: Her çağrı en çok 25 yeni sayfa okur, geniş aramalarda önce doğrudan eşleşmelere bakar.
    selected = sorted((url for url in priorities if url not in outlines), key=priorities.__getitem__)[:25]
    slots = asyncio.Semaphore(8)

    async def read(url: str) -> list[str]:
        """Bir sayfanın yalnız başlıklarını ortak eşzamanlılık sınırıyla alır."""
        async with slots:
            result = await course_tools.call_mcp_tool("page_outline", url=url)
        return [heading["text"] for heading in result["headings"]]

    results = await asyncio.gather(*(read(url) for url in selected), return_exceptions=True)
    new_outlines = {url: result for url, result in zip(selected, results, strict=True) if isinstance(result, list)}
    outlines = outlines | new_outlines
    failed = set(selected) - new_outlines.keys()
    seen_urls = set(new_outlines)
    checked, unreadable, matches = [], [], []
    titles = {entry["url"]: entry["title"] for entry in entries}
    for item, ranked in zip(missing, candidates, strict=True):
        if ranked and not outlines.keys() & ranked.keys():
            unreadable.append(item.topic)
            continue
        dismissed = {(heading.url, heading.heading): heading.reason for heading in item.dismissed}
        excluded, found = {}, []
        for index, entry in enumerate(entries):
            url, title, section = entry["url"], entry["title"], entry["section"]
            headings = outlines.get(url, []) if url in ranked or url in new_outlines else []
            for heading in dict.fromkeys([title, *headings]):
                if not _matches_terms(heading, item.search_terms):
                    continue
                if reason := dismissed.get((url, heading)):
                    # Aynı sayfa ve gerekçe için tek satır yeter (sayfa adı ile "Package ..." başlığı gibi).
                    excluded.setdefault((url, reason), f"«{title}» sayfasında «{heading}» kapsam dışında bırakıldı. {reason}")
                else:
                    found.append((len(found), item.topic, index, (
                        f"«{item.topic}» — {section or 'Kök bölüm'} / {title} ({url}) — «{heading}»"
                    )))
        matches.extend(found)
        # Öğrenciye en ilgili birkaç sayfa adı yeter, kalanlar sayıyla belirtilir.
        read_urls = [url for url in sorted(ranked, key=ranked.__getitem__) if url in outlines]
        seen_urls.update(read_urls)
        read_titles = list(dict.fromkeys(titles[url] for url in read_urls))
        more = [f"ve {len(read_titles) - 6} sayfa daha"] if len(read_titles) > 6 else []
        failures = [f"{count} sayfa açılamadı"] if (count := len(failed.intersection(ranked))) else []
        checked.append({
            "topic": item.topic,
            "checked": ["İçindekilerdeki bütün sayfa adları", *read_titles[:6], *more, *failures, *excluded.values()],
        })
    # Sınırlı listede her konunun ilk eşleşmeleri görünsün.
    matches.sort(key=lambda match: match[0])
    shown_entries = {index for _, _, index, _ in matches[:match_limit]}
    matches = [(topic, description) for _, topic, _, description in matches]
    seen = [
        {key: value for key, value in entry.items() if key != "summary"}
        for index, entry in enumerate(entries) if index in shown_entries or entry["url"] in seen_urls
    ]
    return checked, unreadable, matches, seen, new_outlines


def _covered_error(covered: list[CoveredTopic], entries: list[dict], outlines: dict[str, list[str]]) -> str | None:
    """Sayfa üçlülerinin ve kanıt başlıklarının aynı sayfalardan geldiğini doğrular."""
    pages = {(item["section"], item["title"], item["url"]) for item in entries}
    for item in covered:
        if any((page.section, page.title, page.url) not in pages for page in item.pages):
            return "Kapsanan sayfaların bölüm, başlık ve URL değerleri get_toc çıktısıyla eşleşmeli."
        urls = {page.url for page in item.pages}
        headings = {entry["title"] for entry in entries if entry["url"] in urls}
        headings.update(heading for url in urls for heading in outlines.get(url, []))
        if not set(item.evidence) <= headings:
            return "Kanıt olarak yalnız belirtilen sayfalarda get_toc ve page_outline ile görülen başlıkları kullan."
    return None


@tool
def report_scope(report: ScopeSubmission, runtime: ToolRuntime) -> str | Command:
    """Kapsanan konuların kanıtını ve eksik konuların İngilizce arama terimlerini doğrular."""
    state = runtime.state
    entries = state.get("toc_entries", [])
    outlines = state.get("outline_headings_by_url", {})
    previous = state.get("scope_report") or {"covered": [], "missing": [], "notes": ""}
    missing = report.missing
    # Alt ajanın mesajları her çağrıda yeniden başlar.
    match_rejections = sum(
        isinstance(message, ToolMessage) and message.name == "report_scope"
        and message.status == "error" and message.artifact == "scope_matches"
        for message in state.get("messages", [])
    )
    match_limit = MAX_SCOPE_MATCHES if match_rejections < MAX_SCOPE_REJECTIONS else 0
    updates = {}
    checked, unreadable, matches = [], [], []
    if missing:
        get_stream_writer()({"stage": "discovery", "text": "Eksik konuların başlıkları kontrol ediliyor"})
        checked, unreadable, matches, new_entries, new_outlines = asyncio.run(
            _check_missing_topics(state, report.covered, missing, match_limit),
        )
        entries = merge_sightings(entries, new_entries)
        outlines = outlines | new_outlines
        updates = {"toc_entries": new_entries, "outline_headings_by_url": new_outlines}

    error = _covered_error(report.covered, entries, outlines)
    rejecting_matches = bool(matches and match_limit)
    if rejecting_matches:
        extra = len(matches) - match_limit
        question = "\n".join(filter(None, [
            "Bu konular dokümanda var görünüyor. Başlık konuyu kısmen karşılasa da kapsama al. Yalnız kütüphanenin "
            "kendi geliştirme sayfasını ya da aynı sözcüğü başka anlamda kullanan başlığı gerekçesiyle dışarıda bırak.",
            *(description for _, description in matches[:match_limit]),
            f"ve {extra} eşleşme daha, daha belirli terim ver" if extra > 0 else "",
            "" if error else "Diğer konular kaydedildi, yalnız bu konuları yeniden gönder.",
        ]))
    if error:
        if not updates:
            return error
        return Command(update=updates | {"messages": [ToolMessage(
            name="report_scope", tool_call_id=runtime.tool_call_id, status="error",
            content="\n".join([error, question] if rejecting_matches else [error]),
            artifact="scope_matches" if rejecting_matches else None,
        )]})

    if matches:
        matching_topics = dict.fromkeys(topic for topic, _ in matches)
        checked = [item for item in checked if item["topic"] not in matching_topics]
        if not rejecting_matches:
            unreadable.extend(matching_topics)
    changed = {item.topic for item in [*report.covered, *missing]}
    seen_topics = {item.topic for item in report.covered} | {item["topic"] for item in checked}
    notes = [_UNCHECKED_NOTE.sub("", report.notes.strip() or previous.get("notes", "")).strip()]
    previous_notes = [re.findall(r"«([^»]+)»", note) for note in _UNCHECKED_NOTE.findall(previous.get("notes", ""))]
    for group in [*previous_notes, unreadable]:
        pending = [topic for topic in dict.fromkeys(group) if topic not in seen_topics]
        if pending:
            notes.append(", ".join(f"«{topic}»" for topic in pending) + " kontrol edilemedi.")
            seen_topics.update(pending)
    merged = {
        "covered": [
            *(item for item in previous["covered"] if item["topic"] not in changed),
            *(item.model_dump(mode="json") for item in report.covered),
        ],
        "missing": [*(item for item in previous["missing"] if item["topic"] not in changed), *checked],
        "notes": " ".join(filter(None, notes)),
    }
    if rejecting_matches:
        return Command(update=updates | {
            "scope_report": merged,
            "curriculum": None,
            "messages": [ToolMessage(
                name="report_scope", tool_call_id=runtime.tool_call_id, status="error", content=question,
                artifact="scope_matches",
            )],
        })
    get_stream_writer()({
        "stage": "discovery",
        "text": f"Kapsam raporu hazır: {len(merged['covered'])} konu var, {len(merged['missing'])} konu yok",
    })
    return Command(update=updates | {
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


report_scope.handle_validation_error = explain_errors(
    f"Kapsam raporunu geçerli alanlarla yeniden gönder. {SEARCH_TERMS_RULE}"
)
submit_curriculum.handle_validation_error = explain_errors("Müfredatı geçerli alanlarla yeniden gönder.")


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
