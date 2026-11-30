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

## MCP tools

Connect an MCP client to `http://localhost:8001/mcp`.

- `get_toc(url, section=None, query=None, limit=50)` starts with a section overview. For example, call `get_toc("https://docs.getdbt.com")`, then call it again with `section="Set up dbt"` to list matching entries.
- `fetch_page(url)` returns Markdown or plain text and converts HTML main content to Markdown. For example, call `fetch_page("https://docs.getdbt.com/docs/build/unit-tests.md")`.

`get_toc` tries these adapters in order.

1. `llms.txt` for dbt.
2. Sphinx `objects.inv` for PySpark and Apache Airflow.
3. Links on the supplied HTML page for Apache Spark.

## Walking skeleton

Set `OPENROUTER_API_KEY` in `.env` and start the stack. Ingest the dbt unit tests page, then ask a question to get an answer with source links.

```sh
curl -fsS http://localhost:8000/ingest -H 'Content-Type: application/json' \
  -d '{"url":"https://docs.getdbt.com/docs/build/unit-tests.md","source":"dbt"}'

curl -fsS http://localhost:8000/ask -H 'Content-Type: application/json' \
  -d "{\"question\":\"dbt'de unit test ne zaman çalışır?\"}"
```
