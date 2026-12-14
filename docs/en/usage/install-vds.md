# Install on a server (VDS)

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/usage/install-vds/)

dokuders runs on any Linux server with Docker Compose. Two setups are described here: a plain server with Caddy in front, and a Dokploy (Traefik) server using `docker-compose.prod.yml`.

> **HTTPS is mandatory**
>
> If you expose dokuders on a domain or an IP address, serve it over HTTPS only. Over plain HTTP the owner password travels unencrypted over the WebSocket.

## Before you start

- A domain whose DNS record points to the server (for example `ders.example.com`).
- Docker with Compose v2.24 or newer on the server.
- Three secrets. Generate the first two separately with `openssl rand -hex 32`:
    - `OWNER_KEY`: the owner password (at least 32 characters, at least 12 distinct).
    - `POSTGRES_PASSWORD`: the database password. Use hex: it ends up in a connection URL, so it must contain only URL-safe characters.
    - `OPENROUTER_API_KEY`: the key you create in your [OpenRouter](https://openrouter.ai) account.

Write the values without quotes.

## Option A: plain server with Caddy

The app stays on `127.0.0.1:3000`; Caddy terminates TLS, redirects HTTP to HTTPS and forwards WebSockets.

1. Open TCP 80 and 443 in the firewall. Do not expose port 3000.
2. Clone the repository on the server and create `.env`:

    ```sh
    git clone https://github.com/cemalcici/dokuders.git
    cd dokuders
    cp .env.example .env
    ```

3. Fill in `.env` with your own domain:

    ```sh
    OWNER_KEY=<openssl rand -hex 32>
    POSTGRES_PASSWORD=<openssl rand -hex 32>
    OPENROUTER_API_KEY=<your OpenRouter key>
    DOKUDERS_API_URL=https://ders.example.com
    DOKUDERS_DEPLOY_URL=https://ders.example.com
    DOKUDERS_SECURE_COOKIE=1
    PHOENIX_URL=
    ```

    `DOKUDERS_SECURE_COOKIE=1` turns off the public API docs (`/docs`, `/redoc`, `/openapi.json`). `PHOENIX_URL=` (empty) turns tracing off.

4. Build and start the web service; PostgreSQL and MCP start as its dependencies, Phoenix does not:

    ```sh
    docker compose up -d --build web
    ```

5. Add a site block to your [Caddyfile](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy) and reload Caddy. Caddy obtains the certificate automatically ([automatic HTTPS](https://caddyserver.com/docs/automatic-https)):

    ```caddyfile
    ders.example.com {
        reverse_proxy 127.0.0.1:3000
    }
    ```

6. Check `https://ders.example.com/health`; it should return `{"status":"ok","db":"ok"}`. Then open `https://ders.example.com/giris` and sign in.

If you serve the app on an IP address instead of a domain, use a TLS certificate that is valid for that IP and trusted by your browsers.

## Option B: Dokploy or Traefik with `docker-compose.prod.yml`

`docker-compose.prod.yml` is a production file: restart policies, memory limits, no host ports, no Phoenix, and only `web` joins the external `dokploy-network` used by Traefik. The app is served under the sub-path `/dokuders` (UI at `/dokuders`, API at `/dokuders/_api`).

> **Set your public URL**
>
> `docker-compose.prod.yml` requires `DOKUDERS_PUBLIC_URL` (scheme and host, no path, e.g. `https://ders.example.com`). It is baked into the frontend at build time and used as both `DOKUDERS_API_URL` and `DOKUDERS_DEPLOY_URL`; the build fails if it is missing.

1. In Dokploy, create a project and a **Docker Compose** service. Select the Git repository and revision, and set the compose path to `docker-compose.prod.yml`. Make sure the server has the external `dokploy-network` network.
2. In the service's **Environment** screen, enter `POSTGRES_PASSWORD`, `OWNER_KEY`, `OPENROUTER_API_KEY` and `DOKUDERS_PUBLIC_URL`. Do not enter `PG_DSN`; the compose file builds it from `POSTGRES_PASSWORD`.
3. In **Domains**, add a domain for the `web` service ([Dokploy compose domains](https://docs.dokploy.com/docs/core/docker-compose/domains)):

    | Setting | Value |
    | --- | --- |
    | Service | `web` |
    | Host | your domain |
    | Path | `/dokuders` |
    | Internal Path | empty |
    | Container Port | `3000` |
    | Strip Path | **off** |
    | HTTPS | on, with a certificate for the domain |

    **Strip Path must be off.** The app expects the `/dokuders` prefix in every request; Traefik must forward the original path, the `Host` header and the WebSocket upgrade.

4. Deploy and check `https://<your-domain>/dokuders/_api/health` for `{"status":"ok","db":"ok"}`. Open a course and confirm in the browser's network tab that the WebSocket connects.

To use a different sub-path, change `DOKUDERS_FRONTEND_PATH` and `DOKUDERS_BACKEND_PATH` (both under `build.args` and `environment`) and the URL in the `web` healthcheck, then rebuild. Any change to the path, domain or `DOKUDERS_SECURE_COOKIE` needs a rebuild of the web image.

## Operations

**Privacy of logs.** The app does not log client IPs. If your reverse proxy writes access logs (for example Traefik in Dokploy), check its settings and turn off IP logging for this app if you do not want it.

**Rate limits.** Limits are counted per process and do not use IPs: 20 failed owner sign-ins, 120 model operations by the owner and 600 showcase reads per minute. Excess requests get `429`. For bulk abuse, add rules at your CDN or proxy.

**Backup.** Take a `pg_dump` before every upgrade:

```sh
docker compose exec -T postgres pg_dump -U postgres -d dokuders -Fc > dokuders-$(date +%F).dump
```

With Dokploy, run the same with `docker exec <postgres-container>` on the server.

**Upgrade.** Pull the new revision (or redeploy it in Dokploy) and rebuild. The API applies schema changes automatically at startup.

**Restore.** Stop `web` so nothing writes during the restore, restore the archive, then start `web` again:

```sh
docker compose stop web
docker compose exec -T postgres pg_restore -U postgres -d dokuders \
  --clean --if-exists --no-owner --no-privileges --single-transaction --exit-on-error < dokuders.dump
docker compose start web
```

**Rollback.** Redeploy the previous working Git revision with the same project and volume names. If the database must go back too, restore the pre-upgrade archive as above.
