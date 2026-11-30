# dokuders

Local development stack. Use Docker Compose v2.24 or newer. If `uv.lock` is missing, generate it once with `uv lock` before building.

```sh
cp .env.example .env
docker compose up -d --build
docker compose ps
```

The `.env` copy is optional for F01. Stop the stack with `docker compose down` to keep both data volumes.

| Service | Local port |
| --- | ---: |
| PostgreSQL | 5432 |
| MCP (Streamable HTTP) | 8001 |
| FastAPI | 8000 |
| Streamlit | 8501 |
| Phoenix UI | 6006 |
| Phoenix OTLP gRPC | 4317 |
