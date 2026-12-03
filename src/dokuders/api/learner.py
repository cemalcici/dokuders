"""API isteklerini öğrenci kimliğine ve istek başına LLM ayarlarına bağlar."""

import hmac
import os
from asyncio import sleep
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

import psycopg
from fastapi import Depends, HTTPException, Request
from langchain.chat_models import init_chat_model
from openrouter import OpenRouter
from openrouter.utils.logger import NoOpLogger
from starlette.concurrency import run_in_threadpool

from dokuders import config
from dokuders.db import repo

# shortcut: Sayaçlar tek süreçte ortaktır, birden çok worker açılırsa ortak depoya taşı.
_limits: dict[str, int] = {}
_limit_minute = -1
_limit_lock = Lock()


@dataclass
class LearnerContext:
    """Öğrencinin kimliğini ve bu isteğe özel LLM ayarlarını taşır."""

    learner_id: int
    kind: Literal["owner"]
    llm_model: str
    api_key: str = field(repr=False)


def _take_budget(operation: str, global_limit: int) -> None:
    """Dakikalık süreç bütçesinden işlem hakkı ayırır, IP veya anahtar tutmaz.

    Dakika değiştiğinde sayaçlar sıfırlanır. Kilit, eşzamanlı isteklerin
    aynı işlem hakkını birden çok kez kullanmasını engeller.
    """
    global _limit_minute
    with _limit_lock:
        minute = int(monotonic() // 60)
        if minute != _limit_minute:
            _limit_minute = minute
            _limits.clear()
        count = _limits.get(operation, 0)
        if count >= global_limit:
            raise HTTPException(429, "Çok fazla istek. Biraz sonra tekrar dene.")
        _limits[operation] = count + 1


def limit_model_operation(ctx: LearnerContext) -> None:
    """Sahibin bir model işlemi için bütçe ayırır, alt çağrıları aynı işe sayar."""
    _take_budget("owner_model", 120)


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


async def get_learner_context(request: Request) -> LearnerContext:
    """HTTP isteğindeki tek kimlik başlığını ortak sahip doğrulamasına iletir.

    ASGI başlık baytlarını Latin-1 olarak sunar. UTF-8 anahtarı geri açarız.
    Bozuk bayt dizisi başarısız deneme sayılır. Yanlış anahtarın yanıtı event
    loop'ta gecikir, iş parçacığı tutmaz. Deneme bütçesi dolunca 429 beklemeden döner.
    """
    key = request.headers.get("X-Owner-Key")
    if key is not None:
        try:
            key = key.encode("latin-1").decode("utf-8")
        except UnicodeError:
            key = ""
    try:
        return await run_in_threadpool(resolve_learner, supplied_owner_key=key)
    except HTTPException as error:
        if key is not None and error.status_code == 401:
            await sleep(0.5)
        raise


def resolve_learner(*, supplied_owner_key: str | None, model: str | None = None) -> LearnerContext:
    """HTTP ve arayüz için yalnız doğrulanmış sahibin bağlamını oluşturur.

    Anahtarı ve arayüzden gelebilen model seçimini DB bağlantısı açmadan
    denetler. Geçerli anahtar, başarısız deneme bütçesi dolsa da çalışır.
    Async çağıranlar bu senkron işlevi iş parçacığına taşımalıdır.
    """
    if supplied_owner_key is None or not verify_owner_key(supplied_owner_key):
        raise HTTPException(401, "Kurulum şifresi gerekli veya geçersiz.")
    if model is not None and model not in config.ALLOWED_LLMS:
        raise HTTPException(400, "Bu LLM modeli seçilemez.")
    with psycopg.connect(config.get_pg_dsn()) as conn:
        return LearnerContext(
            repo.get_owner_id(conn), "owner", model or config.COURSE_LLM_MODEL, config.OPENROUTER_API_KEY or "",
        )


CurrentLearner = Annotated[LearnerContext, Depends(get_learner_context)]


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
