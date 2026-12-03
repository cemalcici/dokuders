"""FastAPI üzerinden doküman yükleme, soru yanıtlama ve healthcheck sunar.

Sayfayı MCP üzerinden çeker ve yükleme ile yanıtlama işini RAG katmanına bırakır.
"""

import logging
import os
from contextlib import asynccontextmanager

import psycopg
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from dokuders.api.courses import model_errors, router
from dokuders.api.headers import SecurityHeaders
from dokuders.api.learner import CurrentLearner, limit_model_operation
from dokuders.api.lessons import router as lessons_router
from dokuders.api.paths import router as paths_router
from dokuders.api.profile import router as profile_router
from dokuders.api.showcase import router as showcase_router
from dokuders.api.uploads import PublicRequests
from dokuders.config import EMBEDDING_MODEL, get_pg_dsn
from dokuders.db import apply_schema
from dokuders.memory import setup_store
from dokuders.observability import setup_private_runtime_logs, setup_tracing, traced_for
from dokuders.rag.answer import answer
from dokuders.rag.ingest import fetch_page_via_mcp, ingest_markdown
from dokuders.rag.search import ensure_fts

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Başlangıçta event loop'u bekletmeden veritabanı şemasını uygular.

    Sahip anahtarının uzunluğunu ve karakter çeşitliliğini yan etkilerden
    önce denetler. Ardından veritabanı şemasını ve profil Store'unu hazırlar.
    Hazırlık hatasında uyarı kaydeder ve API'yi başlatır. Böylece healthcheck
    veritabanının durumunu bildirebilir.

    Args:
        app: FastAPI'nin başlangıç bağlamına ilettiği uygulama.

    Yields:
        Şema denemesi tamamlandığında uygulamanın çalışacağı bağlam.

    Raises:
        RuntimeError: Sahip anahtarı eksikse veya asgari koşulları karşılamıyorsa.
    """
    owner_key = os.getenv("OWNER_KEY", "")
    if len(owner_key) < 32 or len(set(owner_key)) < 12:
        raise RuntimeError("OWNER_KEY en az 32 karakter ve 12 farklı karakter içermeli. `openssl rand -hex 32` ile üret.")
    if not os.getenv("OPENROUTER_API_KEY"):
        logger.warning("OPENROUTER_API_KEY tanımlı değil. Model işlemleri kullanılamaz.")
    setup_private_runtime_logs()
    await run_in_threadpool(setup_tracing)
    # Senkron PostgreSQL işlemi event loop'u bekletmesin.
    try:
        await run_in_threadpool(apply_schema, get_pg_dsn())
    except (KeyError, psycopg.Error) as error:
        # Hazırlık hatasında API'nin /health üzerinden durum bildirmesine izin ver.
        logger.warning("Could not apply database schema (%s)", type(error).__name__)
    else:
        # Profil tabloları kurulamazsa diğer API işlemleri çalışmaya devam eder.
        try:
            await run_in_threadpool(setup_store)
        except Exception as error:
            logger.warning("Could not prepare learner profile store (%s)", type(error).__name__)

        # F05 index'i kurulamazsa vektör araması ve API çalışmaya devam eder.
        try:
            await run_in_threadpool(ensure_fts)
        except Exception as error:
            logger.warning("Could not prepare full-text search (%s)", type(error).__name__)
    yield


routes = APIRouter()


class IngestRequest(BaseModel):
    """Yüklenecek sayfanın URL'sini ve metadata'ya yazılacak kaynak adını taşır."""

    url: str
    source: str


class AskRequest(BaseModel):
    """Soruyu taşır ve aramada istenecek chunk sayısını 1 ile 20 arasında sınırlar."""

    question: str
    k: int = Field(default=5, ge=1, le=20)


@routes.post("/ingest")
async def ingest_page(request: IngestRequest, ctx: CurrentLearner):
    """Sayfayı MCP üzerinden çekip aramada kullanılmak üzere RAG dizinine ekler.

    F03, sayfa erişimini MCP'ye bırakır ve senkron embedding ile veritabanı
    işlerini thread pool'da yürütür. Böylece diğer API istekleri beklemez.

    Args:
        request: Sayfa URL'si ve kaynak adını içeren yükleme isteği.
        ctx: Sahip istek bağlamı.

    Returns:
        Sayfa URL'si, kaydedilen chunk sayısı ve embedding modeli.

    Raises:
        HTTPException: MCP çağrısı başarısız olduğunda HTTP 502 verir.
    """
    limit_model_operation(ctx)
    # İndirme hatasını RAG dizinleme hatasından ayrı bir upstream hatası olarak bildir.
    try:
        text = await fetch_page_via_mcp(request.url)
    except Exception as error:
        # Tek hatalı ExceptionGroup katmanlarını açarak MCP'nin asıl mesajını göster.
        cause = error
        while isinstance(cause, ExceptionGroup) and len(cause.exceptions) == 1:
            cause = cause.exceptions[0]
        raise HTTPException(status_code=502, detail=str(cause) or type(cause).__name__) from error

    # Embedding ve PostgreSQL işlemleri tamamlanınca yüklenen chunk sayısını bildir.
    with traced_for(ctx), model_errors():
        chunks = await run_in_threadpool(ingest_markdown, text, request.url, request.source)
    return {"url": request.url, "chunks": chunks, "embedding_model": EMBEDDING_MODEL}


@routes.post("/ask")
def ask(request: AskRequest, ctx: CurrentLearner):
    """Yüklenen dokümanlara dayanan yanıtı kaynaklarıyla birlikte döndürür."""
    limit_model_operation(ctx)
    with traced_for(ctx), model_errors():
        return answer(request.question, request.k)


@routes.get("/health")
def health():
    """Veritabanına sorgu göndererek API'nin hazır olup olmadığını denetler.

    F01'de Compose ve arayüz API'yi kullanmadan önce readiness durumuna
    bakar. Python sürecinin ayakta olması PostgreSQL'e erişimi garanti etmez.

    Returns:
        Erişim başarılıysa durum sözlüğü, başarısızsa HTTP 503 JSON yanıtı.
    """
    result = database_health()
    if result["status"] != "ok":
        return JSONResponse(status_code=503, content=result)
    return result


def database_health() -> dict[str, str]:
    """Veritabanına kısa bir sorgu gönderir ve bağlantı durumunu bildirir."""
    try:
        with psycopg.connect(get_pg_dsn(), connect_timeout=2) as connection:
            connection.execute("SELECT 1")
    except (KeyError, psycopg.Error) as error:
        return {"status": "degraded", "db": type(error).__name__}
    return {"status": "ok", "db": "ok"}


def create_api(prefix: str = "") -> FastAPI:
    """HTTP rotalarını verilen önek altında kurar.

    Güvenli çerez etkinse OpenAPI şeması kapatılır. FastAPI şema kapalıyken
    Swagger UI, OAuth dönüş yolu ve ReDoc rotalarını da kaydetmez.
    """
    api = FastAPI(
        lifespan=lifespan, docs_url=f"{prefix}/docs", redoc_url=f"{prefix}/redoc",
        openapi_url=None if os.getenv("DOKUDERS_SECURE_COOKIE") == "1" else f"{prefix}/openapi.json",
        swagger_ui_oauth2_redirect_url=f"{prefix}/docs/oauth2-redirect",
    )
    api.include_router(router, prefix=prefix)
    api.include_router(routes, prefix=prefix)
    api.include_router(lessons_router, prefix=prefix)
    api.include_router(paths_router, prefix=prefix)
    api.include_router(profile_router, prefix=prefix)
    api.include_router(showcase_router, prefix=prefix)
    api.add_middleware(PublicRequests, path=f"{prefix}/_upload")
    api.add_middleware(
        SecurityHeaders, docs_paths=frozenset({api.docs_url, api.redoc_url} if api.openapi_url else ()),
    )
    return api


app = create_api()
