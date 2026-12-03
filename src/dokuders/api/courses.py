"""Kurs görüşmesini HTTP istekleri arasında sürdürür ve öğrenci beyanlarını alır."""

import json
import logging
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import replace
from threading import Lock, Thread
from typing import Literal
from uuid import uuid4

import psycopg
from fastapi import APIRouter, HTTPException, Request
from langchain_core.messages import HumanMessage
from langgraph.pregel._task_status import read_task_statuses
from langgraph.types import Command
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from dokuders import config, memory
from dokuders.agents.course.agent import build_course_agent, first_message, learner_prompt_parts
from dokuders.agents.course.design import MAX_PROPOSALS, NO_COVERAGE, PROPOSAL_LIMIT, build_design_agent, first_design_message
from dokuders.agents.course.progress import ProgressBoard
from dokuders.agents.course.tools import finished_brief, list_sources
from dokuders.agents.reflector.agent import make_reflector
from dokuders.api.background import read_background, summarize_background
from dokuders.api.learner import CurrentLearner, LearnerContext, limit_model_operation, make_llm
from dokuders.db import repo
from dokuders.learners import BackgroundSummary
from dokuders.lessons.schemas import CourseBrief
from dokuders.observability import traced_for
from dokuders.rag.lazy import ingest_course_pages
from dokuders.teaching_notes import TeachingNotesBackend

router = APIRouter()
logger = logging.getLogger(__name__)
# Görüşme durumunu ve çalışma işaretini yalnız kısa DB işlemlerinde sıralar.
_COURSE_REQUEST_LOCK = 0x444F4B07
_FINISH_NUDGE = "grilling-finish-nudge"
design_progress = ProgressBoard()
# shortcut: Dört iş sınırı süreç başına uygulanır. Birden çok worker gerekirse sınırı DB'de paylaş.
_BACKGROUND_JOB_LIMIT = 4
_design_workers = set()
_design_workers_lock = Lock()


class GoalRequest(BaseModel):
    """Kurs ve rota başlangıcındaki serbest metin hedefini sınırlar."""

    goal: str = Field(min_length=1, max_length=2000)

    @field_validator("goal")
    @classmethod
    def validate_goal(cls, value: str) -> str:
        """Yalnız boşluktan oluşan hedefleri reddeder."""
        if not value.strip():
            raise ValueError("Öğrenme hedefi boş olamaz.")
        return value.strip()


class CourseRequest(GoalRequest):
    """Kurs hedefini ve isteğe bağlı kayıtlı kaynak seçimini taşır."""

    source_slug: str | None = None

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


class DecisionRequest(BaseModel):
    """Onay veya düzeltme isteğini ekrandaki öneri numarasıyla taşır."""

    decision: Literal["approve", "reject"]
    message: str | None = Field(default=None, max_length=2000)
    proposal_number: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_reject_message(self):
        """Düzeltme isteğinde öğrencinin geri bildirimi gereklidir."""
        if self.decision == "reject" and not (self.message or "").strip():
            raise ValueError("Neyin değişmesini istediğini yaz.")
        return self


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
    """Kurs kaydındaki kimliği, kaynak seçimini ve checkpoint deposunu grafiğe bağlar.

    Rota bağlantısını her istekte kayıttan taşır. Böylece ilk çağrı ve
    checkpoint'ten devam aynı kaynak ve soru sınırını kullanır.
    """
    checkpointer = memory.checkpointer_for(conn, ctx.learner_id)
    with traced_for(ctx), model_errors():
        store = memory.get_store()
        graph = build_course_agent(make_llm(ctx), checkpointer, TeachingNotesBackend(store, ctx))
    bound = {"thread_id": course["thread_id"], "source_slug": course["source_slug"]}
    if (path_id := course.get("path_id")) is not None:
        bound.update(path_id=path_id, fixed_source=course["source_slug"])
    return graph, {
        "configurable": bound,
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
            return start_design(
                ctx, course_id, reset=True,
                prepare=lambda: repo.save_course_brief(conn, ctx.learner_id, course_id, brief, cipher=ctx.cipher),
            )
        except ValueError:
            return {
                "status": "error", "message": "Kurs özeti kayıtlı kurs kaynağıyla eşleşmedi.",
                "restart_url": restart_url,
            }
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


def initial_payload(conn, ctx: LearnerContext, course: dict, course_id: int) -> dict:
    """Kayıtlı hedef, öğrenci modeli ve önceki kurslardan ilk mesajı oluşturur.

    Görüşmesi başlatılan kurs geçmiş dışında tutulur. Rota kursunda seviye
    onaylı rotadan alınır ve önceki atlanmayan aşamanın kursu varsa F15
    ertelemeleri de okunur. Yeniden başlayan görüşme aynı bağlamı alır.
    """
    model = memory.get_learner_model(conn, memory.get_store(), ctx.learner_id, cipher=ctx.cipher)
    history = repo.learner_course_history(conn, ctx.learner_id, cipher=ctx.cipher, exclude_course_id=course_id)
    message = first_message(model, course["goal"], course["source_slug"], course_history=history)
    if (path_id := course.get("path_id")) is not None:
        path = repo.get_learning_paths(conn, ctx.learner_id, path_id, cipher=ctx.cipher)[0]["path"]
        index = course["path_stage"]
        stage = path["stages"][index]
        earlier = path["stages"][:index]
        previous = next((pos for pos in reversed(range(index)) if not earlier[pos]["skip"]), None)
        deferred = []
        if previous is not None:
            links = repo.path_course_states(conn, ctx.learner_id, path_id).get(path_id, {})
            if link := links.get(previous):
                tree = repo.get_course_tree(conn, ctx.learner_id, link["id"], cipher=ctx.cipher)
                deferred = [item["topic"] for item in tree["deferred"]]
        data = {
            "rota_hedefi": path["goal"], "rota_seviyesi": path["level"],
            "asama_basligi": stage["title"], "asama_hedefi": stage["goal"],
            "odak_basliklari": [item["title"] for item in stage["focus"]],
            "onceki_asamalar": [item["title"] for item in earlier],
            "onceki_kursta_ertelenenler": deferred,
        }
        message += f"\n\n<rota_baglami>{memory.strip_prompt_tags(json.dumps(data, ensure_ascii=False))}</rota_baglami>"
    return {"messages": [("human", message)]}


@router.get("/sources")
def sources():
    """Kurs seçiminde gösterilecek kayıtlı dokümantasyon kaynaklarını döndürür."""
    return list_sources()


@router.get("/llms")
def llms():
    """Öğrencinin açıkça seçebileceği LLM modellerini döndürür."""
    return config.ALLOWED_LLMS


@router.post("/courses", name="start_course")
def post_course(request: CourseRequest, ctx: CurrentLearner):
    """Kursu kaydeder, öğrenci bağlamını okur ve ilk görüşme adımını çalıştırır."""
    return start_course(request, ctx)


def start_course(
    request: CourseRequest, ctx: LearnerContext, *, path_id: int | None = None, path_stage: int | None = None,
):
    """Kursu açar, isteğe bağlı rota bağlantısını ve ilk görüşme adımını oluşturur.

    Aynı rota aşaması için mevcut kurs kısa istek kilidi altında aranır.
    İlk model çağrısı kilit dışında çalışır. Eşzamanlı tekrar istekleri
    böylece ikinci kurs oluşturmaz ve ilk görüşme bitene kadar beklemez.
    """
    link = {"path_id": path_id, "path_stage": path_stage} if path_id is not None else {}
    if not link:
        limit_model_operation(ctx)
    with learner_connection(ctx) as conn:
        course = {"thread_id": str(uuid4()), "goal": request.goal, "source_slug": request.source_slug, **link}
        with course_lock(conn, ctx):
            existing = (
                repo.path_course_states(conn, ctx.learner_id, path_id).get(path_id, {}).get(path_stage)
                if path_id is not None else None
            )
            if existing is None:
                if link:
                    limit_model_operation(ctx)
                try:
                    course_id = repo.create_course(
                        conn, ctx.learner_id, title="Yeni kurs", goal=request.goal, source_slug=request.source_slug,
                        thread_id=course["thread_id"], embedding_model=config.EMBEDDING_MODEL,
                        llm_model=ctx.llm_model, cipher=ctx.cipher, **link,
                    )
                except repo.PathUnavailableError:
                    raise HTTPException(409, "Rota artık başlatılabilir durumda değil.") from None
                except ValueError:
                    raise HTTPException(400, "Kayıtlı bir dokümantasyon kaynağı seç.") from None
                graph, run = graph_for(conn, ctx, course)
                payload = initial_payload(conn, ctx, course, course_id)
                repo.set_grilling_runner(conn, ctx.learner_id, course_id, course["thread_id"], running=True)

        if existing is not None:
            course_id = existing["id"]
            step = course_step(course_id, ctx) if existing["status"] == "grilling" else {"status": existing["status"]}
            return {"course_id": course_id, **step}

        try:
            step = run_course(conn, ctx, course_id, course, graph, run, payload)
        except Exception:
            # Rota detayı kurs kimliğini görüşme sürerken gösterebilir. Kimliği
            # koru ki diğer istekler aynı kursu mevcut görüşme yeniden başlatmasıyla açabilsin.
            if link:
                raise
            # Bağımsız kursun kimliği ilk yanıt dönmeden istemciye ulaşmaz.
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
                return {"status": "designing"}
            ctx = replace(ctx, llm_model=course["llm_model"] or ctx.llm_model)
            graph, run = graph_for(conn, ctx, course)
            with traced_for(ctx):
                state = graph.get_state(run)
            answers = recorded_answers(conn, ctx, course_id, course, state)
            step = next_step(conn, ctx, course_id, state, answers, running=course["running"])
            if answer is not None:
                if answer.number in answers or step["status"] in {"designing", "expired", "error"}:
                    return step
                if step["status"] != "question" or step["question"]["number"] != answer.number:
                    raise HTTPException(409, "Bu numarada bekleyen bir soru yok. Güncel görüşme adımını aç.")
                if course["running"]:
                    return step
                limit_model_operation(ctx)
                question = step["question"]["question"]
                repo.record_grilling_answer(
                    conn, ctx.learner_id, course_id, question, answer.answer, cipher=ctx.cipher,
                    number=answer.number, thread_id=course["thread_id"],
                )
                payload = Command(resume=answer.answer)
            elif resume and step["status"] == "resuming" and not course["running"]:
                limit_model_operation(ctx)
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
    return restart_grilling(course_id, ctx)


def restart_grilling(course_id: int, ctx: LearnerContext):
    """Aynı kursun tamamlanmamış görüşmesini yeni bir checkpoint thread'inde başlatır."""
    with learner_connection(ctx) as conn:
        with course_lock(conn, ctx):
            course = repo.get_course_grilling(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
            if course["status"] != "grilling" or course["brief"] is not None:
                raise HTTPException(409, "Yalnız tamamlanmamış kurs görüşmeleri yeniden başlatılabilir.")
            if course["running"]:
                raise HTTPException(409, "Görüşme şu anda ilerliyor. Biraz sonra tekrar dene.")
            limit_model_operation(ctx)
            ctx = replace(ctx, llm_model=course["llm_model"] or ctx.llm_model)
            old_thread_id = course["thread_id"]
            course["thread_id"] = str(uuid4())
            graph, run = graph_for(conn, ctx, course)
            payload = initial_payload(conn, ctx, course, course_id)
            repo.set_grilling_runner(
                conn, ctx.learner_id, course_id, old_thread_id, running=True, restart_thread=course["thread_id"],
            )
        try:
            memory.delete_learner_threads(graph.checkpointer, [old_thread_id])
        except Exception as error:
            logger.warning("Önceki kurs checkpoint'i temizlenemedi (%s).", type(error).__name__)
        step = run_course(conn, ctx, course_id, course, graph, run, payload)
        return {"course_id": course_id, **step}


def design_graph(conn, ctx: LearnerContext, course_id: int, course: dict):
    """Tasarım grafiğini kayıtlı kaynak, model ve ayrı checkpoint kimliğiyle kurar."""
    ctx = replace(ctx, llm_model=course["llm_model"] or ctx.llm_model)
    graph = build_design_agent(make_llm(ctx), memory.checkpointer_for(conn, ctx.learner_id))
    run = {
        "configurable": {
            "thread_id": repo.design_thread_id(course["thread_id"], course["design_attempt"]),
            "design_source": course["source_slug"],
            "course_id": course_id,
            # Özel nesne yalnız çalıştırma config'inde yaşar; checkpoint metadata'sına girmez.
            "__learner_context": ctx,
        },
        "recursion_limit": 100,
    }
    return graph, run


def pending_proposal(interrupts) -> bool:
    """Checkpoint'te müfredat için bekleyen tek HITL kesintisini tanır."""
    if len(interrupts) != 1:
        return False
    value = interrupts[0].value
    return isinstance(value, dict) and [
        item["name"] for item in value.get("action_requests", [])
    ] == ["propose_curriculum"]


def run_design(ctx: LearnerContext, course_id: int, decision: dict | None, ingest_only: bool) -> None:
    """Tasarımı veya yüklemeyi iş parçacığına özel gizlilik bağlamında yürütür."""
    checkpointer = None
    thread_id = None
    with traced_for(ctx):
        try:
            with learner_connection(ctx) as conn:
                # İsteğin brief, karar veya yeniden başlatma yazısını commit etmesini bekle.
                with course_lock(conn, ctx):
                    course = repo.get_course_grilling(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
                if not ingest_only:
                    graph, run = design_graph(conn, ctx, course_id, course)
                    checkpointer = graph.checkpointer
                    thread_id = run["configurable"]["thread_id"]
                    if decision is None or "brief" not in graph.get_state(run).values:
                        brief = CourseBrief.model_validate(course["brief"])
                        model = memory.get_learner_model(conn, memory.get_store(), ctx.learner_id, cipher=ctx.cipher)
                        inputs = {
                            "brief": brief.model_dump(mode="json"),
                            "source": {"slug": course["source_slug"], "docs_url": course["docs_url"]},
                            "learner_model": next(iter(learner_prompt_parts(model)), ""),
                        }
                    else:
                        inputs = {}
                    if decision is None:
                        payload = inputs | {"messages": [("human", first_design_message(model, brief, course["docs_url"]))]}
                    else:
                        payload = Command(resume={"decisions": [decision]}, update=inputs)

                    # Güncellemeler öğrenci metni içerebilir. Panoya yalnız araçların özel olayları girer.
                    for _, mode, event in graph.stream(
                        payload, config=run, stream_mode=["updates", "custom"], subgraphs=True,
                    ):
                        if mode == "custom":
                            design_progress.add(course_id, event["stage"], event["text"])

                    state = graph.get_state(run)
                    if pending_proposal(state.interrupts):
                        design_progress.set_status(course_id, "proposal")
                        return
                    if state.values.get("proposal_count", 0) > MAX_PROPOSALS:
                        design_progress.set_status(course_id, "limit")
                        return
                    course = repo.get_course_grilling(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
                    if course["status"] != "active":
                        design_progress.set_status(course_id, "error")
                        return

                # Onay commit edildikten sonra profili aynı işte güncelle. Kaynaklar hazır
                # işaretlenmeden önce yansıtmak, elle başlatılan ilk dersi de korur.
                design_progress.set_status(course_id, "ingesting")
                try:
                    memory.refresh_learner_model(
                        conn, memory.get_store(), ctx.learner_id, reflect=make_reflector(ctx), cipher=ctx.cipher,
                    )
                except Exception as error:
                    # Sağlayıcı hatasında olay konumu ilerlemez, sonraki yansıtma aynı olayları yeniden işler;
                    # kursun kaynak yüklemesi ve ilk dersi yansıtma yüzünden durmamalı.
                    logger.warning("Onay sonrası yansıtma tamamlanamadı (%s).", type(error).__name__)
                ready = ingest_course_pages(ctx, course_id, lambda stage, text: design_progress.add(course_id, stage, text))
                if ready:
                    try:
                        from dokuders.api.lessons import generate_lesson

                        tree = repo.get_course_tree(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
                        if tree["modules"] and tree["modules"][0]["lessons"]:
                            first = tree["modules"][0]["lessons"][0]
                            design_progress.add(course_id, "lesson", "İlk ders yazılıyor…")
                            generate_lesson(ctx, course_id, first["id"])
                    except Exception as error:
                        logger.warning("İlk ders işi tamamlanamadı (%s).", type(error).__name__)
                design_progress.set_status(course_id, "done" if ready else "error")
        except Exception as error:
            logger.warning("Kurs tasarım işi tamamlanamadı (%s).", type(error).__name__)
            design_progress.set_status(course_id, "error")
        finally:
            # Silme, modelin son checkpoint yazısından önce gerçekleşmiş olabilir.
            # Çalışan thread'de kalan bağlam burada bırakılır.
            try:
                with learner_connection(ctx) as conn, course_lock(conn, ctx):
                    repo.get_course_grilling(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
            except HTTPException as error:
                if error.status_code == 404:
                    if checkpointer is not None:
                        memory.delete_learner_threads(checkpointer, [thread_id])
                    design_progress.discard(course_id)
            except Exception as error:
                logger.warning("Tasarım işi sonu denetlenemedi (%s).", type(error).__name__)


def start_design(
    ctx: LearnerContext, course_id: int, *, decision: dict | None = None, reset=False, ingest_only=False,
    prepare: Callable[[], None] | None = None,
) -> dict:
    """İstek kilidi altında işi ayırır ve öğrenciyi bekletmeden iş parçacığını başlatır."""
    with _design_workers_lock:
        current, _ = design_progress.snapshot(course_id)
        if course_id in _design_workers or current in {"designing", "ingesting"}:
            return {"status": current or "designing"}
        if len(_design_workers) >= _BACKGROUND_JOB_LIMIT:
            raise HTTPException(429, "Sunucu meşgul, birazdan tekrar dene.")
        limit_model_operation(ctx)
        _design_workers.add(course_id)

    def worker():
        """Arka plan işi bitince süreçteki yerini boşaltır."""
        try:
            run_design(ctx, course_id, decision, ingest_only)
        finally:
            with _design_workers_lock:
                _design_workers.remove(course_id)

    status = "ingesting" if ingest_only else "designing"
    started = False
    try:
        if prepare is not None:
            prepare()
        design_progress.set_status(course_id, status, reset=reset)
        try:
            Thread(target=worker, daemon=True).start()
            started = True
        except RuntimeError:
            design_progress.set_status(course_id, "error")
    finally:
        if not started:
            with _design_workers_lock:
                _design_workers.remove(course_id)
    return {"status": status}


def design_status(conn, ctx: LearnerContext, course_id: int, course: dict) -> dict:
    """Onay durumunu checkpoint'ten, ders ağacını kalıcı kayıttan döndürür."""
    status, progress = design_progress.snapshot(course_id)
    if status == "ingesting":
        return {"status": "ingesting", "progress": progress}
    if status == "done" or course["status"] in {"active", "completed"}:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
        if all(module["ingested_at"] is not None for module in tree["modules"]):
            return {"status": "ready", "course_tree": tree}
        if status == "designing":
            return {"status": "ingesting", "progress": progress}
    elif status == "designing":
        return {"status": status, "progress": progress}
    elif course["brief"] is not None:
        with traced_for(ctx):
            try:
                if status == "error":
                    # Model başlatılamasa da bekleyen onayı doğrudan checkpoint'ten okuyabil.
                    saver = memory.checkpointer_for(conn, ctx.learner_id)
                    thread_id = repo.design_thread_id(course["thread_id"], course["design_attempt"])
                    saved = saver.get_tuple({"configurable": {"thread_id": thread_id}})
                    values = saved.checkpoint["channel_values"] if saved else {}
                    tasks = read_task_statuses(saved.pending_writes or []) if saved else {}
                    interrupts = [interrupt for task in tasks.values() for interrupt in task.pending_interrupts]
                else:
                    graph, run = design_graph(conn, ctx, course_id, course)
                    state = graph.get_state(run)
                    values, interrupts = state.values, state.interrupts
            except Exception as error:
                logger.warning("Tasarım checkpoint'i okunamadı (%s).", type(error).__name__)
            else:
                if pending_proposal(interrupts):
                    # Eski checkpoint'ler erteleme alanını içermeyebilir.
                    step = {
                        "status": "proposal", "curriculum": {"deferred": [], **values["curriculum"]},
                        "scope_report": values["scope_report"],
                        "proposal_number": values.get("proposal_count", 0) + 1,
                        "progress": progress,
                    }
                    if status == "error":
                        step["error"] = "Son karar işlenemedi. Tekrar deneyebilirsin."
                    return step
                report = values.get("scope_report")
                if report is not None and not report["covered"]:
                    status = "no_coverage"
                elif values.get("proposal_count", 0) > MAX_PROPOSALS:
                    status = "limit"

    message = "Kurs tasarımı tamamlanamadı. Yeniden başlatabilirsin."
    if course["status"] in {"active", "completed"}:
        message = "Bazı sayfalar yüklenemedi. Yüklemeyi yeniden deneyebilirsin."
    elif status == "limit":
        message = PROPOSAL_LIMIT
    elif status == "no_coverage":
        message = NO_COVERAGE
    return {"status": "error", "message": message, "restart_url": f"/courses/{course_id}/design/restart"}


@router.get("/courses/{course_id}/design")
def course_design(course_id: int, ctx: CurrentLearner):
    """Öğrencinin sahip olduğu kursun tasarım adımını döndürür."""
    return get_design(course_id, ctx)


def get_design(course_id: int, ctx: LearnerContext):
    """Öğrencinin sahip olduğu kursun tasarım adımını döndürür."""
    with traced_for(ctx), learner_connection(ctx) as conn, course_lock(conn, ctx):
        course = repo.get_course_grilling(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
        return design_status(conn, ctx, course_id, course)


@router.post("/courses/{course_id}/design/decision")
def course_design_decision(course_id: int, request: DecisionRequest, ctx: CurrentLearner):
    """Güncel önerinin kararını olay olarak yazar ve grafiği arka planda sürdürür."""
    return decide(course_id, request, ctx)


def decide(course_id: int, request: DecisionRequest, ctx: LearnerContext):
    """Güncel önerinin kararını olay olarak yazar ve grafiği arka planda sürdürür."""
    with traced_for(ctx), learner_connection(ctx) as conn, course_lock(conn, ctx):
        course = repo.get_course_grilling(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
        step = design_status(conn, ctx, course_id, course)
        if step["status"] in {"designing", "ingesting", "ready"}:
            return step
        if step["status"] != "proposal" or request.proposal_number != step["proposal_number"]:
            raise HTTPException(409, "Bu numarada bekleyen bir müfredat önerisi yok.")
        message = (request.message or "").strip() or None

        def log_decision():
            """Kapasite ayrıldıktan sonra kararı olay günlüğüne yazar."""
            repo.log_event(
                conn, ctx.learner_id, "curriculum_decision", {"decision": request.decision, "message": message},
                course_id=course_id, cipher=ctx.cipher,
            )

        decision = {"type": request.decision}
        if request.decision == "reject":
            decision["message"] = message
        return start_design(ctx, course_id, decision=decision, prepare=log_decision)


@router.post("/courses/{course_id}/design/restart")
def course_design_restart(course_id: int, ctx: CurrentLearner):
    """Onay öncesinde yeni thread açar veya eksik belge yüklemesini yeniden dener."""
    return restart_design(course_id, ctx)


def restart_design(course_id: int, ctx: LearnerContext):
    """Onay öncesinde yeni thread açar veya eksik belge yüklemesini yeniden dener."""
    with traced_for(ctx), learner_connection(ctx) as conn, course_lock(conn, ctx):
        course = repo.get_course_grilling(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
        status, _ = design_progress.snapshot(course_id)
        if course["brief"] is None:
            raise HTTPException(409, "Kurs özeti tamamlanmalı.")
        if status in {"designing", "ingesting"}:
            return {"status": status}
        if course["status"] in {"active", "completed"}:
            step = design_status(conn, ctx, course_id, course)
            return step if step["status"] == "ready" else start_design(ctx, course_id, reset=True, ingest_only=True)
        def restart():
            """Kapasite ayrıldıktan sonra tasarım checkpoint’ini yeniler."""
            checkpointer = memory.checkpointer_for(conn, ctx.learner_id)
            memory.delete_learner_threads(checkpointer, [
                repo.design_thread_id(course["thread_id"], course["design_attempt"]),
            ])
            repo.restart_course_design(conn, ctx.learner_id, course_id)

        return start_design(ctx, course_id, reset=True, prepare=restart)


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
    limit_model_operation(ctx)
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
    from dokuders.api.lessons import discard_reflections

    with learner_connection(ctx) as conn, course_lock(conn, ctx):
        # DB kimliği silinmeden önce doğru yardımcı depoları hazırla.
        store = memory.get_store()
        checkpointer = memory.checkpointer_for(conn, ctx.learner_id)
        thread_ids = repo.delete_learner(conn, ctx.learner_id)
        memory.delete_learner_threads(checkpointer, thread_ids)
        memory.delete_learner_memory(store, ctx.learner_id)
    discard_reflections(ctx.learner_id)
