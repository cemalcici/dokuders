# Local development

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/development/local-dev/)

## Setup

Requirements: Python 3.12 or newer, [uv](https://docs.astral.sh/uv/), Docker with Compose v2.24 or newer.

```sh
git clone https://github.com/cemalcici/dokuders.git
cd dokuders
uv sync
cp .env.example .env
```

Set `OWNER_KEY` (`openssl rand -hex 32`) and `OPENROUTER_API_KEY` in `.env`. `.env` is git-ignored and never copied into images (`.dockerignore` is an allow list).

## Option 1: everything in Docker

```sh
docker compose up -d --build
```

Use this to check the production-like build. After code changes, rebuild with the same command. The UI and API share port 3000.

## Option 2: Reflex from your checkout

Run the supporting services in Docker and the app with hot reload:

```sh
docker compose up -d postgres mcp phoenix
PG_DSN=postgresql://postgres:postgres@localhost:5432/dokuders MCP_URL=http://localhost:8001/mcp \
  PHOENIX_URL=http://localhost:6006 uv run --env-file .env reflex run
```

In development mode the UI runs on port 3000 and the API on port 8000. The same command with `--env prod --backend-host 0.0.0.0` serves both on one port and rebuilds the frontend.

If a `web` container is already running on port 3000, stop it first: `docker compose stop web`.

## Rehearse a sub-path deployment

Production can serve the app under a path such as `/dokuders`. The bundled nginx proxy (`--profile proxy`) reproduces this locally. Reflex writes the paths into the frontend at build time, so use the same variables when building and running:

```sh
export DOKUDERS_FRONTEND_PATH=/dokuders
export DOKUDERS_BACKEND_PATH=/dokuders/_api
export DOKUDERS_API_URL=http://127.0.0.1:8088
docker compose --profile proxy up -d --build
```

Open <http://127.0.0.1:8088/dokuders/yeni-kurs> for the UI and <http://127.0.0.1:8088/dokuders/_api/health> for the API. Change the host port with `DOKUDERS_PROXY_PORT`.

## Useful endpoints

| Path | Purpose |
| --- | --- |
| `/health` | Readiness: `{"status":"ok","db":"ok"}` or `503` |
| `/docs` | OpenAPI UI (off when `DOKUDERS_SECURE_COOKIE=1`) |
| `/durum` | Status page in the UI |
| `http://localhost:8001/mcp` | MCP server; connect any MCP client to try `get_toc` and `fetch_page` |
| `http://localhost:6006` | Phoenix traces |

Owner endpoints need the `X-Owner-Key` header, for example (port 3000 in Docker, 8000 with `reflex run`):

```sh
curl -fsS http://localhost:3000/learner/profile -H "X-Owner-Key: $OWNER_KEY"
```

## Database

```sh
docker compose exec postgres psql -U postgres -d dokuders
```

The schema in `src/dokuders/db/schema.sql` is applied at API startup and is safe to run again. Write schema changes so that they work on existing databases (`IF NOT EXISTS`, guarded `DO` blocks), as the file already does.

## Next

- [Testing and CI](testing-ci.md)
- [Skills](skills.md)
