"""Rota görüşmesini, beceri erişimini ve öneri kararını tek grafikte bağlar."""

from pathlib import Path
from typing import NotRequired

from deepagents import FilesystemMiddleware, create_deep_agent
from langchain.agents.middleware import after_model, before_model
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.types import interrupt

from dokuders.agents.course.agent import (
    CourseAgentState,
    NoSubagents,
    ReadOnlyFilesystemBackend,
    first_message,
    serialize_tool_calls,
)
from dokuders.agents.course.design import MAX_PROPOSALS
from dokuders.agents.course.tools import get_toc, list_sources, page_outline
from dokuders.agents.path.prompts import SYSTEM_PROMPT
from dokuders.agents.path.tools import ask_learner, submit_path
from dokuders.memory import LearnerModel, strip_prompt_tags

PATH_AGENT_DIR = Path(__file__).parent


class PathAgentState(CourseAgentState):
    """Kurs görüşmesinin TOC ve cevap durumuna taslak ile onay alanlarını ekler."""

    learner_goal: NotRequired[str]
    proposal: NotRequired[dict | None]
    proposal_count: NotRequired[int]
    approved_path: NotRequired[dict]
    last_action: NotRequired[dict]


@after_model
def serialize_path_tools(state, runtime):
    """Soru ve öneriyi tek araca ayırır, önceki keşif sonuçlarını checkpoint'e bırakır."""
    message = state["messages"][-1]
    selected = serialize_tool_calls(message, {"ask_learner", "submit_path"})
    calls = getattr(selected, "tool_calls", [])
    if len(calls) == 1 and calls[0]["name"] == "submit_path":
        get_stream_writer()({"stage": "path", "text": "Rota yazılıyor"})
    return {"messages": [selected]} if selected is not message else None


@before_model(can_jump_to=["end"])
def stop_after_proposal(state, runtime):
    """Doğrulanmış taslak kaydedildikten sonra karar için tek kesinti açar.

    Onaydan veya üçüncü retten sonra model tekrar çağrılmaz. İlk iki
    rette geri bildirim etiketli öğrenci verisi olarak görüşmeye eklenir.
    """
    message = state["messages"][-1]
    if not (isinstance(message, ToolMessage) and message.name == "submit_path" and message.artifact is True):
        return None
    number = state["proposal_count"]
    decision = interrupt({"type": "proposal", "proposal_number": number})
    if decision["type"] == "approve":
        return {"approved_path": state["proposal"], "jump_to": "end"}
    if decision["type"] != "reject":
        raise ValueError("Rota kararı geçersiz.")
    if number >= MAX_PROPOSALS:
        return {"proposal": None, "jump_to": "end"}

    feedback = strip_prompt_tags(decision["message"])
    return {"proposal": None, "messages": [HumanMessage(content=f"<rota_geri_bildirimi>{feedback}</rota_geri_bildirimi>")]}


def build_path_agent(llm, checkpointer):
    """Kursun kaynak araçlarını ve salt okunur beceri backend'ini rota grafiğine bağlar."""
    backend = ReadOnlyFilesystemBackend(root_dir=PATH_AGENT_DIR, virtual_mode=True)
    return create_deep_agent(
        model=llm, checkpointer=checkpointer, state_schema=PathAgentState,
        tools=[list_sources, get_toc, page_outline, ask_learner, submit_path],
        system_prompt=SYSTEM_PROMPT, backend=backend, skills=["/skills/"], subagents=[],
        middleware=[
            FilesystemMiddleware(backend=backend, tools=["read_file"]),
            NoSubagents(), serialize_path_tools, stop_after_proposal,
        ],
    )


def first_path_message(model: LearnerModel, goal: str, *, course_history: list[dict] | None = None) -> str:
    """Modeli, kurs geçmişini ve yeni rota hedefini ortak veri biçiminde verir.

    Rota görüşmesi başlangıçta tek bir doküman kaynağına bağlı değildir.
    Ders ilerlemesi, hangi aşamaların atlanabileceğine dair kayıtlı bağlam sağlar.
    """
    return first_message(model, goal, course_history=course_history)
