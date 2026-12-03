"""Ders sohbetinin kaynak araçlarını ve sunucunun seçtiği ipucu modunu kurar."""

import re
from pathlib import Path
from typing import Literal, NotRequired

from deepagents.backends import StateBackend
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from dokuders.agents.course.design import load_skill_prompt
from dokuders.agents.lesson.tools import (
    LessonRun,
    code_names,
    marked_code,
    search_approved_pages,
)
from dokuders.config import DISTANCE_THRESHOLD
from dokuders.lessons.schemas import LessonContent, public_view
from dokuders.teaching_notes import mount_notes

_SKILLS = Path(__file__).parent
_FILE_NAMES = re.compile(
    r"\b[\w./-]+\.(?:txt|csv|tsv|jsonl?|parquet|orc|avro|xml|ya?ml|md|py|ipynb|scala|sql|log|pdf|html?|sh|zip)"
    r"(?![\w./-]|\s*\()",
    re.I,
)
_HINT_CORRECTION = HumanMessage(content=(
    "Bu cevap alıştırmayla ilgili bir ipucuysa tek soru sor ya da tek bir noktaya yönlendir. "
    "İpucu tek cümle olsun ve en fazla bir kod adı içersin. "
    "İki eylemi \"ve\", \"ardından\" veya \"-ıp/-ip\" ile bile birleştirme. "
    "Öğrenci çözümü istediyse şu cümleyle başla: \"Alıştırmayı gönderdikten sonra tam açıklamayı konuşabiliriz.\" "
    "Başka bir soruya cevap veriyorsa aynı cevabı tekrar gönder."
))
# Tek adım yerine bir çözüm sırası anlatıldığını gösteren bağlaçlar.
_SEQUENCE = re.compile(r"\b(?:ardından|daha sonra|sonrasında|son olarak|en sonda)\b|,\s*sonra\b", re.IGNORECASE)
_HINT_REFUSAL = re.compile(r"\b(?:tam açıklama|tam kod|çözüm kodu)", re.IGNORECASE)
ChatMode = Literal["ipucu", "normal"]


def lesson_chat_context(content: LessonContent, objective: str, glossary: list[dict], learner_model: str) -> dict:
    """Cevap anahtarındaki alanlar olmadan ders özetini ve alıştırma sorusunu kurar."""
    view = public_view(content)
    summary_fields = {"explanation": "markdown", "quiz": "question", "code": "predict_prompt", "exercise": "prompt"}
    return {
        "title": view["title"], "objective": objective, "summary": view["summary"],
        "blocks": [
            {"type": block["type"], summary_fields[block["type"]]: block[summary_fields[block["type"]]]}
            for block in view["blocks"]
        ],
        "glossary": [{key: entry[key] for key in ("term", "explanation", "source_url")} for entry in glossary],
        "learner_model": learner_model,
    }


@tool
def get_lesson_context(runtime: ToolRuntime[LessonRun]) -> dict:
    """Ders özetini, alıştırmayı, sözlüğü, öğrenci modelini ve varsa gönderim sonucunu ver."""
    return runtime.context.inputs


@tool(response_format="content_and_artifact")
def search_lesson_sources(query: str, runtime: ToolRuntime[LessonRun], k: int = 5) -> tuple[list[dict], list[dict]]:
    """Önce geçerli modülde olmak üzere kursun onaylı doküman parçalarını ara."""
    hits = [
        {
            "url": hit.url, "heading": hit.heading, "text": hit.text, "distance": hit.distance,
            "relevant": hit.distance is not None and (hit.distance <= DISTANCE_THRESHOLD or hit.heading_match),
        }
        for hit in search_approved_pages(runtime.context, query, k)
    ]
    return hits, [{"url": hit["url"], "heading": hit["heading"]} for hit in hits if hit["relevant"]]


class ChatState(AgentState):
    """Her model adımının sunucudan aldığı sohbet modunu taşır."""

    chat_mode: NotRequired[ChatMode]


class HintModeMiddleware(AgentMiddleware[ChatState]):
    """İpucu yönergesini yalnız açık alıştırmada model girdisine ekler."""

    state_schema = ChatState

    def __init__(self, mode: ChatMode):
        """Sunucunun belirlediği moda göre ipucu becerisini yükler."""
        self.mode = mode
        self.hint = SystemMessage(content=load_skill_prompt(_SKILLS / "ipucu" / "SKILL.md")) if mode == "ipucu" else None

    def before_model(self, state, runtime):
        """Checkpoint'teki eski mod yerine isteğin güncel modunu kaydeder."""
        return {"chat_mode": self.mode}

    def wrap_model_call(self, request, handler):
        """Eski araç çağrılarını modelden çıkarır ve gerekirse ipucu mesajını ekler."""
        start = _turn_start(request.messages)
        history = [
            message for message in request.messages[:start]
            if isinstance(message, HumanMessage) or _completed_answer(message)
        ]
        messages = [*history, *request.messages[start:]]
        hint_mode = request.state["chat_mode"] == "ipucu"
        if hint_mode:
            # before_model durumu yazar. Geçici sistem mesajı checkpoint'e girmesin.
            messages.insert(0, self.hint)
        response = handler(request.override(messages=messages))
        answer = response.result[-1]
        if hint_mode and isinstance(answer, AIMessage) and not (answer.tool_calls or answer.invalid_tool_calls):
            prompt = " ".join(
                block["prompt"] for block in request.runtime.context.inputs.get("blocks", [])
                if block["type"] == "exercise"
            )
            names = code_names(_FILE_NAMES.sub(" ", "\n".join(marked_code(answer.text))))
            several = len(names - set(re.findall(r"\b\w+\b", prompt))) > 1
            if several or _SEQUENCE.search(answer.text) or _HINT_REFUSAL.search(answer.text):
                retry = handler(request.override(messages=[*messages, answer, _HINT_CORRECTION], tools=[]))
                revised = retry.result[-1]
                if isinstance(revised, AIMessage) and not (revised.tool_calls or revised.invalid_tool_calls):
                    return retry
        return response

    def after_agent(self, state, runtime):
        """Son cevaba yalnız bu turda bulunan ilgili kaynakları ve kullanılan modu bağlar."""
        messages = state["messages"]
        answer = messages[-1]
        if not isinstance(answer, AIMessage) or answer.tool_calls:
            return None
        start = _turn_start(messages)
        refs = {
            (source["url"], source["heading"]): source
            for message in messages[start + 1:]
            if isinstance(message, ToolMessage) and message.name == "search_lesson_sources"
            for source in message.artifact or []
        }
        return {"messages": [answer.model_copy(update={"response_metadata": {
            **answer.response_metadata, "chat_mode": state["chat_mode"], "sources": list(refs.values()),
        }})]}


def _turn_start(messages) -> int:
    """Geçmişi mevcut turun öğrenci mesajından ayırır."""
    return max(index for index, message in enumerate(messages) if isinstance(message, HumanMessage))


def _completed_answer(message) -> bool:
    """Araç çağrısı içermeyen, tamamlanmış bir öğrenci cevabını tanır."""
    return isinstance(message, AIMessage) and "chat_mode" in message.response_metadata and bool(message.text)


def build_chat_agent(model, checkpointer, mode: ChatMode, notes=None):
    """Dosya araçları olmadan ders bağlamı ve kaynak araması sunan ajanı kurar."""
    _, note_middleware = mount_notes(StateBackend(), notes)
    return create_agent(
        model=model, tools=[search_lesson_sources, get_lesson_context],
        system_prompt=load_skill_prompt(_SKILLS / "ders-sohbeti" / "SKILL.md"),
        middleware=[HintModeMiddleware(mode), *note_middleware], checkpointer=checkpointer, context_schema=LessonRun,
    )


def chat_messages(messages) -> list[dict]:
    """Checkpoint'ten yalnız öğrenci metnini ve tamamlanmış ajan cevaplarını gösterir."""
    turns = []
    for message in messages:
        if isinstance(message, HumanMessage):
            turns.append({
                "role": "user", "content": message.text,
                "sources": [], "mode": message.additional_kwargs.get("chat_mode", "normal"),
            })
        elif _completed_answer(message):
            turns.append({
                "role": "assistant", "content": message.text, "sources": message.response_metadata["sources"],
                "mode": message.response_metadata["chat_mode"],
            })
    return turns
