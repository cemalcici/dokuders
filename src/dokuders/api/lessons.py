"""Ders üretimi, öğrenci görünümü ve ders içi etkileşimleri sunar."""

import logging
from contextlib import contextmanager
from dataclasses import replace
from threading import Thread
from typing import Annotated

from fastapi import APIRouter, HTTPException
from langchain_core.callbacks import BaseCallbackHandler
from langgraph.errors import GraphRecursionError
from pydantic import BaseModel, Field, StringConstraints

from dokuders import memory
from dokuders.agents.course.agent import learner_prompt_parts
from dokuders.agents.course.progress import ProgressBoard
from dokuders.agents.lesson.agent import LESSON_RECURSION_LIMIT, build_lesson_agent
from dokuders.agents.lesson.tools import LessonRun
from dokuders.api.courses import (
    _BACKGROUND_JOB_LIMIT, _design_workers, _design_workers_lock, learner_connection, model_errors,
)
from dokuders.api.learner import CurrentLearner, LearnerContext, make_llm
from dokuders.db import repo
from dokuders.lessons.schemas import CodeBlock, LessonContent, public_view
from dokuders.observability import traced_for

router = APIRouter(prefix="/courses")
logger = logging.getLogger(__name__)
lesson_progress = ProgressBoard()
_INTERRUPTED = "Ders üretimi yarıda kesildi. Tekrar deneyebilirsin."
_EXERCISE_NOTE = "Cevabın kaydedildi; değerlendirme yakında (F10)"
_Index = Annotated[int, Field(ge=0, strict=True)]
_Answer = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _LessonStepCounter(BaseCallbackHandler):
    """Çalışmada ulaşılan son LangGraph adımını tutar."""

    steps = 0

    def on_chain_start(self, serialized, inputs, *, metadata=None, **kwargs):
        """Aynı grafik adımındaki paralel araçları bir kez sayar."""
        if metadata:
            self.steps = max(self.steps, metadata.get("langgraph_step", 0))


class QuizRequest(BaseModel):
    """Quiz bloğunun ve seçilen şıkkın indekslerini taşır."""

    block_index: _Index
    chosen_option: _Index


class PredictionRequest(BaseModel):
    """Kod bloğunun indeksini ve açıklamadan önce yazılan tahmini taşır."""

    block_index: _Index
    prediction: _Answer


class ExerciseRequest(BaseModel):
    """Alıştırma bloğunun indeksini ve açık uçlu cevabı taşır."""

    block_index: _Index
    answer: _Answer


def _locate(tree, lesson_id):
    """Onaylı kursun sıralı modüllerinde istenen dersi bulur."""
    lessons = [(module, lesson) for module in tree["modules"] for lesson in module["lessons"]]
    for index, (module, lesson) in enumerate(lessons):
        if lesson["id"] == lesson_id:
            return module, lesson, index, lessons
    raise HTTPException(404, "Ders bulunamadı.")


def _check_generation(tree):
    """Yalnız yüklemesi tamamlanan onaylı kurslarda üretime izin verir."""
    if tree["status"] not in {"active", "completed"} or any(
        module["ingested_at"] is None for module in tree["modules"]
    ):
        raise HTTPException(409, "Ders hazırlamak için kursun onayı ve kaynakların yüklenmesi gerekli.")


def _recover_interrupted(conn, ctx, lesson):
    """Üretim bağlantısı kaybolduysa dersin görünümünü güvenli hatayla günceller."""
    if lesson["status"] == "generating" and repo.recover_lesson_generation(
        conn, ctx.learner_id, lesson["id"], cipher=ctx.cipher, error=_INTERRUPTED,
    ):
        lesson.update(status="failed", generation_error=_INTERRUPTED)


def _lesson_run(conn, ctx, tree, module, lesson, index, lessons):
    """Ajanın veri girdilerini ve izinli kaynak kapsamını bu çalışma için kurar."""
    brief = tree["brief"]
    titles = {
        page["url"]: page["title"]
        for topic in (tree["scope_report"] or {}).get("covered", []) for page in topic["pages"]
    }
    model = memory.get_learner_model(conn, memory.get_store(), ctx.learner_id, cipher=ctx.cipher)
    return LessonRun(
        inputs={
            "course": {field: tree[field] for field in ("title", "goal", "level")} | {"level_basis": brief["level_basis"]},
            "lesson": {field: lesson[field] for field in ("title", "objective", "position")},
            "module": {
                "title": module["title"], "summary": module["summary"],
                "pages": [{"url": url, "title": titles.get(url, url)} for url in module["page_urls"]],
            },
            "previous_lessons": [
                {field: item[field] for field in ("title", "objective")} for _, item in lessons[:index]
            ],
            "next_lessons": [{"title": item["title"]} for _, item in lessons[index + 1:]],
            "glossary": [{field: entry[field] for field in ("term", "explanation")} for entry in tree["glossary"]],
            "learner_model": next(iter(learner_prompt_parts(model)), ""),
        },
        module_urls=module["page_urls"],
        earlier_urls=[
            url for earlier in tree["modules"] if earlier["position"] < module["position"] for url in earlier["page_urls"]
        ],
        api_key=ctx.api_key,
        model=tree["embedding_model"],
        progress=lambda: lesson_progress.add(lesson["id"], "search", "Kaynaklar aranıyor"),
    )


def generate_lesson(ctx: LearnerContext, course_id: int, lesson_id: int) -> str:
    """Planlı dersi ayırır, ajanı çalıştırır ve sonucu kalıcı duruma geçirir."""
    with learner_connection(ctx) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
        module, lesson, index, lessons = _locate(tree, lesson_id)
        _check_generation(tree)
        _recover_interrupted(conn, ctx, lesson)
        if lesson["status"] not in {"planned", "failed"}:
            return lesson["status"]
        if not repo.claim_lesson_generation(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher):
            return "generating"

        counter = _LessonStepCounter()
        try:
            lesson_progress.set_status(lesson_id, "generating", reset=True)
            # Ziyaretçinin plan başlığı ortak ilerleme panosuna girmez.
            title = f": {lesson['title']}" if ctx.kind == "owner" else ""
            lesson_progress.add(lesson_id, "writing", f"Ders yazılıyor{title}")
            with traced_for(ctx), model_errors():
                run = _lesson_run(conn, ctx, tree, module, lesson, index, lessons)
                graph = build_lesson_agent(make_llm(replace(ctx, llm_model=tree["llm_model"] or ctx.llm_model)))
                try:
                    result = graph.invoke(
                        {"messages": [("human", "Planlanan dersi hazırla ve submit_lesson ile teslim et.")]},
                        {"recursion_limit": LESSON_RECURSION_LIMIT, "callbacks": [counter]}, context=run,
                    )
                except GraphRecursionError:
                    raise HTTPException(502, "Ders üretimi adım sınırına ulaştı. Tekrar deneyebilirsin.") from None
                finally:
                    if run.store is not None:
                        run.store._engine.dispose()
                content = getattr(result["messages"][-1], "artifact", None)
                if not isinstance(content, LessonContent):
                    raise HTTPException(502, "Ders yazarı geçerli bir ders teslim etmedi. Tekrar deneyebilirsin.")
            repo.save_lesson_content(conn, ctx.learner_id, lesson_id, content, cipher=ctx.cipher)
        except Exception as error:
            logger.warning("Ders üretimi tamamlanamadı (%s adım).", counter.steps)
            message = error.detail if isinstance(error, HTTPException) else "Ders hazırlanamadı. Tekrar deneyebilirsin."
            try:
                repo.set_lesson_status(conn, ctx.learner_id, lesson_id, "failed", cipher=ctx.cipher, error=message)
            except LookupError:
                lesson_progress.discard(lesson_id)
                return "failed"
            lesson_progress.set_status(lesson_id, "failed")
            return "failed"

        lesson_progress.add(lesson_id, "ready", "Ders hazır")
        lesson_progress.set_status(lesson_id, "ready")
        return "ready"


def start_generation(course_id: int, lesson_id: int, ctx: LearnerContext) -> dict:
    """Arka plan işini mevcut tasarım işleriyle aynı süreç sınırına dahil eder."""
    with learner_connection(ctx) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
        _, lesson, _, _ = _locate(tree, lesson_id)
        _check_generation(tree)
        _recover_interrupted(conn, ctx, lesson)

    job = ("lesson", lesson_id)
    with _design_workers_lock:
        if job in _design_workers:
            return {"status": "generating"}
        if lesson["status"] not in {"planned", "failed"}:
            return {"status": lesson["status"]}
        if len(_design_workers) >= _BACKGROUND_JOB_LIMIT:
            raise HTTPException(429, "Sunucu meşgul, birazdan tekrar dene.")
        _design_workers.add(job)

    def worker():
        """Üretim bitince ayrılan çalışma yerini boşaltır."""
        try:
            generate_lesson(ctx, course_id, lesson_id)
        except Exception as error:
            logger.warning("Ders işi başlatılamadı (%s).", type(error).__name__)
        finally:
            with _design_workers_lock:
                _design_workers.remove(job)

    try:
        Thread(target=worker, daemon=True).start()
    except RuntimeError:
        with _design_workers_lock:
            _design_workers.remove(job)
        raise HTTPException(503, "Ders işi başlatılamadı. Tekrar deneyebilirsin.") from None
    return {"status": "generating"}


@router.get("/{course_id}")
def get_course(course_id: int, ctx: CurrentLearner) -> dict:
    """Kurs sayfası için müfredatın ve kapsam raporunun öğrenci görünümünü verir."""
    with learner_connection(ctx) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
    return {
        "title": tree["title"], "goal": tree["goal"], "scope_report": tree["scope_report"],
        "modules": [
            {
                "title": module["title"], "summary": module["summary"],
                "lessons": [
                    {field: lesson[field] for field in ("id", "title", "status", "progress_status")}
                    for lesson in module["lessons"]
                ],
            }
            for module in tree["modules"]
        ],
        "glossary": [
            {field: entry[field] for field in ("term", "explanation", "source_url")} for entry in tree["glossary"]
        ],
    }


@router.get("/{course_id}/lessons/{lesson_id}")
def get_lesson(course_id: int, lesson_id: int, ctx: CurrentLearner) -> dict:
    """İlk açılışı kaydeder ve cevap anahtarından arındırılmış dersi döndürür."""
    with learner_connection(ctx) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
        module, lesson, index, lessons = _locate(tree, lesson_id)
        _recover_interrupted(conn, ctx, lesson)
        status = lesson["status"]
        content, attempts, exercise = None, {}, {}
        progress = lesson["progress_status"] or "not_started"
        if status == "ready":
            with repo.lesson_transaction(conn, ctx.learner_id, course_id, lesson_id, cipher=ctx.cipher):
                stored = repo.get_lesson_content(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher)
                if stored is None:
                    raise HTTPException(409, "Ders içeriği bulunamadı.")
                content = public_view(stored)
                history, submitted, progress = repo.get_lesson_activity(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher)
                attempts = {i: history.get(i, []) for i, block in enumerate(stored.blocks) if block.type == "quiz"}
                exercise = {i: i in submitted for i, block in enumerate(stored.blocks) if block.type == "exercise"}
                if progress == "not_started":
                    progress = "in_progress"
                    repo.set_progress(conn, ctx.learner_id, lesson_id, progress, cipher=ctx.cipher)
        else:
            with _design_workers_lock:
                if ("lesson", lesson_id) in _design_workers:
                    status = "generating"

    _, entries = lesson_progress.snapshot(lesson_id)
    return {
        "status": status, "title": lesson["title"], "objective": lesson["objective"], "module_title": module["title"],
        "content": content, "attempts": attempts, "exercise": exercise, "progress": progress,
        "generation_progress": entries[-1]["text"] if entries and status == "generating" else "",
        "error": lesson["generation_error"] if status == "failed" else None,
        "next_lesson_id": lessons[index + 1][1]["id"] if index + 1 < len(lessons) else None,
    }


@router.post("/{course_id}/lessons/{lesson_id}/generate", status_code=202)
def post_generation(course_id: int, lesson_id: int, ctx: CurrentLearner):
    """Ders yazımını başlatır ve işin durumunu beklemeden döndürür."""
    return start_generation(course_id, lesson_id, ctx)


@contextmanager
def _interaction(ctx, course_id, lesson_id, *, check_completion=False):
    """Etkileşimi tamamlanma kaydıyla commit eder, modeli commit sonrasında yeniler."""
    completed = False
    with learner_connection(ctx) as conn:
        try:
            with repo.lesson_transaction(conn, ctx.learner_id, course_id, lesson_id, cipher=ctx.cipher):
                content = repo.get_lesson_content(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher)
                if content is None:
                    raise HTTPException(409, "Ders içeriği bulunamadı.")
                yield conn, content
                if check_completion:
                    attempts, submitted, progress = repo.get_lesson_activity(
                        conn, ctx.learner_id, lesson_id, cipher=ctx.cipher,
                    )
                    quizzes = {index for index, block in enumerate(content.blocks) if block.type == "quiz"}
                    exercises = {index for index, block in enumerate(content.blocks) if block.type == "exercise"}
                    solved = {
                        index for index, history in attempts.items() if any(attempt["is_correct"] for attempt in history)
                    }
                    completed = progress != "completed" and bool(exercises) and quizzes <= solved and exercises <= submitted
                    if completed:
                        repo.set_progress(conn, ctx.learner_id, lesson_id, "completed", cipher=ctx.cipher)
        except repo.LessonConflict as error:
            raise HTTPException(409, str(error)) from None
        if completed:
            try:
                memory.refresh_learner_model(conn, memory.get_store(), ctx.learner_id, cipher=ctx.cipher)
            except Exception as error:
                logger.warning("Öğrenci modeli yenilenemedi (%s).", type(error).__name__)


@router.post("/{course_id}/lessons/{lesson_id}/quiz")
def answer_quiz(course_id: int, lesson_id: int, request: QuizRequest, ctx: CurrentLearner) -> dict:
    """Quiz denemesini sunucuda değerlendirir ve yalnız seçilen gerekçeyi verir."""
    with _interaction(ctx, course_id, lesson_id, check_completion=True) as (conn, content):
        if request.block_index >= len(content.blocks):
            raise HTTPException(422, "Geçerli bir quiz bloğu seç.")
        block = content.blocks[request.block_index]
        if block.type != "quiz" or request.chosen_option >= len(block.options):
            raise HTTPException(422, "Geçerli bir quiz seçeneği seç.")
        return repo.record_quiz_attempt(
            conn, ctx.learner_id, lesson_id, request.block_index, request.chosen_option, cipher=ctx.cipher,
        )


@router.post("/{course_id}/lessons/{lesson_id}/code-reveal")
def reveal_code(course_id: int, lesson_id: int, request: PredictionRequest, ctx: CurrentLearner) -> dict:
    """İlk tahmini günlüğe yazar ve kodun açıklamasını açar."""
    with _interaction(ctx, course_id, lesson_id) as (conn, content):
        if request.block_index >= len(content.blocks) or not isinstance(content.blocks[request.block_index], CodeBlock):
            raise HTTPException(422, "Geçerli bir kod bloğu seç.")
        if not repo.has_code_prediction(conn, ctx.learner_id, lesson_id, request.block_index, cipher=ctx.cipher):
            repo.log_event(
                conn, ctx.learner_id, "code_prediction", request.model_dump(),
                course_id=course_id, lesson_id=lesson_id, cipher=ctx.cipher,
            )
        return {"explanation": content.blocks[request.block_index].explanation}


@router.post("/{course_id}/lessons/{lesson_id}/exercise")
def submit_exercise(course_id: int, lesson_id: int, request: ExerciseRequest, ctx: CurrentLearner) -> dict:
    """Açık uçlu cevabı saklar ve sonraki değerlendirme aşamasını bildirir."""
    with _interaction(ctx, course_id, lesson_id, check_completion=True) as (conn, content):
        if request.block_index >= len(content.blocks) or content.blocks[request.block_index].type != "exercise":
            raise HTTPException(422, "Geçerli bir alıştırma bloğu seç.")
        _, submitted, _ = repo.get_lesson_activity(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher)
        if request.block_index not in submitted:
            repo.add_exercise_submission(
                conn, ctx.learner_id, lesson_id, request.block_index, request.answer, cipher=ctx.cipher,
            )
        return {"status": "submitted", "note": _EXERCISE_NOTE}
