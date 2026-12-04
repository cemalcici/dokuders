"""Öğrenme rotalarının görüşmesini, onayını ve tek kaynaklı kurs aşamalarını sunar."""

import logging
from collections.abc import Set
from textwrap import shorten
from threading import Lock, Thread
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Path, Response
from langgraph.pregel._task_status import read_task_statuses
from langgraph.types import Command

from dokuders import memory
from dokuders.agents.course.design import MAX_PROPOSALS
from dokuders.agents.course.progress import ProgressBoard
from dokuders.agents.path.agent import build_path_agent, first_path_message
from dokuders.agents.path.tools import PATH_PROPOSAL_LIMIT
from dokuders.api.courses import (
    AnswerRequest,
    CourseRequest,
    DecisionRequest,
    GoalRequest,
    course_lock,
    learner_connection,
    start_course,
)
from dokuders.api.learner import (
    CurrentLearner,
    LearnerContext,
    limit_model_operation,
    make_llm,
)
from dokuders.db import repo
from dokuders.lessons.schemas import LearningPath, PathStage
from dokuders.observability import traced_for

router = APIRouter(prefix="/paths")
PathId = Annotated[int, Path(ge=1, le=2**31 - 1)]
StageIndex = Annotated[int, Path(ge=0, le=5)]
logger = logging.getLogger(__name__)
path_progress = ProgressBoard()
# shortcut: Kurs tasarımı gibi rota işleri de tek API sürecinde sahiplenilir. Çoklu worker'da sahipliği DB'ye taşı.
_PATH_JOB_LIMIT = 4
_workers = set()
_workers_lock = Lock()


def path_config(thread_id: str) -> dict:
    """Checkpoint kimliğini ve çok kaynaklı TOC ilerleme işaretini bağlar."""
    return {"configurable": {"thread_id": thread_id, "path_run": True}, "recursion_limit": 100}


def pending_path_step(checkpointer, run: dict) -> tuple[dict | None, dict, bool]:
    """Model kurmadan checkpoint durumunu, bekleyen kesintiyi ve görev hatasını okur.

    Durumun None olması checkpoint'in bütünüyle eksik olduğunu gösterir.
    """
    saved = checkpointer.get_tuple(run)
    if saved is None:
        return None, {}, False
    tasks = read_task_statuses(saved.pending_writes or [])
    interrupts = [item.value for task in tasks.values() for item in task.pending_interrupts]
    failed = any(task.error is not None and not task.finished for task in tasks.values())
    return saved.checkpoint["channel_values"], interrupts[0] if len(interrupts) == 1 else {}, failed


def stage_views(stages: list[dict], links: dict[int, dict], deleted: Set[int] = frozenset()) -> list[dict]:
    """Aşama durumlarını atlama kararı, kurs ilerlemesi ve silme geçmişinden türetir."""
    views = []
    for index, stage in enumerate(stages):
        link = links.get(index)
        if stage["skip"]:
            state = "skipped"
        elif link is None:
            state = "deleted" if index in deleted else "not_started"
        else:
            state = "done" if link["done"] else "in_progress"
        views.append(stage | {"index": index, "course_id": link["id"] if link else None, "state": state})
    return views


def approved_status(stages: list[dict]) -> str:
    """Üst durumu, arayüzün gördüğü aşamalarla aynı anlık ilerlemeden hesaplar."""
    return "done" if all(stage["state"] in {"done", "skipped"} for stage in stages) else "active"


def path_step(conn, ctx: LearnerContext, row: dict) -> dict:
    """Onaylı rotayı, bekleyen soruyu veya numaralı öneriyi arayüze dönüştürür."""
    path_id = row["id"]
    phase, progress = path_progress.snapshot(path_id)
    step = {"path_id": path_id, "status": row["status"], "progress": progress, "stages": []}
    approved = row["path"]
    values, pending, failed = None, {}, False
    if approved is None:
        with _workers_lock:
            running = path_id in _workers
        if running and phase == "designing":
            return step | {"status": "grilling", "running": True}
        saver = memory.checkpointer_for(conn, ctx.learner_id)
        values, pending, failed = pending_path_step(saver, path_config(row["thread_id"]))
        if approved := (values or {}).get("approved_path"):
            # Grafik kararı kaydettikten sonra SQL yazısı yarıda kaldıysa aynı onayı tamamla.
            repo.save_path_state(
                conn, ctx.learner_id, path_id, "active", path=LearningPath.model_validate(approved),
            )
    if approved is not None:
        links = repo.path_course_states(conn, ctx.learner_id, path_id).get(path_id, {})
        deleted = repo.deleted_path_stages(conn, ctx.learner_id, path_id).get(path_id, frozenset())
        stages = stage_views(approved["stages"], links, deleted)
        return step | {"path": approved, "stages": stages, "status": approved_status(stages)}

    if pending.get("type") == "question":
        return step | {"status": "grilling", "question": pending}
    if pending.get("type") == "proposal" and values and values.get("proposal"):
        proposal = values["proposal"] | {"proposal_number": pending["proposal_number"]}
        return step | {"status": "proposal", "proposal": proposal}

    message = "Rota görüşmesi tamamlanamadı. Hedefinle yeni bir rota açabilirsin."
    if values and failed and (action := values.get("last_action")):
        step["retry"] = action
        message = "Son rota adımı tamamlanamadı. Aynı isteği tekrar gönderebilirsin."
    elif values and values.get("proposal_count", 0) >= MAX_PROPOSALS:
        message = PATH_PROPOSAL_LIMIT
    if row["status"] != "error":
        repo.save_path_state(conn, ctx.learner_id, path_id, "error")
    return step | {"status": "error", "message": message}


def run_path(ctx: LearnerContext, path_id: int, resume: Command | None, *, retry: bool) -> None:
    """Grafiği kilit dışında çalıştırır ve yalnız onaylı rotayı kalıcılaştırır.

    Hazırlıkta kısa istek kilidi başlangıç satırının commit edilmesini bekler.
    Çalışırken öğrenci silinirse son checkpoint yazısı da burada bırakılır.
    """
    saver = None
    thread_id = None
    with traced_for(ctx):
        try:
            with learner_connection(ctx) as conn:
                with course_lock(conn, ctx):
                    row = repo.get_learning_paths(conn, ctx.learner_id, path_id)[0]
                    thread_id = row["thread_id"]
                    saver = memory.checkpointer_for(conn, ctx.learner_id)
                run = path_config(thread_id)
                try:
                    graph = build_path_agent(make_llm(ctx), saver)
                    if resume is None and not retry:
                        model = memory.get_learner_model(conn, memory.get_store(), ctx.learner_id)
                        history = repo.learner_course_history(conn, ctx.learner_id)
                        message = first_path_message(model, row["goal"], course_history=history)
                        payload = {"messages": [("human", message)], "learner_goal": row["goal"]}
                    else:
                        payload = resume
                    for event in graph.stream(payload, config=run, stream_mode="custom"):
                        path_progress.add(path_id, event["stage"], event["text"])
                except Exception as error:
                    # Hata mesajı model girdisini içerebilir. Son güvenli checkpoint yeniden okunabilir.
                    logger.warning("Rota modeli tamamlanamadı (%s).", type(error).__name__)

                with course_lock(conn, ctx):
                    values, pending, _ = pending_path_step(saver, run)
                    approved = (values or {}).get("approved_path")
                    status = {"question": "grilling", "proposal": "proposal"}.get(pending.get("type"), "error")
                    if approved is not None:
                        status = "active"
                        approved = LearningPath.model_validate(approved)
                    repo.save_path_state(conn, ctx.learner_id, path_id, status, path=approved)
                    path_progress.set_status(path_id, status)
        except HTTPException as error:
            if error.status_code == 404:
                if saver is not None:
                    memory.delete_learner_threads(saver, [thread_id])
                path_progress.discard(path_id)
            else:
                path_progress.set_status(path_id, "error")
        except Exception as error:
            logger.warning("Rota işi tamamlanamadı (%s).", type(error).__name__)
            path_progress.set_status(path_id, "error")


def launch_path(ctx: LearnerContext, path_id: int, resume: Command | None = None, *, retry=False) -> dict:
    """Öğrenci başına istek kilidi altında bir iş ayırır ve istemciye hemen döner."""
    with _workers_lock:
        if path_id in _workers:
            return {"path_id": path_id, "status": "grilling", "running": True}
        if len(_workers) >= _PATH_JOB_LIMIT:
            raise HTTPException(429, "Sunucu meşgul, birazdan tekrar dene.")
        limit_model_operation(ctx)
        path_progress.set_status(path_id, "designing", reset=True)
        _workers.add(path_id)

    def worker():
        """Arka plan işinin ayırdığı kapasiteyi hata halinde de geri verir."""
        try:
            run_path(ctx, path_id, resume, retry=retry)
        finally:
            with _workers_lock:
                _workers.remove(path_id)

    try:
        Thread(target=worker, daemon=True).start()
    except RuntimeError:
        with _workers_lock:
            _workers.remove(path_id)
        path_progress.discard(path_id)
        raise HTTPException(503, "Rota işi başlatılamadı. Tekrar dene.") from None
    return {"path_id": path_id, "status": "grilling", "running": True}


def start_path(ctx: LearnerContext, goal: str) -> dict:
    """Yeni rota satırını açar ve ilk görüşmeyi arka plana alır."""
    goal = GoalRequest(goal=goal).goal
    with traced_for(ctx), learner_connection(ctx) as conn, course_lock(conn, ctx):
        path_id = repo.create_learning_path(conn, ctx.learner_id, goal, str(uuid4()))
        return launch_path(ctx, path_id)


def get_path(ctx: LearnerContext, path_id: int) -> dict:
    """Öğrencinin rotasını, güncel kesintisini ve aşama ilerlemesini okur."""
    with traced_for(ctx), learner_connection(ctx) as conn, course_lock(conn, ctx):
        row = repo.get_learning_paths(conn, ctx.learner_id, path_id)[0]
        return path_step(conn, ctx, row)


def delete_path(path_id: int, ctx: LearnerContext) -> None:
    """Canlı işi olmayan rotayı ve görüşme checkpoint'ini siler."""
    with learner_connection(ctx) as conn, course_lock(conn, ctx):
        with _workers_lock:
            running = path_id in _workers
        if running:
            raise HTTPException(409, "Rota üzerinde bir iş sürüyor. Bitince tekrar dene.")
        thread_id = repo.delete_learning_path(conn, ctx.learner_id, path_id)
        memory.checkpointer_for(conn, ctx.learner_id).delete_thread(thread_id)
    path_progress.discard(path_id)


def answer_path(ctx: LearnerContext, path_id: int, answer: str, number: int) -> dict:
    """Yalnız güncel soru numarasının cevabıyla grafiği sürdürür.

    Model cevaptan sonraki adımda kesilirse aynı numarayla yeniden gelen
    istek kayıtlı cevabı korur ve yalnız başarısız görevi çalıştırır.
    """
    request = AnswerRequest(answer=answer, number=number)
    with traced_for(ctx), learner_connection(ctx) as conn, course_lock(conn, ctx):
        row = repo.get_learning_paths(conn, ctx.learner_id, path_id)[0]
        step = path_step(conn, ctx, row)
        if step.get("running"):
            return step
        action = {"type": "answer", "number": request.number}
        if step.get("retry") == action:
            return launch_path(ctx, path_id, retry=True)
        if step.get("question", {}).get("number") != request.number:
            raise HTTPException(409, "Bu numarada bekleyen bir rota sorusu yok.")
        return launch_path(ctx, path_id, Command(resume=request.answer, update={"last_action": action}))


def decide_path(ctx: LearnerContext, path_id: int, decision: str, message: str | None, proposal_number: int) -> dict:
    """Güncel öneriyi onaylar veya öğrencinin düzeltmesiyle bir sonraki öneriyi başlatır."""
    request = DecisionRequest(decision=decision, message=message, proposal_number=proposal_number)
    with traced_for(ctx), learner_connection(ctx) as conn, course_lock(conn, ctx):
        row = repo.get_learning_paths(conn, ctx.learner_id, path_id)[0]
        step = path_step(conn, ctx, row)
        if step.get("running") or (step["status"] in {"active", "done"} and request.decision == "approve"):
            return step
        action = {"type": request.decision, "number": request.proposal_number}
        if step.get("retry") == action:
            return launch_path(ctx, path_id, retry=True)
        if step.get("proposal", {}).get("proposal_number") != request.proposal_number:
            raise HTTPException(409, "Bu numarada bekleyen bir rota önerisi yok.")
        response = {"type": request.decision}
        if request.decision == "reject":
            response["message"] = request.message.strip()
        return launch_path(ctx, path_id, Command(resume=response, update={"last_action": action}))


def list_paths(ctx: LearnerContext) -> list[dict]:
    """Rota başlıklarını ve yalnız gerçekten biten aşamaların sayısını listeler."""
    with traced_for(ctx), learner_connection(ctx) as conn:
        rows = repo.get_learning_paths(conn, ctx.learner_id)
        links = repo.path_course_states(conn, ctx.learner_id)
        result = []
        for row in rows:
            stages = (row["path"] or {}).get("stages", [])
            views = stage_views(stages, links.get(row["id"], {}))
            result.append({
                "id": row["id"],
                # Yarım rotaların ortak yer tutucu adı, silerken hangisi olduğunu göstermez.
                "title": row["title"] if row["path"] is not None else shorten(row["goal"], 80, placeholder="…"),
                "status": approved_status(views) if row["path"] is not None else row["status"],
                "stage_count": sum(not stage.get("skip") for stage in stages), "completed_stage_count": sum(view["state"] == "done" for view in views),
            })
        return result


def start_stage(ctx: LearnerContext, path_id: int, index: int, *, recreate: bool = False) -> dict:
    """Onaylı rotada bir aşamanın tek kaynaklı kursunu açar veya mevcut kursu döndürür.

    İndeks sıfır tabanlıdır. Tamamlanmamış ön koşullar yalnız arayüz
    uyarısını belirler. Tekilleştirme kurs oluşturma kilidinde yapılır.
    """
    with traced_for(ctx), learner_connection(ctx) as conn:
        row = repo.get_learning_paths(conn, ctx.learner_id, path_id)[0]
        if row["path"] is None:
            raise HTTPException(409, "Önce öğrenme rotasını onayla.")
        stages = row["path"]["stages"]
        if not 0 <= index < len(stages):
            raise HTTPException(404, "Rota aşaması bulunamadı.")
        stage = PathStage.model_validate(stages[index])
        if stage.skip:
            raise HTTPException(409, "Atlanan aşama için kurs açılamaz.")
        links = repo.path_course_states(conn, ctx.learner_id, path_id).get(path_id, {})
        deleted = repo.deleted_path_stages(conn, ctx.learner_id, path_id).get(path_id, frozenset())
        out_of_order = any(
            view["state"] not in {"skipped", "done", "deleted"} for view in stage_views(stages[:index], links, deleted)
        )

    # Aşama hedefi onaylı PathStage'den gelir. Serbest metin HTTP alanının sınırı burada uygulanmaz.
    request = CourseRequest.model_construct(goal=stage.goal, source_slug=stage.source_slug)
    return start_course(request, ctx, path_id=path_id, path_stage=index, recreate=recreate) | {"out_of_order": out_of_order}


@router.post("")
def post_path(request: GoalRequest, ctx: CurrentLearner):
    """Hedeften yeni bir öğrenme rotası görüşmesi başlatır."""
    return start_path(ctx, request.goal)


@router.get("")
def paths(ctx: CurrentLearner):
    """Kimliği doğrulanmış öğrencinin rota özetlerini döndürür."""
    return list_paths(ctx)


@router.get("/{path_id}")
def path_detail(path_id: PathId, ctx: CurrentLearner):
    """Rota ekranına bekleyen adımı ve varsa onaylı aşamaları verir."""
    return get_path(ctx, path_id)


@router.delete("/{path_id}", status_code=204, response_class=Response)
def delete_path_route(path_id: PathId, ctx: CurrentLearner) -> None:
    """Kimliği doğrulanan sahibin rotasını siler."""
    delete_path(path_id, ctx=ctx)


@router.post("/{path_id}/answer")
def post_path_answer(path_id: PathId, request: AnswerRequest, ctx: CurrentLearner):
    """Rota görüşmesindeki güncel soruya cevap verir."""
    return answer_path(ctx, path_id, request.answer, request.number)


@router.post("/{path_id}/decision")
def post_path_decision(path_id: PathId, request: DecisionRequest, ctx: CurrentLearner):
    """Numaralı öneriye onay veya gerekçeli ret gönderir."""
    return decide_path(ctx, path_id, request.decision, request.message, request.proposal_number)


@router.post("/{path_id}/stages/{index}/start")
def post_stage_start(path_id: PathId, index: StageIndex, ctx: CurrentLearner, recreate: bool = False):
    """Aşamanın kursuna geçer veya açık onayla silinen kursu yeniden oluşturur."""
    return start_stage(ctx, path_id, index, recreate=recreate)
