"""Ders yazarının araçlarını, salt okunur becerilerini ve bitişini bağlar."""

from pathlib import Path

from langchain.agents.middleware import after_model, before_model
from langchain_core.messages import ToolMessage

from dokuders.agents.course.agent import (
    FilesystemMiddleware,
    NoSubagents,
    ReadOnlyFilesystemBackend,
    create_deep_agent,
    serialize_tool_calls,
)
from dokuders.agents.lesson.tools import (
    LessonRun,
    get_lesson_inputs,
    search_docs,
    submit_lesson,
)
from dokuders.teaching_notes import mount_notes

try:
    from dokuders.agents.lesson.prompts import LESSON_SYSTEM_PROMPT
except ModuleNotFoundError as error:
    if error.name != "dokuders.agents.lesson.prompts":
        raise
    LESSON_SYSTEM_PROMPT = None

LESSON_AGENT_DIR = Path(__file__).parent
# Dört beceri okuması, ders girdileri, aramalar ve teslim tekrarları model/araç adımlarını tüketir.
LESSON_RECURSION_LIMIT = 60


@after_model
def serialize_lesson_submission(state, runtime):
    """Teslimi diğer araçlardan ayırır, arama sonuçları hazırken doğrular."""
    message = state["messages"][-1]
    edited = serialize_tool_calls(message, {"submit_lesson"})
    return {"messages": [edited]} if edited is not message else None


@before_model(can_jump_to=["end"])
def stop_after_submit(state, runtime):
    """Kabul edilen ders tesliminden sonra modeli yeniden çağırmaz."""
    message = state["messages"][-1]
    if isinstance(message, ToolMessage) and message.name == "submit_lesson" and message.artifact is not None:
        return {"jump_to": "end"}
    return None


def build_lesson_agent(llm, notes=None):
    """Tek ders çalışması için checkpoint kullanmayan bir ajan kurar."""
    if create_deep_agent is None or LESSON_SYSTEM_PROMPT is None:
        raise RuntimeError("Ders yazarı sunucuda hazır değil.")
    backend, note_middleware = mount_notes(ReadOnlyFilesystemBackend(root_dir=LESSON_AGENT_DIR, virtual_mode=True), notes)
    files = ["read_file", "write_file", "edit_file"] if notes is not None else ["read_file"]
    return create_deep_agent(
        model=llm, tools=[get_lesson_inputs, search_docs, submit_lesson], subagents=[],
        system_prompt=LESSON_SYSTEM_PROMPT, skills=["/skills/"], backend=backend,
        context_schema=LessonRun,
        middleware=[
            FilesystemMiddleware(backend=backend, tools=files),
            *note_middleware,
            NoSubagents(), serialize_lesson_submission, stop_after_submit,
        ],
    )
