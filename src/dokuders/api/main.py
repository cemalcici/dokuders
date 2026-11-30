"""FastAPI üzerinden doküman yükleme, soru yanıtlama ve healthcheck sunar.

Sayfayı MCP üzerinden çeker ve yükleme ile yanıtlama işini RAG katmanına bırakır.
"""

import logging
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from dokuders.config import EMBEDDING_MODEL, get_pg_dsn
from dokuders.db import apply_schema
from dokuders.rag.answer import answer
from dokuders.rag.ingest import fetch_page_via_mcp, ingest_markdown

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Başlangıçta event loop'u bekletmeden veritabanı şemasını uygular.

    Bağlantı veya yapılandırma hatasında uyarı kaydedip API'yi başlatır. Böylece
    healthcheck veritabanının durumunu bildirebilir.
    """
    try:
        await run_in_threadpool(apply_schema, get_pg_dsn())
    except (KeyError, psycopg.Error) as error:
        logger.warning("Could not apply database schema (%s)", type(error).__name__)
    yield


app = FastAPI(lifespan=lifespan)


class IngestRequest(BaseModel):
    """Yüklenecek sayfanın URL'sini ve metadata'ya yazılacak kaynak adını taşır."""

    url: str
    source: str


class AskRequest(BaseModel):
    """Soruyu taşır ve aramada istenecek chunk sayısını 1 ile 20 arasında sınırlar."""

    question: str
    k: int = Field(default=5, ge=1, le=20)


@app.post("/ingest")
async def ingest_page(request: IngestRequest):
    """Sayfayı MCP üzerinden çekip aramada kullanılmak üzere RAG dizinine ekler.

    MCP çağrısı başarısız olursa hatanın ayrıntısını HTTP 502 ile döndürür.
    """
    try:
        text = await fetch_page_via_mcp(request.url)
    except Exception as error:
        cause = error
        while isinstance(cause, ExceptionGroup) and len(cause.exceptions) == 1:
            cause = cause.exceptions[0]
        raise HTTPException(status_code=502, detail=str(cause) or type(cause).__name__) from error

    chunks = await run_in_threadpool(ingest_markdown, text, request.url, request.source)
    return {"url": request.url, "chunks": chunks, "embedding_model": EMBEDDING_MODEL}


@app.post("/ask")
def ask(request: AskRequest):
    """Yüklenen dokümanlara dayanan yanıtı kaynaklarıyla birlikte döndürür."""
    return answer(request.question, request.k)


@app.get("/health")
def health():
    """Veritabanına sorgu göndererek API'nin hazır olup olmadığını denetler."""
    try:
        with psycopg.connect(get_pg_dsn(), connect_timeout=2) as connection:
            connection.execute("SELECT 1")
    except (KeyError, psycopg.Error) as error:
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "db": type(error).__name__},
        )

    return {"status": "ok", "db": "ok"}
