"""Öğrencinin kendi profilini kanıtlarıyla görmesini ve düzeltmesini sağlar."""

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from dokuders import memory
from dokuders.api.courses import learner_connection
from dokuders.api.learner import CurrentLearner, LearnerContext
from dokuders.db import repo
from dokuders.lessons.schemas import VERDICT_LABELS
from dokuders.teaching_notes import TeachingNotesBackend

router = APIRouter(prefix="/learner")
_TEXT_LIMIT = 500


class CorrectionRequest(BaseModel):
    """Panelin hedef gözlemini ve sınırlı metnini taşır."""

    observation_id: str = Field(min_length=1, max_length=100)
    action: Literal["edit", "retire"]
    text: str | None = Field(default=None, max_length=_TEXT_LIMIT)


def _short(value: object) -> str:
    """Olay metnini panelde okunacak kısa tek satıra indirir."""
    return " ".join(value.split())[:180] if isinstance(value, str) else ""


def _event_summary(event: dict) -> str:
    """Yalnız olay türü için izin verilen alanlardan kısa Türkçe kanıt özeti kurar.

    Args:
        event: Öğrencinin günlüğünden açılan tek kanıt olayı.

    Returns:
        Rubrik, cevap anahtarı ve kod açıklaması içermeyen özet.
    """
    # Serbest JSON yükünü panel yanıtına kopyalamak yerine türün izinli alanlarını seç.
    kind, payload = event["kind"], event["payload"]
    data = payload if isinstance(payload, dict) else {}
    if kind == "quiz_attempt":
        question = _short(data.get("question"))
        attempt = data.get("attempt_no")
        result = "doğru" if data.get("is_correct") is True else "yanlış"
        return f"Quiz: ‘{question}’ sorusunda {attempt}. denemede {result}" if type(attempt) is int else "Quiz denemesi"
    if kind == "exercise_feedback":
        verdict = VERDICT_LABELS.get(_short(data.get("verdict")), "Değerlendirildi")
        # Değerlendiricinin serbest metni eski olaylarda da rubriği alıntılayabilir.
        return f"{'Kod tahmini' if data.get('block_type') == 'code' else 'Alıştırma'}: {verdict}"
    if kind == "grilling_answer":
        return f"Grilling cevabı: {_short(data.get('answer'))}"
    if kind == "chat_question":
        return f"Sohbet sorusu: {_short(data.get('question'))}"
    return {
        "course_requested": "Kurs isteği kaydedildi.",
        "lesson_completed": "Ders tamamlandı.",
        "learner_correction": "Öğrenci gözlemi düzeltti.",
        "background_imported": "Öğrencinin özgeçmiş beyanı kaydedildi.",
        "curriculum_decision": "Müfredat için karar verildi.",
        "code_prediction": "Kod örneği için tahmin yapıldı.",
    }.get(kind, "Öğrenme olayı")


@router.get("/profile")
def get_profile(ctx: CurrentLearner) -> dict:
    """Hakimiyeti LLM çağırmadan tazeler; öğrencinin modelini, kanıt özetlerini ve öğretme notunu okur.

    Args:
        ctx: Kimliği doğrulanmış sahibin bağlamı.

    Returns:
        Hakimiyet, kanıtlı gözlemler ve öğretme notu.

    Raises:
        HTTPException: Öğrenci silinmişse.
    """
    with learner_connection(ctx) as conn:
        # Yalnız bu modelin atıf yaptığı ve aynı öğrenciye ait günlük satırlarını aç.
        store = memory.get_store()
        # Hakimiyet ders bitişini beklemeden son quiz denemelerini içersin; `reflect` verilmediği için LLM çağrılmaz.
        model = memory.refresh_learner_model(conn, store, ctx.learner_id)
        ids = sorted({event_id for item in model.observations for event_id in item.evidence})
        events = repo.selected_learning_events(conn, ctx.learner_id, event_ids=ids) if ids else []
        notes = TeachingNotesBackend(store, ctx).read_note()
        names = repo.source_names(conn) if model.concepts else {}
    evidence = {
        event["id"]: {
            "id": event["id"], "kind": event["kind"], "created_at": event["created_at"].isoformat(),
            "summary": _event_summary(event),
        }
        for event in events
    }
    return {
        "concepts": [
            item.model_dump(include={"term", "source", "score", "attempts"}) | {"source_name": names.get(item.source)}
            for item in model.concepts.values()
        ],
        "observations": [
            item.model_dump(include={"id", "kind", "text", "confidence", "status"})
            | {"locked": item.locked_by_learner, "evidence": [evidence[key] for key in item.evidence if key in evidence]}
            for item in model.observations
        ],
        "teaching_notes": notes,
    }


def correct_observation(ctx: LearnerContext, observation_id: str, action: Literal["edit", "retire"], text: str | None = None) -> dict:
    """Öğrencinin düzeltmesini günlüğe yazar ve LLM çağırmadan uygular.

    Args:
        ctx: Gözlemin sahibi olması gereken öğrenci.
        observation_id: Düzenlenecek veya emekliye ayrılacak gözlem.
        action: Düzenleme ya da emekliye ayırma işlemi.
        text: Düzenleme için en çok 500 karakterlik yeni metin.

    Returns:
        Düzeltme ve kilidi içeren güncel öğrenci profili.

    Raises:
        HTTPException: Gözlem bu öğrenciye ait değilse veya düzenleme metni geçersizse.
    """
    if action not in ("edit", "retire") or (text is not None and (not isinstance(text, str) or len(text) > _TEXT_LIMIT)):
        raise HTTPException(422, "Geçerli bir düzeltme işlemi ve en çok 500 karakter kullan.")
    payload = {"observation_id": observation_id, "action": action}
    if action == "edit":
        if not (text or "").strip():
            raise HTTPException(422, "Düzeltme metni gerekli.")
        payload["text"] = text.strip()
    with learner_connection(ctx) as conn:
        # Yalnız kendi Store modelindeki gözlemler için olay yazmaya izin ver.
        store = memory.get_store()
        model = memory.get_learner_model(conn, store, ctx.learner_id)
        if not any(item.id == observation_id for item in model.observations):
            raise HTTPException(404, "Gözlem bulunamadı.")
        repo.log_event(conn, ctx.learner_id, "learner_correction", payload)
        memory.refresh_learner_model(conn, store, ctx.learner_id)
    return get_profile(ctx)


@router.post("/corrections")
def post_correction(request: CorrectionRequest, ctx: CurrentLearner) -> dict:
    """HTTP düzeltmesini panelle aynı öğrenci profili servisine iletir."""
    return correct_observation(ctx, request.observation_id, request.action, request.text)


def clear_teaching_notes(ctx: LearnerContext) -> None:
    """Oturumdaki öğrencinin öğretme notunu, dosya yoksa da başarılı olacak şekilde siler.

    Args:
        ctx: Öğrencinin kimliği.

    Raises:
        HTTPException: Öğrenci işlemden önce silindiyse.
    """
    try:
        TeachingNotesBackend(memory.get_store(), ctx).clear_note()
    except LookupError:
        raise HTTPException(404, "Öğrenci bulunamadı.") from None


@router.post("/notes/clear", status_code=204)
def post_clear_teaching_notes(ctx: CurrentLearner) -> None:
    """Kimliği doğrulanmış öğrencinin notunu kendi oturumu kapsamında temizler."""
    clear_teaching_notes(ctx)
