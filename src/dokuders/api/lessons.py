"""Ders üretimi, öğrenci görünümü ve ders içi etkileşimleri sunar."""

import logging
from contextlib import contextmanager
from dataclasses import replace
from threading import Thread
from typing import Annotated

from fastapi import APIRouter, HTTPException
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError
from pydantic import BaseModel, Field, StringConstraints

from dokuders import memory
from dokuders.agents.chat.agent import ChatMode, build_chat_agent, chat_messages, lesson_chat_context
from dokuders.agents.course.agent import learner_prompt_parts
from dokuders.agents.course.progress import ProgressBoard
from dokuders.agents.evaluator.agent import assess, exercise_sources
from dokuders.agents.lesson.agent import LESSON_RECURSION_LIMIT, build_lesson_agent
from dokuders.agents.lesson.tools import LessonRun
from dokuders.api.courses import (
    _BACKGROUND_JOB_LIMIT, _design_workers, _design_workers_lock, learner_connection, model_errors,
)
from dokuders.api.learner import CurrentLearner, LearnerContext, make_llm
from dokuders.db import repo
from dokuders.lessons.schemas import CodeBlock, ExerciseBlock, LessonContent, public_view
from dokuders.observability import traced_for

router = APIRouter(prefix="/courses")
logger = logging.getLogger(__name__)
lesson_progress = ProgressBoard()
_INTERRUPTED = "Ders üretimi yarıda kesildi. Tekrar deneyebilirsin."
_EXERCISE_NOTE = "Cevabın kaydedildi."
_CHAT_TURN_LOCK = 0x444F4B10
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


class ChatRequest(BaseModel):
    """Öğrencinin ders sohbetine gönderdiği mesajı taşır."""

    message: str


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
        fallback_urls=[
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

    _launch_background_job(job, lambda: generate_lesson(ctx, course_id, lesson_id))
    return {"status": "generating"}


def _release_background_job(job):
    """Tamamlanan veya başlayamayan işin süreçteki yerini boşaltır."""
    with _design_workers_lock:
        _design_workers.discard(job)


def _launch_background_job(job, run):
    """Ayrılan arka plan işini başlatır ve her çıkış yolunda ayrılan yeri bırakır."""
    def worker():
        """Arka plan işini çalıştırır ve hatada içerik taşımayan kayıt bırakır."""
        try:
            run()
        except Exception as error:
            logger.warning("Ders arka plan işi tamamlanamadı (%s).", type(error).__name__)
        finally:
            _release_background_job(job)

    try:
        Thread(target=worker, daemon=True).start()
    except RuntimeError:
        _release_background_job(job)
        raise HTTPException(503, "Ders işi başlatılamadı. Tekrar deneyebilirsin.") from None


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
        content, attempts, exercise, chat_mode = None, {}, {}, "normal"
        progress = lesson["progress_status"] or "not_started"
        if status == "ready":
            with repo.lesson_transaction(conn, ctx.learner_id, course_id, lesson_id, cipher=ctx.cipher):
                stored = repo.get_lesson_content(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher)
                if stored is None:
                    raise HTTPException(409, "Ders içeriği bulunamadı.")
                content = public_view(stored)
                history, submitted, progress = repo.get_lesson_activity(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher)
                attempts = {i: history.get(i, []) for i, block in enumerate(stored.blocks) if block.type == "quiz"}
                evaluations = repo.get_exercise_evaluations(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher)
                exercise = {
                    i: evaluations.get(i, {"submitted": False, "evaluation": "none", "verdict": None, "feedback": None})
                    for i, block in enumerate(stored.blocks) if block.type == "exercise"
                }
                for i, state in exercise.items():
                    if state["evaluation"] == "pending" and _recover_evaluation(conn, ctx, lesson_id, i):
                        state["evaluation"] = "failed"
                chat_mode = _chat_mode(stored, submitted)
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
        "content": content, "attempts": attempts, "exercise": exercise, "chat_mode": chat_mode, "progress": progress,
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
    """İlk cevabı commit eder ve değerlendiriciyi arka planda başlatır."""
    index = request.block_index
    job = _evaluation_job(lesson_id, index)
    reserved = False
    try:
        with _interaction(ctx, course_id, lesson_id, check_completion=True) as (conn, content):
            _exercise_block(content, index)
            _, submitted, _ = repo.get_lesson_activity(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher)
            if index in submitted:
                return {"status": "submitted", "note": _EXERCISE_NOTE}
            repo.add_exercise_submission(
                conn, ctx.learner_id, lesson_id, index, request.answer, cipher=ctx.cipher,
            )
            reserved = _reserve_evaluation(job)
            if not reserved:
                repo.set_exercise_evaluation(conn, ctx.learner_id, lesson_id, index, "failed", cipher=ctx.cipher)
    except BaseException:
        if reserved:
            _release_background_job(job)
        raise
    if reserved:
        _start_evaluation(ctx, course_id, lesson_id, index)
    return {"status": "submitted", "note": _EXERCISE_NOTE}


def _exercise_block(content, index) -> ExerciseBlock:
    """Yalnız aralıktaki alıştırma bloklarını kabul eder."""
    if 0 <= index < len(content.blocks) and isinstance(content.blocks[index], ExerciseBlock):
        return content.blocks[index]
    raise HTTPException(422, "Geçerli bir alıştırma bloğu seç.")


def _evaluation_job(lesson_id, block_index):
    """Ders ve blok için ortak arka plan çizelgesinin iş kimliğini kurar."""
    return ("evaluation", lesson_id, block_index)


def _reserve_evaluation(job) -> bool:
    """Aktif işler için kullanılan dört iş sınırından değerlendirmeye yer ayırır."""
    with _design_workers_lock:
        if job in _design_workers or len(_design_workers) >= _BACKGROUND_JOB_LIMIT:
            return False
        _design_workers.add(job)
    return True


def _recover_evaluation(conn, ctx, lesson_id, block_index) -> bool:
    """İşlemdeki cevabı, arka plan işi kesildiyse tekrar denenebilir duruma getirir."""
    # shortcut: Compose tek API süreci kullanır. Çoklu worker'da iş sahipliğini DB'ye taşı.
    with _design_workers_lock:
        if _evaluation_job(lesson_id, block_index) in _design_workers:
            return False
    return repo.set_exercise_evaluation(conn, ctx.learner_id, lesson_id, block_index, "failed", cipher=ctx.cipher)


def _fail_evaluation(ctx, course_id, lesson_id, block_index):
    """Bekleyen cevabı hata içeriğini saklamadan yeniden denenebilir yapar."""
    with _interaction(ctx, course_id, lesson_id) as (conn, _):
        repo.set_exercise_evaluation(conn, ctx.learner_id, lesson_id, block_index, "failed", cipher=ctx.cipher)


def _start_evaluation(ctx, course_id, lesson_id, block_index) -> bool:
    """Commit edilmiş cevabın ayrılmış işini başlatır veya durumu başarısız yapar."""
    job = _evaluation_job(lesson_id, block_index)
    try:
        _launch_background_job(job, lambda: evaluate_exercise(ctx, course_id, lesson_id, block_index))
    except HTTPException:
        with _interaction(ctx, course_id, lesson_id) as (conn, _):
            # Başlatma işareti bırakıldıysa araya giren yeni denemeyi başarısız yapma.
            _recover_evaluation(conn, ctx, lesson_id, block_index)
        return False
    return True


def evaluate_exercise(ctx: LearnerContext, course_id: int, lesson_id: int, block_index: int) -> None:
    """Bekleyen cevabı kaynaklarıyla değerlendirir ve öğrenci modelini kayıttan sonra yeniler."""
    try:
        with learner_connection(ctx) as conn:
            tree = repo.get_course_tree(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
            _locate(tree, lesson_id)
            content = repo.get_lesson_content(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher)
            exercise = _exercise_block(content, block_index)
            submission = repo.get_pending_exercise_answer(
                conn, ctx.learner_id, lesson_id, block_index, cipher=ctx.cipher,
            )
            if submission is None:
                return
            submission_id, answer = submission
            sources = exercise_sources(conn, tree["embedding_model"], exercise)
            with traced_for(ctx):
                model = make_llm(replace(ctx, llm_model=tree["llm_model"] or ctx.llm_model))
                result = assess(model, exercise, sources, answer)
            repo.save_exercise_feedback(
                conn, ctx.learner_id, submission_id, result.verdict, result.feedback,
                misconception=result.misconception, cipher=ctx.cipher,
            )
            try:
                memory.refresh_learner_model(conn, memory.get_store(), ctx.learner_id, cipher=ctx.cipher)
            except Exception as error:
                logger.warning("Öğrenci modeli yenilenemedi (%s).", type(error).__name__)
    except Exception as error:
        logger.warning("Alıştırma değerlendirilemedi (%s).", type(error).__name__)
        _fail_evaluation(ctx, course_id, lesson_id, block_index)


def retry_evaluation(ctx: LearnerContext, course_id: int, lesson_id: int, block_index: int) -> dict:
    """Yalnız başarısız değerlendirmeyi aynı cevapla yeniden başlatır."""
    job = _evaluation_job(lesson_id, block_index)
    reserved = False
    try:
        with _interaction(ctx, course_id, lesson_id) as (conn, content):
            _exercise_block(content, block_index)
            _recover_evaluation(conn, ctx, lesson_id, block_index)
            if not repo.set_exercise_evaluation(
                conn, ctx.learner_id, lesson_id, block_index, "pending", cipher=ctx.cipher,
            ):
                raise HTTPException(409, "Yalnız başarısız değerlendirme yeniden denenebilir.")
            reserved = _reserve_evaluation(job)
            if not reserved:
                raise HTTPException(429, "Sunucu meşgul, birazdan tekrar dene.")
    except BaseException:
        if reserved:
            _release_background_job(job)
        raise
    if not _start_evaluation(ctx, course_id, lesson_id, block_index):
        raise HTTPException(503, "Değerlendirme başlatılamadı. Tekrar deneyebilirsin.")
    return {"status": "pending"}


@router.post("/{course_id}/lessons/{lesson_id}/exercise/{block_index}/evaluate", status_code=202)
def post_retry_evaluation(course_id: int, lesson_id: int, block_index: int, ctx: CurrentLearner) -> dict:
    """Başarısız alıştırma değerlendirmesi için arka plan işi başlatır."""
    return retry_evaluation(ctx, course_id, lesson_id, block_index)


def _chat_mode(content: LessonContent, submitted: set[int]) -> ChatMode:
    """Gönderilmemiş bir alıştırma varsa ipucu modunu seçer."""
    return "ipucu" if any(
        index not in submitted and block.type == "exercise" for index, block in enumerate(content.blocks)
    ) else "normal"


def _chat_config(tree, lesson_id):
    """Ajan ve geçmiş okuması için aynı ders thread kimliğini üretir."""
    return {"configurable": {"thread_id": repo.chat_thread_id(tree["thread_id"], lesson_id)}}


def chat_send(ctx: LearnerContext, course_id: int, lesson_id: int, message: str) -> dict:
    """Soruyu kaydeder ve ders başına bir sohbet turunu öğrenciye özel depoda çalıştırır."""
    if not isinstance(message, str) or not 1 <= len(message) <= 1000 or not message.strip():
        raise HTTPException(422, "Sohbet mesajı 1–1000 karakter olmalı.")
    with learner_connection(ctx) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
        module, lesson, _, _ = _locate(tree, lesson_id)
        # Ders kimlikleri küresel olarak benzersizdir. Bağlantı kapanınca kilit bırakılır.
        if not conn.execute("SELECT pg_try_advisory_lock(%s, %s)", (_CHAT_TURN_LOCK, lesson_id)).fetchone()[0]:
            raise HTTPException(409, "Bu ders için bir sohbet cevabı hazırlanıyor.")
        try:
            with repo.lesson_transaction(conn, ctx.learner_id, course_id, lesson_id, cipher=ctx.cipher):
                content = repo.get_lesson_content(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher)
                if content is None:
                    raise HTTPException(409, "Ders içeriği bulunamadı.")
                _, submitted, _ = repo.get_lesson_activity(conn, ctx.learner_id, lesson_id, cipher=ctx.cipher)
                mode = _chat_mode(content, submitted)
                submission = repo.get_exercise_submission(
                    conn, ctx.learner_id, lesson_id, min(submitted), cipher=ctx.cipher,
                ) if mode == "normal" and submitted else None
                repo.record_chat_question(conn, ctx.learner_id, lesson_id, message, cipher=ctx.cipher)
        except repo.LessonConflict as error:
            raise HTTPException(409, str(error)) from None

        checkpointer = memory.checkpointer_for(conn, ctx.learner_id)
        config = _chat_config(tree, lesson_id)
        learner_model = memory.get_learner_model(conn, memory.get_store(), ctx.learner_id, cipher=ctx.cipher)
        inputs = lesson_chat_context(
            content, lesson["objective"], tree["glossary"], next(iter(learner_prompt_parts(learner_model)), ""),
        )
        if submission is not None:
            inputs["exercise_submission"] = submission
        run = LessonRun(
            inputs=inputs,
            module_urls=module["page_urls"],
            fallback_urls=[url for other in tree["modules"] if other["id"] != module["id"] for url in other["page_urls"]],
            api_key=ctx.api_key, model=tree["embedding_model"],
        )
        try:
            with traced_for(ctx), model_errors():
                model = make_llm(replace(ctx, llm_model=tree["llm_model"] or ctx.llm_model))
                agent = build_chat_agent(model, checkpointer, mode)
                # shortcut: Tek turda grafik adımı sınırlı, uzun arama turları gerekirse sınırı ölç.
                result = agent.invoke(
                    {"messages": [HumanMessage(content=message, additional_kwargs={"chat_mode": mode})]},
                    config | {"recursion_limit": 16}, context=run,
                )
                last = chat_messages(result["messages"][-1:])
                if not last or last[0]["role"] != "assistant":
                    raise HTTPException(502, "Sohbet cevabı tamamlanamadı.")
        finally:
            if run.store is not None:
                run.store._engine.dispose()
            if ctx.kind == "visitor":
                try:
                    with conn.transaction():
                        repo.get_learner_kind(conn, ctx.learner_id, key_share=True)
                except LookupError:
                    memory.delete_learner_threads(checkpointer, [config["configurable"]["thread_id"]])
                    raise
    turn = last[0]
    return {"answer": turn["content"], "sources": turn["sources"], "mode": turn["mode"]}


def chat_history(ctx: LearnerContext, course_id: int, lesson_id: int) -> list[dict]:
    """Öğrencinin ders sohbetindeki kullanıcı ve asistan mesajlarını döndürür."""
    with learner_connection(ctx) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
        _locate(tree, lesson_id)
        checkpointer = memory.checkpointer_for(conn, ctx.learner_id)
        checkpoint = checkpointer.get(_chat_config(tree, lesson_id))
    return chat_messages(checkpoint["channel_values"].get("messages", [])) if checkpoint else []


@router.get("/{course_id}/lessons/{lesson_id}/chat")
def get_chat(course_id: int, lesson_id: int, ctx: CurrentLearner) -> list[dict]:
    """Ders sohbetinin öğrenciye açık mesajlarını getirir."""
    return chat_history(ctx, course_id, lesson_id)


@router.post("/{course_id}/lessons/{lesson_id}/chat")
def post_chat(course_id: int, lesson_id: int, request: ChatRequest, ctx: CurrentLearner) -> dict:
    """Ders sohbetine bir mesaj gönderir."""
    return chat_send(ctx, course_id, lesson_id, request.message)
