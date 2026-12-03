"""Rota taslağını kayıtlı kaynak ve bu görüşmenin TOC kanıtıyla doğrular."""

from typing import Literal

from langchain.tools import ToolRuntime, tool
from langchain_core.messages import ToolMessage
from langgraph.config import get_stream_writer
from langgraph.types import Command

from dokuders.agents.course import tools as course_tools
from dokuders.agents.course.design import MAX_PROPOSALS
from dokuders.lessons.schemas import LearningPath

PATH_PROPOSAL_LIMIT = "Bu çalışmada en fazla üç rota önerisi sunulabilir."


@tool
def ask_learner(
    question: str, options: list[str], suggested: int, why: str,
    stage: Literal["intent", "scope"], runtime: ToolRuntime,
) -> str | Command:
    """Öğrenciye iki ile dört seçenekli tek bir niyet veya kapsam sorusu sorar.

    Önerilen seçeneği sıfır tabanlı indeksle ve gerekçeyi Türkçe ver.
    Tamamlanan cevaplar checkpoint'te tutulur ve rota önerisi yenilense
    bile üç soruluk sınır korunur. Dolan sınır yeni kesinti açmaz.
    """
    if runtime.state.get("question_count", 0) >= 3:
        return "Üç soruluk rota sınırı doldu; eldeki cevaplarla rotayı yaz."
    return course_tools.ask_learner.func(question, options, suggested, why, stage, runtime)


@tool
def submit_path(path: LearningPath, runtime: ToolRuntime) -> str | Command:
    """Doğrulanan rotayı öğrenci onayına sunulmak üzere checkpoint durumuna yazar.

    Her odak aşamanın kaynağına ve TOC'tan dönen bölüm, başlık ve URL
    dörtlüsüne bağlanır. Öğrenci cevapları modelin yazdığı taslaktan
    alınmaz. Geçersiz teslimler öneri hakkını tüketmez.
    """
    count = runtime.state.get("proposal_count", 0)
    if count >= MAX_PROPOSALS:
        return PATH_PROPOSAL_LIMIT
    sources = {item["slug"] for item in course_tools.list_sources()}
    if any(stage.source_slug not in sources for stage in path.stages):
        return "Her aşama için list_sources ile bulunan kayıtlı bir kaynak kullan."
    seen = {
        (item["source_slug"], item["section"], item["title"], item["url"])
        for item in runtime.state.get("toc_entries", [])
    }
    if any(
        focus.source_slug != stage.source_slug
        or (focus.source_slug, focus.section, focus.title, focus.url) not in seen
        for stage in path.stages for focus in stage.focus
    ):
        return "Odak girdileri aşamanın kaynağına ve bu görüşmedeki get_toc çıktısına birebir uymalı."

    data = path.model_dump(mode="json")
    data["answers"] = runtime.state.get("grilling_answers", [])
    proposal = LearningPath.model_validate(data)
    get_stream_writer()({"stage": "path", "text": f"Rota yazıldı: {len(path.stages)} aşama"})
    return Command(update={
        "proposal": proposal.model_dump(mode="json"),
        "proposal_count": count + 1,
        "messages": [ToolMessage(name="submit_path", tool_call_id=runtime.tool_call_id, content="ok", artifact=True)],
    })


submit_path.handle_validation_error = "Rota önerisini geçerli alanlarla yeniden gönder."
