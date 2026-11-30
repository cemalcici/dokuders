import os

import psycopg
from fastapi import FastAPI
from fastapi.responses import JSONResponse

app = FastAPI()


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
