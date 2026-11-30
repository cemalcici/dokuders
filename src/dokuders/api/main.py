import logging
import os
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from dokuders.db import apply_schema

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        await run_in_threadpool(apply_schema, os.environ["PG_DSN"])
    except (KeyError, psycopg.Error) as error:
        logger.warning("Could not apply database schema (%s)", type(error).__name__)
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/health")
def health():
    try:
        with psycopg.connect(os.environ["PG_DSN"], connect_timeout=2) as connection:
            connection.execute("SELECT 1")
    except (KeyError, psycopg.Error) as error:
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "db": type(error).__name__},
        )

    return {"status": "ok", "db": "ok"}
