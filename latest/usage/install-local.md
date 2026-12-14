# Install locally

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/usage/install-local/)

Run dokuders on your own computer with Docker Compose.

## Requirements

- Docker with Compose v2.24 or newer
- An [OpenRouter](https://openrouter.ai) API key
- `git` and `openssl`

## Steps

1. Clone the repository and create `.env`:

    ```sh
    git clone https://github.com/cemalcici/dokuders.git
    cd dokuders
    cp .env.example .env
    ```

2. Generate an owner password and put it into `.env` as `OWNER_KEY`:

    ```sh
    openssl rand -hex 32
    ```

    The API checks it at startup: at least 32 characters and at least 12 distinct characters. The sign-in form accepts at most 512 characters.

3. Put your OpenRouter key into `.env` as `OPENROUTER_API_KEY`. Without it the app starts and the showcase works, but course creation and every other model call fail.

4. Leave `POSTGRES_PASSWORD` empty if you like; locally PostgreSQL then uses the password `postgres`.

5. Start the stack:

    ```sh
    docker compose up -d --build
    ```

6. Open <http://localhost:3000/giris> and sign in with your `OWNER_KEY`.

## What runs

| Service | Address |
| --- | --- |
| Web UI and API (`web`) | <http://localhost:3000> (health: `/health`, API docs: `/docs`) |
| MCP server (`mcp`) | <http://localhost:8001/mcp> |
| PostgreSQL | `localhost:5432` |
| Phoenix UI | <http://localhost:6006> |
| Phoenix OTLP gRPC | `localhost:4317` |

All ports are bound to `127.0.0.1` only.

> **Phoenix sees your prompts**
>
> Locally, Phoenix tracing is on by default. Model prompts and responses are sent to the local Phoenix container. Set `PHOENIX_URL=` (empty) in `.env` to turn tracing off.

## Everyday commands

```sh
docker compose logs -f web      # follow the app log
docker compose down             # stop; data volumes are kept
docker compose up -d --build    # rebuild after pulling changes
```

If an existing PostgreSQL volume was created with a different password, put that password into `.env` as `POSTGRES_PASSWORD`. The variable only sets the password when the volume is first created.

## Next

- [Create your first course](create-course.md)
- [Run it on a server](install-vds.md)
- [All settings](configuration.md)
