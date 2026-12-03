"""API isteklerini öğrenci kimliğine ve istek başına LLM ayarlarına bağlar."""

import hmac
import os
import re
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

import psycopg
from fastapi import Depends, HTTPException, Request
from langchain.chat_models import init_chat_model
from openrouter import OpenRouter
from openrouter.utils.logger import NoOpLogger

from dokuders import config
from dokuders.crypto import LearnerCipher, derive_keys, new_session_token
from dokuders.db import repo

# shortcut: Sayaçlar tek süreçte ortaktır, birden çok worker açılırsa ortak depoya taşı.
_limits: dict[tuple[str, int | None], int] = {}
_limit_minute = -1
_limit_lock = Lock()


@dataclass
class LearnerContext:
    """Öğrencinin kimliğini ve bu isteğe özel LLM ayarlarını taşır."""

    learner_id: int
    kind: Literal["owner", "visitor"]
    cipher: LearnerCipher | None
    llm_model: str
    api_key: str = field(repr=False)


def _take_budget(operation: str, global_limit: int, learner_id: int | None = None, learner_limit: int = 0) -> None:
    """Bir dakikalık pencereye işlem hakkı ayırır, IP veya anahtar tutmaz.

    Global sınır, yeni oturum açarak kişisel sınırın aşılmasını da sınırlar.
    Pencere değişince sayaçlar bırakılır, kilit eşzamanlı ayırmaları sıralar.
    """
    global _limit_minute
    total = (operation, None)
    personal = (operation, learner_id)
    with _limit_lock:
        minute = int(monotonic() // 60)
        if minute != _limit_minute:
            _limit_minute = minute
            _limits.clear()
        if _limits.get(total, 0) >= global_limit or (
            learner_id is not None and _limits.get(personal, 0) >= learner_limit
        ):
            raise HTTPException(429, "Çok fazla istek. Biraz sonra tekrar dene.")
        _limits[total] = _limits.get(total, 0) + 1
        if learner_id is not None:
            _limits[personal] = _limits.get(personal, 0) + 1


def limit_model_operation(ctx: LearnerContext) -> None:
    """Model kullanan bir servis işlemini sınırlar, alt çağrıları aynı işe sayar.

    Aynı ziyaretçi kimliği aynı oturumdan gelir. Sahip bütçesi bağımsızdır,
    böylece ziyaretçi trafiği sahibin model işlemlerini durduramaz.
    """
    if ctx.kind == "visitor":
        _take_budget("visitor_model", 120, ctx.learner_id, 20)
    else:
        _take_budget("owner_model", 120)


def start_visitor_session() -> str:
    """Tarayıcı çerezine verilecek 256 bit rastgele oturum anahtarını üretir.

    Kalıcı ziyaretçi kaydı, geçerli BYOK bilgisiyle kimlik çözülünce açılır.
    """
    return new_session_token()


def verify_owner_key(key: str) -> bool:
    """Sahip anahtarını sabit zamanlı karşılaştırır ve başarısız denemeleri sınırlar.

    Yanlış denemeler dakikadaki bütçeyi doldurursa 429 verir. Doğru anahtar
    bu bütçeden bağımsız doğrulanır, böylece sahibi dışarıda bırakmaz.
    """
    expected = os.getenv("OWNER_KEY")
    if expected and hmac.compare_digest(expected.encode("utf-8"), key.encode("utf-8", errors="surrogatepass")):
        return True
    _take_budget("owner_login_failure", 20)
    return False


def get_learner_context(request: Request) -> LearnerContext:
    """Başlıklardan öğrenciyi doğrular ve kullanılacak modeli seçer.

    Kimlik ve model seçimini bağlantı açmadan doğrulamak, reddedilecek
    isteklerin ziyaretçi oluşturmasını ve sahip anahtarını kullanmasını önler.

    Args:
        request: Kimlik ve model seçimi başlıklarını taşıyan istek.

    Returns:
        İstek boyunca kullanılacak öğrenci bağlamı.

    Raises:
        HTTPException: Kimlik, sağlayıcı anahtarı veya model seçimi geçersizse.
    """
    keys = request.headers
    supplied_owner_key = keys.get("X-Owner-Key")
    # ASGI başlıkları Latin-1 ile sunar; istemcinin UTF-8 baytlarını geri aç.
    try:
        supplied_owner_key = supplied_owner_key.encode("latin-1").decode("utf-8") if supplied_owner_key is not None else None
    except UnicodeError:
        supplied_owner_key = ""
    return resolve_learner(
        session=keys.get("X-Dokuders-Session"), visitor_key=keys.get("X-OpenRouter-Key"),
        model=keys.get("X-LLM-Model"), supplied_owner_key=supplied_owner_key,
    )


def resolve_learner(
    *, session: str | None = None, visitor_key: str | None = None,
    model: str | None = None, supplied_owner_key: str | None = None,
) -> LearnerContext:
    """HTTP ve arayüz kimlik bilgilerini aynı öğrenci bağlamına çözer."""
    owner = supplied_owner_key is not None and verify_owner_key(supplied_owner_key)
    owner = owner or (supplied_owner_key is None and session is None and os.getenv("DOKUDERS_LOCAL_OWNER") == "1")
    if owner:
        kind = "owner"
        api_key = config.OPENROUTER_API_KEY
        default_model = config.COURSE_LLM_MODEL
    elif session is not None:
        kind = "visitor"
        api_key = visitor_key
        default_model = config.ALLOWED_LLMS[0]
        if not api_key:
            raise HTTPException(401, "Ziyaretçiler bir OpenRouter anahtarı göndermeli.")
        if not re.fullmatch(r"sk-or-v1-[A-Za-z0-9_-]+", api_key):
            raise HTTPException(401, "OpenRouter anahtarının biçimi geçersiz.")
        try:
            _, enc_key = derive_keys(session)
        except ValueError:
            raise HTTPException(401, "Oturum anahtarı geçersiz.") from None
    else:
        raise HTTPException(401, "Sahip anahtarı veya ziyaretçi oturumu gerekli.")

    # Açık model seçimini yalnız izinli adaylarla sınırla.
    if model is not None and model not in config.ALLOWED_LLMS:
        raise HTTPException(400, "Bu LLM modeli seçilemez.")

    model = default_model if model is None else model

    # Kalıcı kimliği al ve ziyaretçinin şifreleyicisini yalnız bellekte kur.
    with psycopg.connect(config.get_pg_dsn()) as conn:
        if kind == "owner":
            return LearnerContext(repo.get_owner_id(conn), kind, None, model, api_key or "")
        learner_id = repo.get_or_create_visitor(conn, session, before_create=lambda: _take_budget("visitor_create", 30))
        return LearnerContext(learner_id, kind, LearnerCipher(enc_key, learner_id), model, api_key)


CurrentLearner = Annotated[LearnerContext, Depends(get_learner_context)]


def owner_only(ctx: CurrentLearner) -> LearnerContext:
    """Sahip anahtarı kullanan işlemleri ziyaretçilere kapatır."""
    if ctx.kind != "owner":
        raise HTTPException(403, "Bu işlem yalnızca sahibe açık.")
    return ctx


def make_llm(ctx: LearnerContext, temperature: float = 0):
    """Öğrencinin anahtarıyla paylaşılmayan bir OpenRouter LLM örneği kurar.

    SDK debug modu HTTP gövdesini loglayabildiği için istek başına
    sessiz istemci kullanılır. İzlemeyi OpenInference ayrı yönetir.

    Args:
        ctx: Model adı ve istek anahtarını taşıyan bağlam.
        temperature: Model örnekleme sıcaklığı.

    Returns:
        İstek boyunca kullanılacak LangChain sohbet modeli.

    Raises:
        HTTPException: Sahibin sağlayıcı anahtarı tanımlanmamışsa.
    """
    if not ctx.api_key:
        raise HTTPException(503, "Sunucunun OpenRouter anahtarı yapılandırılmamış.")
    # SDK'da debug açık olsa bile anahtar ve istek gövdesi loga düşmesin.
    client = OpenRouter(
        api_key=ctx.api_key, server_url=os.getenv("OPENROUTER_API_BASE"), debug_logger=NoOpLogger(),
    )
    return init_chat_model(
        f"openrouter:{ctx.llm_model}", api_key=ctx.api_key, temperature=temperature, client=client,
    )
