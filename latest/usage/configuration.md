# Configuration

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/usage/configuration/)

dokuders is configured with environment variables. With Docker Compose, put them in `.env` in the project root; `.env.example` lists the common ones.

`docker-compose.prod.yml` passes only `POSTGRES_PASSWORD`, `OWNER_KEY`, `OPENROUTER_API_KEY` and `DOKUDERS_PUBLIC_URL` to the app. To change any other setting there, such as a model, add it to the `environment` of the `web` service.

## Environment variables

### Required

| Variable | Description |
| --- | --- |
| `OWNER_KEY` | Owner password. At least 32 characters with at least 12 distinct characters; the app does not start otherwise. Generate with `openssl rand -hex 32`. |
| `OPENROUTER_API_KEY` | Your OpenRouter key, used for all chat and embedding calls. Without it the app starts and the showcase works, but model operations fail. |

### Database and services

| Variable | Default | Description |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | `postgres` (local compose) | Password set when the PostgreSQL volume is first created. Required in `docker-compose.prod.yml`. Use URL-safe characters (hex). |
| `PG_DSN` | built from `POSTGRES_PASSWORD` | PostgreSQL connection URL. Leave empty with Compose. |
| `MCP_URL` | `http://mcp:8001/mcp` | MCP server address. |
| `PHOENIX_URL` | `http://phoenix:6006` (local compose) | Phoenix address. Set it to empty to turn tracing off. |

### Web and deployment

| Variable | Default | Description |
| --- | --- | --- |
| `DOKUDERS_PUBLIC_URL` | — (required in `docker-compose.prod.yml`) | Public origin of a server installation; production compose uses it for both values below. |
| `DOKUDERS_API_URL` | `http://localhost:3000` | Public origin the browser uses for the WebSocket and uploads (Reflex `api_url`). Use your HTTPS origin on a server. |
| `DOKUDERS_DEPLOY_URL` | empty | Public origin of the UI (Reflex `deploy_url`). |
| `DOKUDERS_FRONTEND_PATH` | empty | Sub-path for the UI, for example `/dokuders`. |
| `DOKUDERS_BACKEND_PATH` | empty | Sub-path for the API, for example `/dokuders/_api`. |
| `DOKUDERS_SECURE_COOKIE` | `0` | `1` on public servers: turns off `/docs`, `/redoc` and `/openapi.json`. |
| `DOKUDERS_PROXY_PORT` | `8088` | Host port of the optional local nginx proxy (`--profile proxy`). |

The `DOKUDERS_*` values are written into the frontend when the image is built. After changing them, rebuild: `docker compose up -d --build`.

### Models and retrieval

| Variable | Default | Description |
| --- | --- | --- |
| `COURSE_LLM_MODEL` | first entry of `ALLOWED_LLMS` | Model used when a request does not choose one. |
| `LLM_MODEL` | `anthropic/claude-haiku-5.5` | Model of the `/ask` endpoint; default for the reflector. |
| `REFLECTOR_LLM_MODEL` | value of `LLM_MODEL` | Model of the reflector that writes learner observations. |
| `EMBEDDING_MODEL` | `qwen/qwen3-embedding-8b` | Embedding model. Collections are per model; changing it means pages are embedded again. |
| `DISTANCE_THRESHOLD` | `0.30` | Vector distance above which a search hit counts as irrelevant. |
| `OPENROUTER_API_BASE` | OpenRouter default | Custom base URL for the OpenRouter chat client. |

The defaults come from measurements; see [Evals](../development/evals.md) before changing them.

## Owner password

`OWNER_KEY` is the only door into your installation. Without it, visitors reach only the home, sign-in, status and showcase pages and the read-only endpoints `/health`, `/sources`, `/llms` and `/showcase`.

- Use `openssl rand -hex 32` (64 hex characters). Do not reuse a password from somewhere else.
- The comparison is constant-time. Each failed attempt is delayed by 0.5 seconds; after 20 failures in a minute the endpoint returns `429`, but the correct key still works.
- After sign-in the key lives only in server-side UI state and is dropped after 30 minutes of inactivity.
- HTTP clients send it in the `X-Owner-Key` header.
- To change it, edit `.env` and restart: `docker compose up -d`.

## Choosing a model

When you create a course you pick its model from a list; the lesson writer, evaluator and lesson chat of that course use the same model. The list is `ALLOWED_LLMS` in `src/dokuders/config.py`:

| Model | Note |
| --- | --- |
| `openai/gpt-5.6-luna` | Default: passed all grilling checks at the lowest cost |
| `anthropic/claude-sonnet-5.5` | Faster, roughly 8–10× more expensive |
| `deepseek/deepseek-v4.1-flash` | Passed all grilling checks |

The list contains only models that passed every check of the grilling eval. To offer another OpenRouter model, add it to `ALLOWED_LLMS` (and its prices to `LLM_PRICES` for the cost label), ideally run the [grilling eval](../development/evals.md) for it, and rebuild the image.
