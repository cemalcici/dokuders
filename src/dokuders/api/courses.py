"""Kurs görüşmesini HTTP istekleri arasında sürdürür ve öğrenci beyanlarını alır."""

import logging
from contextlib import contextmanager
from dataclasses import replace
from uuid import uuid4

import psycopg
from fastapi import APIRouter, HTTPException, Request
from langchain_core.messages import HumanMessage
from langgraph.types import Command
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from dokuders import config, memory
from dokuders.agents.course.agent import build_course_agent, first_message
from dokuders.agents.course.tools import finished_brief, list_sources
from dokuders.api.background import read_background, summarize_background
from dokuders.api.learner import CurrentLearner, LearnerContext, make_llm
from dokuders.db import repo
from dokuders.learners import BackgroundSummary
from dokuders.observability import traced_for

router = APIRouter()
logger = logging.getLogger(__name__)
# Görüşme durumunu ve çalışma işaretini yalnız kısa DB işlemlerinde sıralar.
_COURSE_REQUEST_LOCK = 0x444F4B07
_FINISH_NUDGE = "grilling-finish-nudge"


class CourseRequest(BaseModel):
    """Kurs hedefini ve isteğe bağlı kayıtlı kaynak seçimini taşır."""

    goal: str = Field(min_length=1, max_length=2000)
    source_slug: str | None = None

    @field_validator("goal")
    @classmethod
    def validate_goal(cls, value: str) -> str:
        """Yalnız boşluktan oluşan hedefleri reddeder."""
        if not value.strip():
            raise ValueError("Kurs hedefi boş olamaz.")
        return value.strip()


class AnswerRequest(BaseModel):
    """Cevabı ve yeniden gönderimde ekrandaki soru numarasını taşır."""

    answer: str = Field(min_length=1, max_length=500)
    number: int = Field(ge=1, le=8)

    @field_validator("answer")
    @classmethod
    def validate_answer(cls, value: str) -> str:
        """Yalnız boşluktan oluşan cevapları reddeder."""
        if not value.strip():
            raise ValueError("Cevap boş olamaz.")
        return value.strip()


@contextmanager
def model_errors():
    """Sağlayıcı hatalarını hassas veri taşımayan Türkçe HTTP hatalarına çevirir."""
    try:
        yield
    except HTTPException:
        raise
    except Exception as error:
        status = getattr(error, "status_code", None)
        messages = {
            401: "OpenRouter anahtarı geçersiz.",
            402: "OpenRouter kredisi yetersiz.",
            429: "OpenRouter istek sınırına ulaşıldı. Biraz sonra tekrar dene.",
        }
        if isinstance(status, int) and status in messages:
            raise HTTPException(status, messages[status]) from None
        raise HTTPException(502, "Model çağrısı tamamlanamadı.") from None


@contextmanager
def learner_connection(ctx: LearnerContext):
    """Öğrenciye ait işlemler için autocommit bağlantısı açar ve kayıp kaydı 404'e çevirir."""
    with psycopg.connect(config.get_pg_dsn(), autocommit=True) as conn:
        try:
            yield conn
        except LookupError:
            raise HTTPException(404, "Öğrenci veya kurs bulunamadı.") from None


@contextmanager
def course_lock(conn, ctx: LearnerContext):
    """Checkpoint okuma, cevap kaydı ve çalışma işareti için kısa transaction açar."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (_COURSE_REQUEST_LOCK, ctx.learner_id))
        yield


def graph_for(conn, ctx: LearnerContext, course: dict):
    """Kurs thread'ini, seçili kaynağı ve öğrenci checkpoint deposunu grafiğe bağlar."""
    checkpointer = memory.checkpointer_for(conn, ctx.learner_id)
    with traced_for(ctx), model_errors():
        graph = build_course_agent(make_llm(ctx), checkpointer)
    return graph, {
        "configurable": {"thread_id": course["thread_id"], "source_slug": course["source_slug"]},
        "recursion_limit": 100,
    }


def invoke_grilling(graph, run: dict, ctx: LearnerContext, payload):
    """Grafiği sürdürür ve erken biten görüşmeyi thread başına bir kez uyarır."""
    with traced_for(ctx), model_errors():
        graph.invoke(payload, config=run)
        state = graph.get_state(run)
        messages = state.values.get("messages", [])
        if not state.next and not state.interrupts and finished_brief(messages) is None and not any(
            message.id == _FINISH_NUDGE for message in messages
        ):
            nudge = HumanMessage(content="Görüşmeyi finish_grilling ile bitir.", id=_FINISH_NUDGE)
            graph.invoke({"messages": [nudge]}, config=run)
            state = graph.get_state(run)
    return state


def recorded_answers(conn, ctx: LearnerContext, course_id: int, course: dict, state) -> dict[int, str]:
    """Grafik cevapları ile görüşmeye ait kalıcı olayları soru numarasına göre birleştirir."""
    answers = {
        number: item["answer"]
        for number, item in enumerate(state.values.get("grilling_answers", []), start=1)
    }
    for row in repo.grilling_answers(conn, ctx.learner_id, course_id, course["thread_id"], cipher=ctx.cipher):
        item = row["payload"]
        answers.setdefault(item["number"], item["answer"])
    return answers


def next_step(conn, ctx: LearnerContext, course_id: int, state, answers: dict[int, str], *, running=False) -> dict:
    """Görüşmeyi bekleyen soru, devam edilebilir adım, bitiş veya yeniden başlatma olarak sunar."""
    if state.interrupts:
        question = state.interrupts[0].value
        if question["number"] not in answers:
            return {"status": "question", "question": question}

    if running or state.next:
        number = state.interrupts[0].value["number"] if state.interrupts else max(answers, default=0)
        return {"status": "resuming", "answer": answers.get(number), "resume_url": f"/courses/{course_id}/resume"}

    restart_url = f"/courses/{course_id}/restart"
    if not state.values and ctx.kind == "visitor":
        return {
            "status": "expired", "message": "Görüşme oturumunun süresi doldu. Görüşmeyi yeniden başlatabilirsin.",
            "restart_url": restart_url,
        }

    brief = finished_brief(state.values.get("messages", []))
    if brief is not None:
        try:
            repo.save_course_brief(conn, ctx.learner_id, course_id, brief, cipher=ctx.cipher)
        except ValueError:
            return {
                "status": "error", "message": "Kurs özeti kayıtlı kurs kaynağıyla eşleşmedi.",
                "restart_url": restart_url,
            }
        return {"status": "done", "brief": brief}
    return {
        "status": "error", "message": "Kurs görüşmesi tamamlanamadı. Görüşmeyi yeniden başlatabilirsin.",
        "restart_url": restart_url,
    }


def run_course(conn, ctx: LearnerContext, course_id: int, course: dict, graph, run: dict, payload, *, refresh=False) -> dict:
    """Modeli DB kilidi dışında çalıştırır ve çalışma işaretini sonunda kaldırır."""
    thread_id = course["thread_id"]
    try:
        if refresh:
            memory.refresh_learner_model(conn, memory.get_store(), ctx.learner_id, cipher=ctx.cipher)
        state = invoke_grilling(graph, run, ctx, payload)
        with course_lock(conn, ctx):
            current = repo.get_course_grilling(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
            answers = recorded_answers(conn, ctx, course_id, current, state)
            return next_step(conn, ctx, course_id, state, answers)
    finally:
        with course_lock(conn, ctx):
            try:
                repo.get_course_grilling(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
            except LookupError:
                # Silme, model dönmeden önce gerçekleştiyse son checkpoint yazısını da temizle.
                memory.delete_learner_threads(graph.checkpointer, [thread_id])
            else:
                repo.set_grilling_runner(conn, ctx.learner_id, course_id, thread_id, running=False)


def initial_payload(conn, ctx: LearnerContext, course: dict) -> dict:
    """Kayıtlı hedef ve güncel öğrenci modelinden ilk mesajı oluşturur."""
    model = memory.get_learner_model(conn, memory.get_store(), ctx.learner_id, cipher=ctx.cipher)
    return {"messages": [("human", first_message(model, course["goal"], course["source_slug"]))]}


@router.get("/sources")
def sources():
    """Kurs seçiminde gösterilecek kayıtlı dokümantasyon kaynaklarını döndürür."""
    return list_sources()


@router.get("/llms")
def llms():
    """Öğrencinin açıkça seçebileceği LLM modellerini döndürür."""
    return config.ALLOWED_LLMS


@router.post("/courses")
def start_course(request: CourseRequest, ctx: CurrentLearner):
    """Kursu kaydeder, öğrenci bağlamını okur ve ilk görüşme adımını çalıştırır."""
    with learner_connection(ctx) as conn:
        course = {"thread_id": str(uuid4()), "goal": request.goal, "source_slug": request.source_slug}
        graph, run = graph_for(conn, ctx, course)
        with course_lock(conn, ctx):
            payload = initial_payload(conn, ctx, course)
            try:
                course_id = repo.create_course(
                    conn, ctx.learner_id, title="Yeni kurs", goal=request.goal, source_slug=request.source_slug,
                    thread_id=course["thread_id"], embedding_model=config.EMBEDDING_MODEL,
                    llm_model=ctx.llm_model, cipher=ctx.cipher,
                )
            except ValueError:
                raise HTTPException(400, "Kayıtlı bir dokümantasyon kaynağı seç.") from None
            repo.set_grilling_runner(conn, ctx.learner_id, course_id, course["thread_id"], running=True)

        try:
            step = run_course(conn, ctx, course_id, course, graph, run, payload)
        except Exception:
            # İlk adım gösterilmeden kesilen kurs istemci tarafından tekrar açılamaz.
            try:
                with course_lock(conn, ctx):
                    memory.delete_learner_threads(graph.checkpointer, [course["thread_id"]])
                    repo.discard_failed_course_start(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
            except Exception as cleanup_error:
                logger.warning("Başarısız kurs başlangıcı temizlenemedi (%s).", type(cleanup_error).__name__)
            raise
        return {"course_id": course_id, **step}


def course_step(course_id: int, ctx: LearnerContext, *, answer: AnswerRequest | None = None, resume=False) -> dict:
    """Güncel adımı okur veya bekleyen işi tek bir çalıştırıcıya verir."""
    with learner_connection(ctx) as conn:
        with course_lock(conn, ctx):
            course = repo.get_course_grilling(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
            if course["brief"] is not None:
                return {"status": "done", "brief": course["brief"]}
            ctx = replace(ctx, llm_model=course["llm_model"] or ctx.llm_model)
            graph, run = graph_for(conn, ctx, course)
            with traced_for(ctx):
                state = graph.get_state(run)
            answers = recorded_answers(conn, ctx, course_id, course, state)
            step = next_step(conn, ctx, course_id, state, answers, running=course["running"])
            if answer is not None:
                if answer.number in answers or step["status"] in {"done", "expired", "error"}:
                    return step
                if step["status"] != "question" or step["question"]["number"] != answer.number:
                    raise HTTPException(409, "Bu numarada bekleyen bir soru yok. Güncel görüşme adımını aç.")
                if course["running"]:
                    return step
                question = step["question"]["question"]
                repo.record_grilling_answer(
                    conn, ctx.learner_id, course_id, question, answer.answer, cipher=ctx.cipher,
                    number=answer.number, thread_id=course["thread_id"],
                )
                payload = Command(resume=answer.answer)
            elif resume and step["status"] == "resuming" and not course["running"]:
                payload = Command(resume=step["answer"]) if state.interrupts else None
            else:
                return step
            repo.set_grilling_runner(conn, ctx.learner_id, course_id, course["thread_id"], running=True)
        return run_course(conn, ctx, course_id, course, graph, run, payload, refresh=isinstance(payload, Command))


@router.post("/courses/{course_id}/answer")
def answer_course(course_id: int, request: AnswerRequest, ctx: CurrentLearner):
    """Güncel soru numarasına cevabı kaydeder ve görüşmeyi sürdürür."""
    return course_step(course_id, ctx, answer=request)


@router.get("/courses/{course_id}/grilling")
def course_grilling(course_id: int, ctx: CurrentLearner):
    """Kaydedilmiş brief'i veya görüşmenin güncel adımını döndürür."""
    return course_step(course_id, ctx)


@router.post("/courses/{course_id}/resume")
def resume_course(course_id: int, ctx: CurrentLearner):
    """Kaydedilmiş cevaptan sonraki bekleyen adımı yeni cevap almadan sürdürür."""
    return course_step(course_id, ctx, resume=True)


@router.post("/courses/{course_id}/restart")
def restart_course(course_id: int, ctx: CurrentLearner):
    """Aynı kursun tamamlanmamış görüşmesini yeni bir checkpoint thread'inde başlatır."""
    with learner_connection(ctx) as conn:
        with course_lock(conn, ctx):
            course = repo.get_course_grilling(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
            if course["status"] != "grilling" or course["brief"] is not None:
                raise HTTPException(409, "Yalnız tamamlanmamış kurs görüşmeleri yeniden başlatılabilir.")
            if course["running"]:
                raise HTTPException(409, "Görüşme şu anda ilerliyor. Biraz sonra tekrar dene.")
            ctx = replace(ctx, llm_model=course["llm_model"] or ctx.llm_model)
            old_thread_id = course["thread_id"]
            course["thread_id"] = str(uuid4())
            graph, run = graph_for(conn, ctx, course)
            payload = initial_payload(conn, ctx, course)
            repo.set_grilling_runner(
                conn, ctx.learner_id, course_id, old_thread_id, running=True, restart_thread=course["thread_id"],
            )
        try:
            memory.delete_learner_threads(graph.checkpointer, [old_thread_id])
        except Exception as error:
            logger.warning("Önceki kurs checkpoint'i temizlenemedi (%s).", type(error).__name__)
        step = run_course(conn, ctx, course_id, course, graph, run, payload)
        return {"course_id": course_id, **step}


def import_background(ctx: LearnerContext, raw: str | bytes) -> BackgroundSummary:
    """Ham özgeçmişi loglamadan, saklamadan veya döndürmeden beyanı kaydeder.

    Profil yenilemesi commit edilmiş olayı görür. Ham içerik yalnızca
    özet çıkarımına gider, repository'ye yalnız doğrulanmış şema ulaşır.

    Args:
        ctx: Sahiplik, şifreleme ve LLM bağlamı.
        raw: Geçici PDF baytları veya yapıştırılmış metin.

    Returns:
        Kaydedilen mesleki beyan özeti.
    """
    # Sağlayıcı ve şema hatalarında ham özgeçmiş istemciye yansımasın.
    with model_errors():
        summary = BackgroundSummary.model_validate(summarize_background(ctx, raw))
    with learner_connection(ctx) as conn:
        # Yalnız yapılandırılmış özeti ve ondan türetilen modeli kalıcılaştır.
        repo.record_background_import(conn, ctx.learner_id, summary, cipher=ctx.cipher)
        memory.refresh_learner_model(conn, memory.get_store(), ctx.learner_id, cipher=ctx.cipher)
    return summary


@router.post("/learner/background")
async def learner_background(request: Request, ctx: CurrentLearner) -> BackgroundSummary:
    """JSON veya PDF özgeçmişini alır ve senkron çıkarımı thread pool'da çalıştırır."""
    raw = await read_background(request)
    return await run_in_threadpool(import_background, ctx, raw)


@router.delete("/learner", status_code=204)
def delete_learner(ctx: CurrentLearner) -> None:
    """Ziyaretçinin SQL verisini, profilini ve bellek içi checkpoint'lerini siler.

    Devam eden model çağrısı son yazısından sonra silinen thread'i yeniden temizler.

    Args:
        ctx: Silinecek ziyaretçinin bağlamı.

    Raises:
        HTTPException: İsteği yapan kişi site sahibiyse.
    """
    if ctx.kind != "visitor":
        raise HTTPException(403, "Bu işlem yalnız ziyaretçiler için kullanılabilir.")
    with learner_connection(ctx) as conn, course_lock(conn, ctx):
        # DB kimliği silinmeden önce doğru yardımcı depoları hazırla.
        store = memory.get_store()
        checkpointer = memory.checkpointer_for(conn, ctx.learner_id)
        thread_ids = repo.delete_learner(conn, ctx.learner_id)
        memory.delete_learner_threads(checkpointer, thread_ids)
        memory.delete_learner_memory(store, ctx.learner_id)
