"""Ders üretimi, öğrenci görünümü ve ders içi etkileşimleri sunar."""

import logging
from collections import deque
from contextlib import contextmanager
from dataclasses import replace
from threading import Thread
from typing import Annotated

from fastapi import APIRouter, HTTPException, Response
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError
from pydantic import BaseModel, Field, StringConstraints

from dokuders import memory
from dokuders.agents.chat.agent import (
    ChatMode,
    build_chat_agent,
    chat_messages,
    lesson_chat_context,
)
from dokuders.agents.course.agent import learner_prompt_parts
from dokuders.agents.course.progress import ProgressBoard
from dokuders.agents.evaluator.agent import assess, exercise_sources
from dokuders.agents.lesson.agent import LESSON_RECURSION_LIMIT, build_lesson_agent
from dokuders.agents.lesson.tools import LessonRun, LessonSubmission
from dokuders.agents.reflector.agent import make_reflector
from dokuders.api import showcase
from dokuders.api.courses import (
    _BACKGROUND_JOB_LIMIT,
    _design_workers,
    _design_workers_lock,
    course_lock,
    design_progress,
    learner_connection,
    model_errors,
)
from dokuders.api.learner import (
    CurrentLearner,
    LearnerContext,
    limit_model_operation,
    make_llm,
)
from dokuders.db import repo
from dokuders.lessons.schemas import (
    VERDICT_LABELS,
    Block,
    CodeBlock,
    ExerciseBlock,
    LessonContent,
    QuizBlock,
    public_view,
)
from dokuders.observability import traced_for
from dokuders.teaching_notes import TeachingNotesBackend

router = APIRouter(prefix="/courses")
logger = logging.getLogger(__name__)
lesson_progress = ProgressBoard()
_INTERRUPTED = "Ders üretimi yarıda kesildi. Tekrar deneyebilirsin."
_EXERCISE_NOTE = "Cevabın kaydedildi."
_CHAT_TURN_LOCK = 0x444F4B10
_reflection_queue = {}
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
        conn, ctx.learner_id, lesson["id"], error=_INTERRUPTED,
    ):
        lesson.update(status="failed", generation_error=_INTERRUPTED)


def _previous_lesson_results(conn, ctx, earlier) -> list[dict]:
    """Sonucu olan son iki önceki dersin quiz, kod tahmini ve alıştırma sonuçlarını çıkarır.

    Yazar, sonuçları önceki derste uygulanan yöntemle birlikte değerlendirebilir.
    Sonuç özeti yalnız ders yazarının girdisine eklenir.

    Args:
        conn: Öğrenci bağlantısı.
        ctx: Kimliği doğrulanmış sahibin bağlamı.
        earlier: Yazılacak dersten önceki sıralı modül ve ders çiftleri.

    Returns:
        Uyarlama notunu veya not yoksa null değerini içeren sıralı sonuçlar.
        Özet cevap anahtarı ve rubrik içermez.
    """
    results = []
    # Geriye doğru tara. Sonucu olmayan hazır dersler iki derslik bütçeyi tüketmesin.
    for _, lesson in reversed(earlier):
        if lesson["status"] != "ready":
            continue
        lesson_id = lesson["id"]
        args = (conn, ctx.learner_id, lesson_id)
        attempts, submitted, _ = repo.get_lesson_activity(*args)
        if not attempts and not submitted:
            continue
        content = repo.get_lesson_content(*args)
        if content is None:
            continue
        quizzes = []
        for index, history in attempts.items():
            block = content.blocks[index]
            if isinstance(block, QuizBlock):
                wrong = dict.fromkeys(
                    block.options[item["chosen_option"]].text[:200] for item in history if not item["is_correct"]
                )
                quizzes.append({
                    "question": block.question[:250], "wrong_choices": list(wrong),
                    "attempts": len(history), "concepts": block.concepts,
                })

        exercises = []
        if submitted:
            # Yanılgı değerlendirme görünümünde yoktur. Kaydedilen geri bildirim olayından alınır.
            events = repo.selected_learning_events(
                conn, ctx.learner_id, lesson_id=lesson_id, kind="exercise_feedback",
            )
            misconceptions = {}
            for event in events:
                payload = event["payload"]
                if isinstance(payload, dict) and type(payload.get("block_index")) is int:
                    misconceptions[payload["block_index"]] = payload.get("misconception")
            for index, item in repo.get_exercise_evaluations(*args).items():
                if item["evaluation"] == "done":
                    misconception = misconceptions.get(index)
                    block = content.blocks[index] if index < len(content.blocks) else None
                    exercises.append({
                        "block_type": getattr(block, "type", None),
                        "verdict": VERDICT_LABELS[item["verdict"]],
                        # Öğretme notu kuralı sonucu kavrama bağlayabilsin diye bloğun ölçtüğü terimler.
                        "concepts": list(getattr(block, "concepts", None) or [])[:8],
                        "misconception": (misconception[:300] or None) if isinstance(misconception, str) else None,
                        "feedback": (item["feedback"] or "")[:350],
                    })
        if quizzes or exercises:
            note = lesson.get("adaptation_note")
            results.append({
                "title": lesson["title"][:200],
                "adaptation_note": note[:400] if note is not None else None,
                "quizzes": quizzes,
                "exercises": exercises,
            })
            if len(results) == 2:
                break
    return list(reversed(results))


def _lesson_run(conn, ctx, tree, module, lesson, index, lessons):
    """Ders sırası, öğrenci verisi ve izinli belgelerden çalışma bağlamı kurar.

    Args:
        conn: Öğrencinin verilerini okuyan bağlantı.
        ctx: İstek kimliği ve sağlayıcı ayarları.
        tree: Kursun onaylı müfredat ağacı.
        module: Yazılacak dersi içeren modül.
        lesson: Yazılacak ders.
        index: Dersin kurs sırasındaki indeksi.
        lessons: Sıralı modül ve ders çiftleri.

    Returns:
        Ders yazarı için araç girdileri ve arama kapsamı.
    """
    # Kaynak başlığı varsa yazara URL ile birlikte ver.
    brief = tree["brief"]
    titles = {
        page["url"]: page["title"]
        for topic in (tree["scope_report"] or {}).get("covered", []) for page in topic["pages"]
    }
    model = memory.get_learner_model(conn, memory.get_store(), ctx.learner_id)
    return LessonRun(
        inputs={
            "course": {field: tree[field] for field in ("title", "goal", "level")} | {"level_basis": brief["level_basis"]},
            # Öğrencinin grilling'de verdiği kapsam kararları: dokümanda birden çok yol varsa
            # (ör. pytest ve unittest) yazar öğrencinin seçtiğini öğretir.
            "scope_decisions": {
                "answers": [{"question": item["question"], "answer": item["answer"]} for item in brief.get("answers", [])][:8],
                "excluded": list(brief.get("scope_exclude", []))[:8],
            },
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
            "previous_lesson_results": _previous_lesson_results(conn, ctx, lessons[:index]),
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
    """Planlı dersi ayırır, ajanı çalıştırır ve doğrulanmış teslimi kalıcılaştırır.

    Args:
        ctx: Üretim isteğine ait öğrenci ve sağlayıcı bağlamı.
        course_id: Kaynakları yüklenmiş kurs.
        lesson_id: Müfredatta yazılacak ders.

    Returns:
        Mevcut ya da üretim sonunda kaydedilen ders durumu.

    Raises:
        HTTPException: Kurs veya ders bulunamazsa ya da üretime hazır değilse.
    """
    with learner_connection(ctx) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id)
        module, lesson, index, lessons = _locate(tree, lesson_id)
        _check_generation(tree)
        _recover_interrupted(conn, ctx, lesson)
        if lesson["status"] not in {"planned", "failed"}:
            return lesson["status"]
        if not repo.claim_lesson_generation(conn, ctx.learner_id, lesson_id):
            return "generating"

        counter = _LessonStepCounter()
        try:
            lesson_progress.set_status(lesson_id, "generating", reset=True)
            # Ziyaretçinin plan başlığı ortak ilerleme panosuna girmez.
            title = f": {lesson['title']}"
            lesson_progress.add(lesson_id, "writing", f"Ders yazılıyor{title}")
            # Yazar hem özel sonuçları hem notu aynı izleme sınırı içinde okur.
            with traced_for(ctx), model_errors():
                run = _lesson_run(conn, ctx, tree, module, lesson, index, lessons)
                store = memory.get_store()
                notes = TeachingNotesBackend(store, ctx, writable=True)
                graph = build_lesson_agent(make_llm(replace(ctx, llm_model=tree["llm_model"] or ctx.llm_model)), notes)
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
                submission = getattr(result["messages"][-1], "artifact", None)
                if not isinstance(submission, LessonSubmission):
                    raise HTTPException(502, "Ders yazarı geçerli bir ders teslim etmedi. Tekrar deneyebilirsin.")
            repo.save_lesson_content(
                conn, ctx.learner_id, lesson_id, submission.content,
                adaptation_note=submission.adaptation_note,
            )
        except Exception as error:
            logger.warning("Ders üretimi tamamlanamadı (%s adım).", counter.steps)
            message = error.detail if isinstance(error, HTTPException) else "Ders hazırlanamadı. Tekrar deneyebilirsin."
            try:
                repo.set_lesson_status(conn, ctx.learner_id, lesson_id, "failed", error=message)
            except LookupError:
                lesson_progress.discard(lesson_id)
                return "failed"
            lesson_progress.set_status(lesson_id, "failed")
            return "failed"

        lesson_progress.add(lesson_id, "ready", "Ders hazır")
        lesson_progress.set_status(lesson_id, "ready")
        return "ready"


def start_generation(course_id: int, lesson_id: int, ctx: LearnerContext, *, inline=False) -> dict:
    """Üretime yer ayırır veya önceki dersin süren işlemleri için 409 döndürür.

    Sahip planlı bir dersi açarken kesilmiş değerlendirmeleri kurtarır.
    Başarıyla değerlendirilmiş önceki dersin tamamlanmamış yansıtmasını
    yeniden kuyruğa alır ve üretim isteğinin daha sonra yinelenmesini ister.

    Args:
        course_id: Onaylı ve kaynakları hazırlanmış kurs.
        lesson_id: Üretilecek ders.
        ctx: Öğrencinin kimliği ve model bağlamı.
        inline: Mevcut yansıtma işindeki üretimi aynı thread'de sürdürür.

    Returns:
        Dersin üretim durumu.

    Raises:
        HTTPException: Önceki dersin değerlendirmesi/yansıtması sürüyorsa veya yeni iş açılamıyorsa.
    """
    resume_reflection = None
    with learner_connection(ctx) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id)
        _, lesson, index, ordered = _locate(tree, lesson_id)
        _check_generation(tree)
        _recover_interrupted(conn, ctx, lesson)
        if not inline and lesson["status"] == "planned" and index:
            previous = ordered[index - 1][1]
            if previous["progress_status"] == "completed" and not previous.get("reflection_finished"):
                # Son quiz ile değerlendirici yarışırken elle başlatma eski profili kullanmasın.
                args = (conn, ctx.learner_id, previous["id"])
                states = repo.get_exercise_evaluations(*args)
                if any(item["evaluation"] == "pending" for item in states.values()):
                    with repo.lesson_transaction(conn, ctx.learner_id, course_id, previous["id"]):
                        for block_index, state in states.items():
                            if state["evaluation"] == "pending":
                                _recover_evaluation(conn, ctx, previous["id"], block_index)
                        states = repo.get_exercise_evaluations(*args)
                if any(item["evaluation"] == "pending" for item in states.values()):
                    raise HTTPException(409, "Önceki dersin değerlendirmesi sürüyor.")
                # Değerlendirici arada tamamlandıysa güncel yansıtma işaretini gör.
                current = repo.get_course_tree(conn, ctx.learner_id, course_id)
                _, previous, _, _ = _locate(current, previous["id"])
                if previous.get("reflection_claimed") and not previous.get("reflection_finished"):
                    content = repo.get_lesson_content(*args)
                    if content is not None and _evaluations_finished(content, states):
                        resume_reflection = previous["id"]
    if resume_reflection is not None:
        queue_reflection(ctx, course_id, resume_reflection, reserve_budget=True)
        raise HTTPException(409, "Önceki dersin öğrenme sonuçları işleniyor.")

    job = ("lesson", lesson_id)
    with _design_workers_lock:
        if job in _design_workers:
            return {"status": "generating"}
        allowed = {"planned"} if inline else {"planned", "failed"}
        if lesson["status"] not in allowed:
            return {"status": lesson["status"]}
        if not inline and len(_design_workers) >= _BACKGROUND_JOB_LIMIT:
            raise HTTPException(429, "Sunucu meşgul, birazdan tekrar dene.")
        if not inline:
            limit_model_operation(ctx)
        _design_workers.add(job)

    if inline:
        # Yansıtmanın mevcut thread'ini kullan, yeni bir arka plan slotu isteme.
        try:
            return {"status": generate_lesson(ctx, course_id, lesson_id)}
        finally:
            _release_background_job(job)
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


def queue_reflection(ctx: LearnerContext, course_id: int, lesson_id: int, *, reserve_budget=False) -> None:
    """Yansıtmayı öğrenci başına tek çalışanla çağrı sırasına alır.

    İkinci işi sıraya almak, iki ayrı dersin tetikleyicilerinden birinin
    ve ona bağlı sonraki ders üretiminin kaybolmasını önler. Sohbet için
    ayrı iş yoktur, sorular bir sonraki yansıtmada okunur.
    Bütçe doluysa kalıcı yansıtma işareti korunur. Ders okunurken veya
    sonraki ders başlatılırken iş yeniden kuyruğa alınabilir.

    Args:
        ctx: İşi başlatan sahibin model ayarları.
        course_id: Tamamlanan dersin bağlı olduğu kurs.
        lesson_id: Başarıyla değerlendirilmiş tamamlanan ders.
        reserve_budget: İlk tamamlanma veya kurtarma için model bütçesinden yer ayırır.
            Değerlendiriciden zincirlenen iş, değerlendirme için ayrılan hakkı kullanır.
    """
    job = ("reflect", ctx.learner_id)
    with _design_workers_lock:
        pending = _reflection_queue.get(job)
        if pending is not None and any((course, lesson) == (course_id, lesson_id) for _, course, lesson in pending):
            return
        if reserve_budget:
            try:
                limit_model_operation(ctx)
            except HTTPException as error:
                if error.status_code != 429:
                    raise
                return
        if pending is not None:
            pending.append((ctx, course_id, lesson_id))
            return
        pending = _reflection_queue[job] = deque([(ctx, course_id, lesson_id)])

    def worker():
        """Her işin bağlamını koruyarak sırayı boşaltır ve tekil hataları yalıtır."""
        try:
            while True:
                with _design_workers_lock:
                    if _reflection_queue.get(job) is not pending:
                        return
                    if not pending:
                        # Yeni istek bu sıraya eklenmeden boş sırayı bırak.
                        del _reflection_queue[job]
                        return
                    # Çalışan dersi sırada tut ki yeni istek aynı işi eklemesin.
                    item = pending[0]
                try:
                    _reflect_and_prepare(*item)
                except Exception as error:
                    logger.warning("Profil arka plan işi tamamlanamadı (%s).", type(error).__name__)
                finally:
                    with _design_workers_lock:
                        if _reflection_queue.get(job) is pending:
                            pending.popleft()
        finally:
            with _design_workers_lock:
                if _reflection_queue.get(job) is pending:
                    del _reflection_queue[job]

    # shortcut: Süreç kesilirse bellekteki işler kaybolur, kalıcı iş kuyruğu gerekirse yeniden tasarla.
    try:
        _launch_background_job(job, worker)
    except HTTPException:
        with _design_workers_lock:
            if _reflection_queue.get(job) is pending:
                del _reflection_queue[job]
        logger.warning("Profil arka plan işi başlatılamadı.")


def _reflect_and_prepare(ctx: LearnerContext, course_id: int, lesson_id: int) -> None:
    """Profili kaydeder ve sahip için hemen sonraki ders planlıysa onu üretir.

    Args:
        ctx: Yansıtmayı başlatan öğrencinin bağlamı.
        course_id: Tamamlanan dersin kursu.
        lesson_id: Yansıtması tamamlanacak dersin kimliği.
    """
    with learner_connection(ctx) as conn:
        memory.refresh_learner_model(conn, memory.get_store(), ctx.learner_id, reflect=make_reflector(ctx))
        if not repo.finish_lesson_reflection(conn, ctx.learner_id, lesson_id):
            return
        # Hemen sonraki dersin durumu ilerideki dersleri otomatik olarak açmaz.
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id)
        _, _, index, lessons = _locate(tree, lesson_id)
        if index + 1 == len(lessons):
            return
        next_lesson = lessons[index + 1][1]
    if next_lesson["status"] == "planned":
        start_generation(course_id, next_lesson["id"], ctx, inline=True)


def _claim_if_ready(conn, ctx, lesson_id, content, progress) -> bool:
    """Ders kilidi altında ilerleme ile son değerlendirme durumlarını birleştirir.

    Args:
        conn: Ders işleminin bağlantısı.
        ctx: Ders sahibinin bağlamı.
        lesson_id: Denetlenen ders.
        content: Alıştırma bloklarını belirleyen ders içeriği.
        progress: Dersin işlemi sırasında bilinen ilerleme durumu.

    Returns:
        Tüm alıştırmalar başarıyla değerlendirildiyse ve yansıtma işi ayrıldıysa doğru.
    """
    if progress != "completed":
        return False
    states = repo.get_exercise_evaluations(conn, ctx.learner_id, lesson_id)
    return _evaluations_finished(content, states) and repo.claim_lesson_reflection(conn, ctx.learner_id, lesson_id)


def _evaluations_finished(content, states) -> bool:
    """Her alıştırmanın kaydedilmiş bir değerlendirme sonucu olmasını gerektirir."""
    return all(states.get(i, {}).get("evaluation") == "done"
               for i, block in enumerate(content.blocks) if block.type == "exercise")


@router.get("/{course_id}")
def get_course(course_id: int, ctx: CurrentLearner) -> dict:
    """Kurs sayfasına müfredatı, kapsam raporunu ve gerekçeli ertelemeleri verir."""
    with learner_connection(ctx) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id)
        path_info = None
        if (path_id := tree.get("path_id")) is not None:
            try:
                path = repo.get_learning_paths(conn, ctx.learner_id, path_id)[0]
            except LookupError:
                # Rota kurs okunduktan sonra silinmiş olabilir.
                pass
            else:
                path_info = {
                    "path_id": path_id, "title": path["title"], "stage_index": tree["path_stage"],
                    "stage_count": len(path["path"]["stages"]),
                }
    return {
        "path": path_info,
        "is_showcase": tree["is_showcase"],
        "title": tree["title"], "goal": tree["goal"], "scope_report": tree["scope_report"],
        "deferred": tree["deferred"],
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


def delete_course(course_id: int, ctx: LearnerContext) -> None:
    """Canlı işi olmayan özel kursu ve ona bağlı checkpoint'leri siler."""
    with learner_connection(ctx) as conn, course_lock(conn, ctx):
        def check_running(lesson_ids: list[int]) -> None:
            """Kurs kilitliyken yalnız canlı işleri denetler."""
            if repo.get_course_grilling(conn, ctx.learner_id, course_id)["running"]:
                raise HTTPException(409, "Kurs görüşmesi sürüyor. Bitince tekrar dene.")

            ids = set(lesson_ids)
            # Alıştırma ve tahmin gönderimi bu kilidi veritabanı kilitlerinden sonra alır.
            with _design_workers_lock:
                working = course_id in _design_workers or any(
                    isinstance(job, tuple) and job[0] in {"lesson", "evaluation"} and job[1] in ids
                    for job in _design_workers
                ) or any(
                    course == course_id
                    for _, course, _ in _reflection_queue.get(("reflect", ctx.learner_id), ())
                )
            if working:
                raise HTTPException(409, "Bu kursta arka plan işi sürüyor. Bitince tekrar dene.")

            turns = conn.execute(
                "SELECT pg_try_advisory_xact_lock(%s, id) FROM unnest(%s::int[]) AS ids(id)",
                (_CHAT_TURN_LOCK, lesson_ids),
            )
            if any(not acquired for acquired, in turns):
                raise HTTPException(409, "Bu kursta bir sohbet cevabı hazırlanıyor. Bitince tekrar dene.")

        try:
            course, lesson_ids = repo.delete_course(conn, ctx.learner_id, course_id, before_delete=check_running)
        except repo.ShowcaseCourseError as error:
            raise HTTPException(409, str(error)) from None

        thread_id = course["thread_id"]
        # Temizlik yardımcısı görüşmeyle birlikte ilk tasarım thread'ini de siler.
        thread_ids = [thread_id]
        thread_ids.extend(repo.design_thread_id(thread_id, attempt) for attempt in range(1, course["design_attempt"] + 1))
        thread_ids.extend(repo.chat_thread_id(thread_id, lesson_id) for lesson_id in lesson_ids)
        memory.delete_learner_threads(memory.checkpointer_for(conn, ctx.learner_id), thread_ids)

    design_progress.discard(course_id)
    for lesson_id in lesson_ids:
        lesson_progress.discard(lesson_id)


@router.delete("/{course_id}", status_code=204, response_class=Response)
def delete_course_route(course_id: showcase.PublicId, ctx: CurrentLearner) -> None:
    """Kimliği doğrulanan sahibin kursunu siler."""
    delete_course(course_id, ctx=ctx)


class ShowcaseRequest(BaseModel):
    """Sahibin kursu vitrine ekleme veya çıkarma tercihini taşır."""

    flag: bool = Field(strict=True)


@router.post("/{course_id}/showcase")
def post_course_showcase(course_id: showcase.PublicId, request: ShowcaseRequest, ctx: CurrentLearner) -> dict:
    """Doğrulanmış sahibin yayın tercihini ortak vitrin servisine iletir."""
    return showcase.set_course_showcase(ctx, course_id, request.flag)


@router.get("/{course_id}/lessons/{lesson_id}")
def get_lesson(course_id: int, lesson_id: int, ctx: CurrentLearner) -> dict:
    """İlk açılışı kaydeder ve özel dersin öğrenciye açık alanlarını döndürür.

    Args:
        course_id: Öğrencinin kursu.
        lesson_id: Görüntülenen ders.
        ctx: Kimliği doğrulanmış sahibin bağlamı.

    Returns:
        Cevap anahtarı çıkarılmış içerik, denemeler, alıştırma ve kod tahmini
        değerlendirmeleri, ilerleme, uyarlama notu ve komşu derslerin kimlikleri.
        Kod açıklaması yalnız tahmini gönderilmiş bloğun değerlendirmesine eklenir.

    Raises:
        HTTPException: Ders bulunamazsa veya hazır dersin içeriği yoksa.
    """
    with learner_connection(ctx) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id)
        module, lesson, index, lessons = _locate(tree, lesson_id)
        _recover_interrupted(conn, ctx, lesson)
        status = lesson["status"]
        content, attempts, exercise, chat_mode = None, {}, {}, "normal"
        reflect = False
        progress = lesson["progress_status"] or "not_started"
        if status == "ready":
            with repo.lesson_transaction(conn, ctx.learner_id, course_id, lesson_id):
                stored = repo.get_lesson_content(conn, ctx.learner_id, lesson_id)
                if stored is None:
                    raise HTTPException(409, "Ders içeriği bulunamadı.")
                content = public_view(stored)
                history, submitted, progress = repo.get_lesson_activity(conn, ctx.learner_id, lesson_id)
                attempts = {i: history.get(i, []) for i, block in enumerate(stored.blocks) if block.type == "quiz"}
                evaluations = repo.get_exercise_evaluations(conn, ctx.learner_id, lesson_id)
                exercise = {
                    i: evaluations.get(i, {"submitted": False, "evaluation": "none", "verdict": None, "feedback": None})
                    for i, block in enumerate(stored.blocks) if block.type in {"exercise", "code"}
                }
                for i, state in exercise.items():
                    block = stored.blocks[i]
                    if state["submitted"] and isinstance(block, CodeBlock):
                        state["explanation"] = block.explanation
                    if state["evaluation"] == "pending" and _recover_evaluation(conn, ctx, lesson_id, i):
                        state["evaluation"] = "failed"
                if progress == "completed" and lesson.get("reflection_claimed") and not lesson.get("reflection_finished"):
                    # Çalışan işi yinelenmeden bul veya kesilmiş işi yeni isteğin anahtarıyla sürdür.
                    reflect = _evaluations_finished(stored, exercise)
                chat_mode = _chat_mode(stored, submitted)
                if progress == "not_started":
                    progress = "in_progress"
                    repo.set_progress(conn, ctx.learner_id, lesson_id, progress)
        else:
            with _design_workers_lock:
                if ("lesson", lesson_id) in _design_workers:
                    status = "generating"

    if reflect:
        queue_reflection(ctx, course_id, lesson_id, reserve_budget=True)
    _, entries = lesson_progress.snapshot(lesson_id)
    return {
        "status": status, "title": lesson["title"], "objective": lesson["objective"], "module_title": module["title"],
        "content": content, "attempts": attempts, "exercise": exercise, "chat_mode": chat_mode, "progress": progress,
        "adaptation_note": lesson.get("adaptation_note"),
        "generation_progress": entries[-1]["text"] if entries and status == "generating" else "",
        "error": lesson["generation_error"] if status == "failed" else None,
        "previous_lesson_id": lessons[index - 1][1]["id"] if index else None,
        "next_lesson_id": lessons[index + 1][1]["id"] if index + 1 < len(lessons) else None,
    }


@router.post("/{course_id}/lessons/{lesson_id}/generate", status_code=202)
def post_generation(course_id: int, lesson_id: int, ctx: CurrentLearner):
    """Ders yazımını başlatır ve işin durumunu beklemeden döndürür."""
    return start_generation(course_id, lesson_id, ctx)


@contextmanager
def _interaction(ctx, course_id, lesson_id, *, check_completion=False, check_evaluation=False):
    """Ders etkileşimini ve varsa iki aşamalı bitiş kararını birlikte commit eder.

    Yansıtma için model bütçesi commit sonrasında ayrılır. Bütçe doluyken
    etkileşim, dersin bitişi ve kurtarmayı sağlayan yansıtma işareti korunur.

    Args:
        ctx: Ders sahibinin kimliği.
        course_id: Dersin ait olması gereken kurs.
        lesson_id: İşlem sırasında kilitlenen ders.
        check_completion: Quiz ve gönderim koşulları sağlandıysa ilerlemeyi bitir.
        check_evaluation: Başarılı değerlendirme kaydından sonra yansıtma koşullarını denetle.

    Yields:
        Ders bağlantısı ve işlemin kullandığı doğrulanmış içerik.

    Raises:
        HTTPException: Ders etkileşime hazır değilse.
    """
    completed, reflect = False, False
    with learner_connection(ctx) as conn:
        try:
            with repo.lesson_transaction(conn, ctx.learner_id, course_id, lesson_id):
                content = repo.get_lesson_content(conn, ctx.learner_id, lesson_id)
                if content is None:
                    raise HTTPException(409, "Ders içeriği bulunamadı.")
                yield conn, content
                if check_completion or check_evaluation:
                    attempts, submitted, progress = repo.get_lesson_activity(
                        conn, ctx.learner_id, lesson_id,
                    )
                    if check_completion and progress != "completed":
                        quizzes = {index for index, block in enumerate(content.blocks) if block.type == "quiz"}
                        exercises = {index for index, block in enumerate(content.blocks) if block.type == "exercise"}
                        solved = {
                            index for index, history in attempts.items() if any(attempt["is_correct"] for attempt in history)
                        }
                        completed = bool(exercises) and quizzes <= solved and exercises <= submitted
                        if completed:
                            # Arayüz gönderimle dersi bitirir. Yansıtma için sonuçların kaydı da gerekir.
                            repo.set_progress(conn, ctx.learner_id, lesson_id, "completed")
                            progress = "completed"
                    reflect = _claim_if_ready(conn, ctx, lesson_id, content, progress)
        except repo.LessonConflict as error:
            raise HTTPException(409, str(error)) from None
        if completed:
            try:
                memory.refresh_learner_model(conn, memory.get_store(), ctx.learner_id)
            except Exception as error:
                logger.warning("Öğrenci modeli yenilenemedi (%s).", type(error).__name__)
    # Arka plan işinin okuduğu değerlendirme olayı ve tekil işaret artık commit edilmiş durumda.
    if reflect:
        queue_reflection(ctx, course_id, lesson_id, reserve_budget=check_completion)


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
            conn, ctx.learner_id, lesson_id, request.block_index, request.chosen_option,
        )


@router.post("/{course_id}/lessons/{lesson_id}/code-reveal")
def reveal_code(course_id: int, lesson_id: int, request: PredictionRequest, ctx: CurrentLearner) -> dict:
    """İlk tahmini değerlendirmeye gönderir ve kodun açıklamasını hemen açar."""
    block = _submit_answer(ctx, course_id, lesson_id, request.block_index, request.prediction, CodeBlock)
    return {"explanation": block.explanation}


@router.post("/{course_id}/lessons/{lesson_id}/exercise")
def submit_exercise(course_id: int, lesson_id: int, request: ExerciseRequest, ctx: CurrentLearner) -> dict:
    """İlk alıştırma cevabını değerlendirmeye gönderir ve ders bitişini denetler."""
    _submit_answer(ctx, course_id, lesson_id, request.block_index, request.answer, ExerciseBlock)
    return {"status": "submitted", "note": _EXERCISE_NOTE}


def _submit_answer(
    ctx, course_id, lesson_id, index, answer, block_type: type[ExerciseBlock] | type[CodeBlock],
) -> Block:
    """İlk cevabı commit eder ve değerlendiriciyi arka planda başlatır.

    Sonraki cevaplar kaydedilmez. Boş iş yeri yoksa cevap korunur ve
    değerlendirme yeniden denenebilir duruma geçer.

    Args:
        ctx: Cevabı gönderen sahibin model ayarları.
        course_id: Dersin kursu.
        lesson_id: Bloğu içeren ders.
        index: Cevaplanan bloğun indeksi.
        answer: Açık uçlu cevap veya kod tahmini.
        block_type: İsteğin kabul ettiği tek blok türü.

    Returns:
        Cevabın ait olduğu doğrulanmış blok.

    Raises:
        HTTPException: Blok istenen türde değilse, ders hazır değilse veya model bütçesi doluysa.
    """
    job = _evaluation_job(lesson_id, index)
    reserved = False
    try:
        # Dersin bitişi tahminlere bağlı değildir.
        with _interaction(ctx, course_id, lesson_id, check_completion=block_type is ExerciseBlock) as (conn, content):
            block = _answer_block(content, index, block_type)
            _, submitted, _ = repo.get_lesson_activity(conn, ctx.learner_id, lesson_id)
            if index in submitted:
                return block
            limit_model_operation(ctx)
            repo.add_exercise_submission(conn, ctx.learner_id, lesson_id, index, answer)
            if block_type is CodeBlock:
                repo.log_event(
                    conn, ctx.learner_id, "code_prediction", {"block_index": index, "prediction": answer},
                    course_id=course_id, lesson_id=lesson_id,
                )
            reserved = _reserve_evaluation(job)
            if not reserved:
                repo.set_exercise_evaluation(conn, ctx.learner_id, lesson_id, index, "failed")
    except BaseException:
        if reserved:
            _release_background_job(job)
        raise
    if reserved:
        _start_evaluation(ctx, course_id, lesson_id, index)
    return block


def _answer_block(content, index, block_type=(ExerciseBlock, CodeBlock)) -> ExerciseBlock | CodeBlock:
    """Yalnız aralıktaki ve istenen türdeki açık uçlu cevap bloklarını kabul eder."""
    if 0 <= index < len(content.blocks) and isinstance(content.blocks[index], block_type):
        return content.blocks[index]
    raise HTTPException(422, f"Geçerli bir {'kod' if block_type is CodeBlock else 'alıştırma'} bloğu seç.")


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
    return repo.set_exercise_evaluation(conn, ctx.learner_id, lesson_id, block_index, "failed")


def _fail_evaluation(ctx, course_id, lesson_id, block_index):
    """Bekleyen cevabı hata içeriğini saklamadan yeniden denenebilir yapar."""
    with _interaction(ctx, course_id, lesson_id) as (conn, _):
        repo.set_exercise_evaluation(conn, ctx.learner_id, lesson_id, block_index, "failed")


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
    """Bekleyen cevabı kaynaklarıyla değerlendirir ve terminal durumu commit eder.

    Args:
        ctx: Cevabı gönderen sahibin model ayarları.
        course_id: Bloğun kaynak koleksiyonunu belirleyen kurs.
        lesson_id: Bloğun dersi.
        block_index: Değerlendirilecek alıştırmanın veya kod bloğunun indeksi.
    """
    try:
        with learner_connection(ctx) as conn:
            tree = repo.get_course_tree(conn, ctx.learner_id, course_id)
            _locate(tree, lesson_id)
            content = repo.get_lesson_content(conn, ctx.learner_id, lesson_id)
            block = _answer_block(content, block_index)
            submission = repo.get_pending_exercise_answer(
                conn, ctx.learner_id, lesson_id, block_index,
            )
            if submission is None:
                return
            submission_id, answer = submission
            sources = exercise_sources(conn, tree["embedding_model"], block)
            with traced_for(ctx):
                model = make_llm(replace(ctx, llm_model=tree["llm_model"] or ctx.llm_model))
                result = assess(model, block, sources, answer)
            # Değerlendirme ve olayı ders kilidi altında yazılır, bitiş kararı aynı kaydı görür.
            with _interaction(ctx, course_id, lesson_id, check_evaluation=True) as (writer, _):
                repo.save_exercise_feedback(
                    writer, ctx.learner_id, submission_id, result.verdict, result.feedback,
                    misconception=result.misconception,
                )
            try:
                memory.refresh_learner_model(conn, memory.get_store(), ctx.learner_id)
            except Exception as error:
                logger.warning("Öğrenci modeli yenilenemedi (%s).", type(error).__name__)
    except Exception as error:
        logger.warning("Cevap değerlendirilemedi (%s).", type(error).__name__)
        _fail_evaluation(ctx, course_id, lesson_id, block_index)


def retry_evaluation(ctx: LearnerContext, course_id: int, lesson_id: int, block_index: int) -> dict:
    """Yalnız başarısız değerlendirmeyi aynı cevapla yeniden başlatır."""
    job = _evaluation_job(lesson_id, block_index)
    reserved = False
    try:
        with _interaction(ctx, course_id, lesson_id) as (conn, content):
            _answer_block(content, block_index)
            _recover_evaluation(conn, ctx, lesson_id, block_index)
            if not repo.set_exercise_evaluation(
                conn, ctx.learner_id, lesson_id, block_index, "pending",
            ):
                raise HTTPException(409, "Yalnız başarısız değerlendirme yeniden denenebilir.")
            limit_model_operation(ctx)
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
    """Başarısız alıştırma veya tahmin değerlendirmesi için arka plan işi başlatır."""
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
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id)
        module, lesson, _, _ = _locate(tree, lesson_id)
        # Ders kimlikleri küresel olarak benzersizdir. Bağlantı kapanınca kilit bırakılır.
        if not conn.execute("SELECT pg_try_advisory_lock(%s, %s)", (_CHAT_TURN_LOCK, lesson_id)).fetchone()[0]:
            raise HTTPException(409, "Bu ders için bir sohbet cevabı hazırlanıyor.")
        try:
            with repo.lesson_transaction(conn, ctx.learner_id, course_id, lesson_id):
                content = repo.get_lesson_content(conn, ctx.learner_id, lesson_id)
                if content is None:
                    raise HTTPException(409, "Ders içeriği bulunamadı.")
                _, submitted, _ = repo.get_lesson_activity(conn, ctx.learner_id, lesson_id)
                mode = _chat_mode(content, submitted)
                # Kod tahminleri de gönderimdir, sohbet bağlamı yalnız alıştırmayı taşır.
                exercises = [index for index in submitted if content.blocks[index].type == "exercise"]
                submission = repo.get_exercise_submission(
                    conn, ctx.learner_id, lesson_id, min(exercises),
                ) if mode == "normal" and exercises else None
                limit_model_operation(ctx)
                repo.record_chat_question(conn, ctx.learner_id, lesson_id, message)
        except repo.LessonConflict as error:
            raise HTTPException(409, str(error)) from None

        checkpointer = memory.checkpointer_for(conn, ctx.learner_id)
        config = _chat_config(tree, lesson_id)
        store = memory.get_store()
        learner_model = memory.get_learner_model(conn, store, ctx.learner_id)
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
                notes = TeachingNotesBackend(store, ctx)
                agent = build_chat_agent(model, checkpointer, mode, notes)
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
    turn = last[0]
    return {"answer": turn["content"], "sources": turn["sources"], "mode": turn["mode"]}


def chat_history(ctx: LearnerContext, course_id: int, lesson_id: int) -> list[dict]:
    """Öğrencinin ders sohbetindeki kullanıcı ve asistan mesajlarını döndürür."""
    with learner_connection(ctx) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id)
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
