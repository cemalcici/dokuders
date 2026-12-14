"""Ders yazarına çalışma girdilerini, kapsamlı aramayı ve teslimi sunar."""

import re
from _thread import LockType
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from keyword import iskeyword
from threading import Lock
from typing import Annotated

from langchain.tools import ToolRuntime, tool
from langchain_core.messages import ToolMessage
from langchain_postgres import PGVector
from pydantic import Field

from dokuders.config import DISTANCE_THRESHOLD, EMBEDDING_MODEL
from dokuders.lessons.schemas import (
    CodeBlock,
    ExerciseBlock,
    LessonContent,
    QuizBlock,
    explain_errors,
    rubric_lines,
)
from dokuders.rag.search import Hit, heading_matches, vector_search
from dokuders.rag.store import get_vectorstore

# Başlık eşleşmesi aranırken bakılan parça sayısı ve bu parçalar için gevşetilen uzaklık sınırı.
_SEARCH_POOL = 50
HEADING_DISTANCE = DISTANCE_THRESHOLD + 0.15
_BACKTICK_FENCE = re.compile(r"^[ \t]*`{3,}[^`\n]*$", re.MULTILINE)
_FENCE_LINE = re.compile(r"^(?:`{3,}|~{3,})")
_CODE_SPANS = re.compile(
    r"^[ \t]*((`|~)\2{2,})[^\n]*\n(.*?)^[ \t]*\1\2*[ \t]*(?=\n|$)|(?<!`)(`+)([^`\n]+)\4(?!`)",
    re.MULTILINE | re.DOTALL,
)
_CODE_NAMES = re.compile(r"\b[A-Za-z_]\w*\b")
_CALLS = re.compile(r"\b[A-Za-z_]\w*(?=\()")
_CODE_LITERALS = re.compile(r"""(["'])(?:\\.|(?!\1)[^\\\n])*\1""")
_RUBRIC_NAMES = re.compile(
    r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+|\b[A-Za-z_]\w*(?=\()|\b[A-Za-z]\w*(?:_|[A-Z])\w*\b",
)


def marked_code(text: str) -> list[str]:
    """Markdown kod parçalarını çit ve dil etiketi olmadan döndürür."""
    return [match[3] if match[1] else match[5] for match in _CODE_SPANS.finditer(text)]


def code_names(text: str) -> set[str]:
    """Kodda dizgeler, Python yorumları ve anahtar sözcükler dışındaki adları bulur."""
    code = re.sub(r"#[^\n]*", "", _CODE_LITERALS.sub(" ", text))
    return {name for name in _CODE_NAMES.findall(code) if not iskeyword(name)}


@dataclass
class LessonRun:
    """Girdileri ve aramada görülen kaynakları tek bir çalışmada tutar."""

    inputs: dict
    module_urls: list[str]
    fallback_urls: list[str]
    api_key: str = field(repr=False)
    model: str = EMBEDDING_MODEL
    progress: Callable[[], None] | None = None
    seen: list[dict] = field(default_factory=list)
    store: PGVector | None = field(default=None, init=False, repr=False)
    store_lock: LockType = field(default_factory=Lock, init=False, repr=False)
    exercise_nudges: int = field(default=0, init=False)


@dataclass
class LessonSubmission:
    """Doğrulanan dersi ve öğrenciye gösterilecek uyarlama gerekçesini taşır."""

    content: LessonContent
    adaptation_note: str | None


@tool
def get_lesson_inputs(runtime: ToolRuntime[LessonRun]) -> dict:
    """Ders planını, modül sayfalarını, sözlüğü, öğrenci modelini ve önceki ders sonuçlarını veri olarak ver."""
    return runtime.context.inputs


@tool
def search_docs(query: str, runtime: ToolRuntime[LessonRun], k: int = 6) -> list[dict]:
    """Önce bu modülde, gerekirse önceki modüllerde kaynak ara. İngilizce sorguyu tercih et.

    Bir modül kaynağında has_code doğruysa derse en az bir kod bloğu ekle.
    """
    run = runtime.context
    results = [
        {"url": hit.url, "heading": hit.heading, "text": hit.text, "has_code": bool(_BACKTICK_FENCE.search(hit.text))}
        for hit in search_approved_pages(run, query, k)
    ]
    run.seen.extend(results)
    return results


def search_approved_pages(run: LessonRun, query: str, k: int) -> list[Hit]:
    """Sorguyu bir kez vektörleştirir ve önce geçerli modülün izinli sayfalarını arar."""
    if k < 1:
        return []
    # shortcut: Bir çağrı en çok 20 parça döndürür, daha geniş tarama için ayrı sorgular kullanılır.
    k = min(k, 20)
    if run.progress:
        run.progress()
    current = list(dict.fromkeys(run.module_urls))
    fallback = list(dict.fromkeys(url for url in run.fallback_urls if url not in current))
    if not current and not fallback:
        return []
    with run.store_lock:
        if run.store is None:
            run.store = get_vectorstore(run.model, run.model, api_key=run.api_key)
    vector = run.store.embeddings.embed_query(query)
    results = []
    for urls in (current, fallback):
        remaining = k - len(results)
        if urls and remaining > 0:
            pool = vector_search(
                query, max(remaining, _SEARCH_POOL), metadata_filter={"url": {"$in": urls}},
                query_vector=vector, store=run.store,
            )
            matched = {hit.id: hit for hit in heading_matches(query, pool) if hit.distance <= HEADING_DISTANCE}
            results.extend(matched.get(hit.id, hit) for hit in pool[:remaining])
            # Başlığı sorguyla eşleşen en yakın iki parça, sıralamada geride kalsa da görünsün.
            results.extend([matched[hit.id] for hit in pool[remaining:] if hit.id in matched][:2])
    return results


def _meaningful_lines(text: str) -> list[str]:
    """Kod kanıtı sayılabilecek satırların boşluklarını birleştirir."""
    lines = []
    for raw in text.splitlines():
        words = raw.split()
        line = " ".join(words)
        if sum(map(len, words)) >= 4 and any(char.isalnum() for char in line) and not _FENCE_LINE.match(line):
            lines.append(line)
    return lines


@tool
def submit_lesson(
    content: LessonContent, runtime: ToolRuntime[LessonRun],
    adaptation_note: Annotated[str | None, Field(max_length=400, description="Dersin nasıl uyarlandığını Türkçe açıkla.")] = None,
) -> str | ToolMessage:
    """Dersi doğrula ve teslim et. Hata dönerse belirtilen alanı düzelt.

    Args:
        content: Yayımlanacak yapılandırılmış ders.
        runtime: Öğrenci girdilerini ve görülen kaynakları tutan araç bağlamı.
        adaptation_note: Öğrenci modeli veya önceki sonuçlar varsa Türkçe uyarlama gerekçesi.

    Returns:
        Düzeltilebilir hata metni veya doğrulanmış ders teslimi.
    """
    run = runtime.context
    # Kişiselleştirme verisi varsa öğrenciye bunun dersi nasıl etkilediğini göster.
    note = (adaptation_note or "").strip() or None
    if not note and (run.inputs.get("learner_model") or run.inputs.get("previous_lesson_results")):
        return "Öğrenci verisi varken Türkçe bir adaptation_note yaz."
    if note and len(note) > 400:
        return "adaptation_note en çok 400 karakter olmalı."

    # İçeriğe yalnız bu çalışmada görülen kaynakların eklenmesini sağla.
    seen = {(chunk["url"], chunk["heading"]) for chunk in run.seen}
    for index, block in enumerate(content.blocks, 1):
        if not block.sources or any((source.url, source.heading) not in seen for source in block.sources):
            return f"{index}. blokta görülmemiş kaynak var. Aramadaki URL ve başlığı aynen kullan."

    # Blok sayısı ve giriş sırası dersin öğrenci arayüzündeki akışını korur.
    counts = Counter(block.type for block in content.blocks)
    if not content.blocks or content.blocks[0].type != "explanation" or not (
        1 <= counts["explanation"] <= 3 and 1 <= counts["quiz"] <= 3
        and counts["exercise"] == 1 and counts["code"] <= 2
    ):
        return "Anlatımla başla. 1–3 anlatım, 1–3 quiz, tam 1 alıştırma ve en çok 2 kod bloğu yaz."
    if not counts["code"] and any(
        chunk["url"] in run.module_urls and _BACKTICK_FENCE.search(chunk["text"]) for chunk in run.seen
    ):
        return "Bu modülün görülen kaynaklarında kod var. En az bir kod bloğu ekle."

    glossary = {entry["term"].casefold() for entry in run.inputs["glossary"]}
    for index, block in enumerate(content.blocks, 1):
        if isinstance(block, CodeBlock):
            code = _meaningful_lines(block.code)
            if len(code) < 2:
                return f"{index}. blokta en az iki anlamlı kod satırı olmalı."
            sources = {(source.url, source.heading) for source in block.sources}
            evidence = {
                line
                for chunk in run.seen if (chunk["url"], chunk["heading"]) in sources
                for line in _meaningful_lines(chunk["text"])
            }
            if 5 * sum(line in evidence for line in code) < 4 * len(code):
                return f"{index}. bloktaki kod satırlarının en az %80'i kendi kaynaklarında geçmeli."
        # shortcut: Eski boş sözlükler ders teslimini engellemez, sözlük doldurulunca üyelik denetlenir.
        if glossary and isinstance(block, (QuizBlock, CodeBlock, ExerciseBlock)) and any(
            concept.casefold() not in glossary for concept in block.concepts
        ):
            return f"{index}. blok için yalnız kurs sözlüğündeki kavramları kullan."
        # shortcut: Gerekçelerin dili, çeldiriciler ve rubriğin anlamı becerilere bırakılır, anlamsal inceleme gerekirse değerlendirici ekle.
        if isinstance(block, QuizBlock):
            choices = {" ".join(option.text.casefold().split()) for option in block.options}
            if (
                not 3 <= len(block.options) <= 4 or not 0 <= block.correct_option < len(block.options)
                or len(choices) != len(block.options) or "" in choices
                or any(not option.explanation.strip() for option in block.options)
            ):
                return f"{index}. quiz için 3–4 farklı seçenek, tek doğru indeks ve her şık için Türkçe gerekçe yaz."
        if isinstance(block, ExerciseBlock):
            if not 2 <= len(rubric_lines(block.rubric)) <= 4:
                return f"{index}. blokta rubrik için ayrı satırlarda 2–4 kısa Türkçe ölçüt yaz."
    if sum(len(block.markdown.split()) for block in content.blocks if block.type == "explanation") > 600:
        return "Anlatım bloklarının toplamını 600 kelimeye indir."

    if counts["code"] and run.exercise_nudges < 2:
        exercise = next(block for block in content.blocks if isinstance(block, ExerciseBlock))
        rubric = exercise.rubric
        example = code_names("\n".join(block.code for block in content.blocks if isinstance(block, CodeBlock)))
        plain = _CODE_SPANS.sub(" ", rubric)
        names = code_names("\n".join([*marked_code(rubric), *_RUBRIC_NAMES.findall(plain)]))
        # İşaretsiz yalın adlar ancak örnekte de geçiyorsa kod adı sayılır.
        names.update(code_names(plain) & example)
        # Yalnız kaynakta çağrılan adlar adımdır; DataFrame gibi türler ve uydurulan değişkenler sayılmaz.
        names &= {name for chunk in run.seen for name in _CALLS.findall(chunk["text"])}
        if len(names) >= 2 and names <= example:
            run.exercise_nudges += 1
            message = "Alıştırmayı değiştir. Öğrenci kaynaklardan, ders kodunda çözülmemiş en az bir adım veya karar çıkarsın."
            # Yalnız kaynak kodunda çağrılan ve dersteki kodda geçmeyen adları, görülme sırasıyla öner.
            calls = _CALLS.findall("\n".join(code for chunk in run.seen for code in marked_code(chunk["text"])))
            alternatives = [name for name in dict.fromkeys(calls) if name not in example][:5]
            if alternatives:
                message += " Kaynaklardaki diğer kod adları: " + ", ".join(f"`{name}`" for name in alternatives) + "."
            return message

    return ToolMessage(
        content="ok", name="submit_lesson", tool_call_id=runtime.tool_call_id, artifact=LessonSubmission(content, note),
    )


submit_lesson.handle_validation_error = explain_errors(
    "Ders şemasını düzelt: anlatımla başla, her bloğa kaynak ekle ve alanları beklenen türde doldur. "
    "Quiz için 3–4 seçenek ve geçerli bir doğru indeks, quiz, kod ve alıştırma için sözlük kavramları kullan."
)
