"""Her istek için kurs ajanını, skill erişimini ve checkpoint bağını kurar."""

from __future__ import annotations

from operator import add
from pathlib import Path
from typing import Annotated, NotRequired

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    after_model,
    before_model,
)
from langchain_core.messages import AIMessage, ToolMessage

from dokuders.agents.course.tools import (
    ask_learner,
    finish_grilling,
    get_toc,
    list_sources,
    page_outline,
)
from dokuders.memory import (
    LearnerModel,
    context_for_prompt,
    course_history_for_prompt,
    strip_prompt_tags,
)
from dokuders.teaching_notes import mount_notes

try:
    from deepagents import FilesystemMiddleware, create_deep_agent
    from deepagents.backends import FilesystemBackend
    from deepagents.backends.protocol import (
        DeleteResult,
        EditResult,
        FileUploadResponse,
        WriteResult,
    )
    from deepagents.graph import DeepAgentState
except ImportError:
    create_deep_agent = None
    FilesystemBackend = object
    DeepAgentState = AgentState

try:
    from dokuders.agents.course.prompts import SYSTEM_PROMPT
except ModuleNotFoundError as error:
    if error.name != "dokuders.agents.course.prompts":
        raise
    SYSTEM_PROMPT = None

COURSE_AGENT_DIR = Path(__file__).parent


class CourseAgentState(DeepAgentState):
    """Soru sayısını, gerçek cevapları ve TOC kapsamını mesajlardan bağımsız taşır."""

    question_count: NotRequired[int]
    grilling_answers: NotRequired[list[dict]]
    toc_entries: Annotated[list[dict], add]


class ReadOnlyFilesystemBackend(FilesystemBackend):
    """Ajanın skill dosyalarını ve paket içeriğini değişiklikten korur."""

    def write(self, file_path: str, content: str) -> WriteResult:
        """Tool ve middleware üzerinden dosya yazmayı engeller."""
        return WriteResult(error="Kurs ajanı dosya yazamaz.")

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        """Paket dosyalarını düzenlemeyi engeller."""
        return EditResult(error="Kurs ajanı dosya düzenleyemez.")

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        """Dosya yükleme üzerinden yeni içerik yazılmasını engeller."""
        return [FileUploadResponse(path=path, error="permission_denied") for path, _ in files]

    def delete(self, file_path: str) -> DeleteResult:
        """Sanal kökte dosya ve dizin silmeyi engeller."""
        return DeleteResult(error="Kurs ajanı dosya silemez.")


class NoSubagents(AgentMiddleware):
    """Deep Agents'ın varsayılan alt ajan middleware'i yerine araç eklemez."""

    name = "SubAgentMiddleware"


@before_model(can_jump_to=["end"])
def stop_after_finish(state, runtime):
    """Doğrulanmış brief döndüğünde bir sonraki model çağrısını atlar."""
    message = state["messages"][-1]
    if isinstance(message, ToolMessage) and message.name == "finish_grilling" and message.artifact is not None:
        return {"jump_to": "end"}
    return None


@after_model
def serialize_grilling_tools(state, runtime):
    """Soru ve bitirme adımlarını aynı anda başka tool çağrılarından ayırır.

    LangGraph paralel kesintileri farklı görevlerde bekletir. Tek çağrıya
    indirgemek, her HTTP cevabının yalnız bir bekleyen soruya karşılık
    gelmesini ve bitirme çağrısının grafiği kapatmasını sağlar.

    Args:
        state: Ajanın son model mesajını içeren durumu.
        runtime: LangGraph çalışma bağlamı.

    Returns:
        Gerekirse tek tool çağrısıyla değiştirilen model mesajı.
    """
    message = state["messages"][-1]
    edited = serialize_tool_calls(message, {"ask_learner", "finish_grilling"})
    return {"messages": [edited]} if edited is not message else None


def serialize_tool_calls(message, names: set[str]):
    """Belirtilen araçlardan önce gelen çağrıları tutar veya aracı tek başına bırakır."""
    if isinstance(message, AIMessage) and len(message.tool_calls) > 1:
        for index, call in enumerate(message.tool_calls):
            if call["name"] in names:
                calls = message.tool_calls[:index] or [call]
                extra = {key: value for key, value in message.additional_kwargs.items() if key != "tool_calls"}
                return message.model_copy(update={
                    "content": message.text, "tool_calls": calls, "invalid_tool_calls": [], "additional_kwargs": extra,
                })
    return message


def build_course_agent(llm, checkpointer, notes=None):
    """LLM ve checkpoint deposunu yalnız bu istek için kurs ajanına bağlar.

    Öğrencinin anahtarı taşıyan model, istemciler arasında paylaşılmaz.
    Skill kaynağı sanal kökte okunur ve backend paket yazılarını reddeder.

    Args:
        llm: Bu istekte kullanılacak LangChain sohbet modeli.
        checkpointer: Öğrenci türüne uygun LangGraph checkpoint deposu.
        notes: Bu öğrencinin salt okunur öğretme notu backend’i.

    Returns:
        Kurs görüşmesini çalıştıran derlenmiş LangGraph grafiği.

    Raises:
        RuntimeError: DeepAgents veya sistem prompt'u kurulmamışsa.
    """
    # Eksik ajan bağımlılıkları diğer API uçlarını engellememeli.
    if create_deep_agent is None:
        raise RuntimeError("DeepAgents kurs desteği sunucuda hazır değil.")
    if SYSTEM_PROMPT is None:
        raise RuntimeError("Kurs ajanının sistem prompt'u bulunamadı.")
    # Sanal kökte /skills/ fiziksel olarak paket içindeki skills dizinini gösterir.
    backend, note_middleware = mount_notes(ReadOnlyFilesystemBackend(root_dir=COURSE_AGENT_DIR, virtual_mode=True), notes)
    return create_deep_agent(
        model=llm, tools=[list_sources, get_toc, page_outline, ask_learner, finish_grilling], subagents=[],
        system_prompt=SYSTEM_PROMPT, skills=["/skills/"],
        backend=backend,
        middleware=[
            FilesystemMiddleware(backend=backend, tools=["read_file"]),
            *note_middleware, NoSubagents(), serialize_grilling_tools, stop_after_finish,
        ],
        state_schema=CourseAgentState, checkpointer=checkpointer,
    )


def first_message(
    model: LearnerModel, goal: str, source_slug: str | None = None, *, course_history: list[dict] | None = None,
) -> str:
    """Varsa öğrenci modeli ve kurs geçmişini hedef ve seçilen kaynakla birleştirir.

    Rota, kurs ve değerlendirme aynı mesaj biçimini kullanır. Kayıtlı
    geçmiş, öğrenci modeli bloğundan sonra ve yeni hedeften önce gelir.

    Args:
        model: Öğrencinin geçerli hakimiyet ve gözlem modeli.
        goal: Öğrencinin öğrenmek istediği konu.
        source_slug: Önceden seçilmiş doküman kaynağı varsa slug değeri.
        course_history: Öğrencinin varsa önceki kurs ve ilerleme özetleri.

    Returns:
        Kurs ajanına verilecek ilk öğrenci mesajı.
    """
    # Yalnız etkin profil bilgisi varsa öğrenci modeli bloğunu ekle.
    parts = learner_prompt_parts(model)
    if history_block := course_history_for_prompt(course_history or []):
        parts.append(history_block)
    parts.append(f"<ogrenci_istegi>{strip_prompt_tags(goal)}</ogrenci_istegi>")
    if source_slug is not None:
        parts.append(f"Seçilen kaynak (sunucu): {source_slug}")
    return "\n\n".join(parts)


def learner_prompt_parts(model: LearnerModel) -> list[str]:
    """İlk mesaja yalnız etkin öğrenci profili bağlamını ekler."""
    if model.concepts or any(item.status == "active" for item in model.observations):
        return [context_for_prompt(model)]
    return []
