# Secure installation

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/usage/secure-install/)

Check this list before you open your dokuders server to the internet. The setup steps are in [Install on a server](install-vds.md).

## Checklist

1. **Serve over HTTPS only.** Over plain HTTP the owner password travels unencrypted. Set `DOKUDERS_API_URL` (or `DOKUDERS_PUBLIC_URL` in production compose) to your `https://` address.
2. **Open only the ports you need.** Allow SSH, 80 and 443 in the server's firewall. Docker can bypass firewall rules on published ports, so keep the `127.0.0.1:` prefix in `docker-compose.yml`.
3. **Generate strong secrets.** Create `OWNER_KEY` and `POSTGRES_PASSWORD` separately with `openssl rand -hex 32`. Keep `.env` out of Git and make it readable only by you: `chmod 600 .env`.
4. **Set `DOKUDERS_SECURE_COOKIE=1`.** It turns off the public API docs. `docker-compose.prod.yml` already does this.
5. **Limit your OpenRouter key.** Give the key a credit limit in OpenRouter, so a leaked key has a bounded cost.
6. **Add a rate limit in front.** dokuders counts requests for the whole installation, not per visitor. If you use Cloudflare, add a rate limiting rule for your dokuders path.
7. **Back up before every update.** See [Operations](install-vds.md#operations).

## Keep it up to date

Pull the new version, then rebuild with fresh base images:

```sh
docker compose build --pull --no-cache
docker compose pull postgres
docker compose up -d web
```

The PostgreSQL image stays on version 17 and Debian 12 (bookworm). Do not change either without a dump and restore: a different Debian release can change text sorting and corrupt indexes.

## What is already protected

- Your courses, profile and every model call need the owner password. Visitors can only open the home, sign-in, status and showcase pages.
- Pages and API responses carry a Content Security Policy, `X-Content-Type-Options` and `Referrer-Policy`. Other sites cannot show dokuders in a frame.
- With an `https://` address, responses also carry HSTS. The browser then refuses plain HTTP for that host name for one year, **including other apps on the same host name**.
- The web and MCP containers run without root. All three containers drop unneeded Linux capabilities, and MCP and PostgreSQL have a read-only root filesystem.
- After 20 wrong passwords in a minute, further wrong attempts get `429`. The correct password still works.

If your proxy or CDN injects scripts into pages, the Content Security Policy blocks them. Turn that feature off for dokuders.

## Report a vulnerability

Follow the [security policy](https://github.com/cemalcici/dokuders/blob/main/SECURITY.md).
