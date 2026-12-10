FROM python:3.13-slim AS python-base
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv

# Düzeltilmiş sistem paketlerini alır. Önbellekteki katman yenilenmez, güncellerken --no-cache ile derle.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Uygulama komutlarının sanal ortamdaki Python ve paketleri kullanmasını sağlar.
ENV PATH="/app/.venv/bin:$PATH"

# Bağımlılıkları ayrı katmanda kurarak kaynak kodu değiştiğinde bu katmanı yeniden kullanır.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Kaynak dosyaları kopyalandıktan sonra uygulama paketini kurar.
COPY src/ src/
RUN uv sync --frozen --no-dev
RUN useradd --uid 10001 --create-home --user-group dokuders

FROM python-base AS mcp
USER dokuders
CMD ["python", "-m", "dokuders.mcp_server.server"]

FROM python-base AS frontend
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/*
COPY rxconfig.py ./
COPY assets/ assets/
# Reflex 0.11 WebSocket ve yükleme adreslerini derleme sırasında pakete yazar.
ARG DOKUDERS_FRONTEND_PATH=""
ARG DOKUDERS_BACKEND_PATH=""
ARG DOKUDERS_API_URL=http://localhost:3000
ARG DOKUDERS_DEPLOY_URL=""
ARG DOKUDERS_SECURE_COOKIE=0
ENV REFLEX_CHECK_LATEST_VERSION=false
# Reflex ilk derlemede .web ve proje dosyalarını çalışma dizinine yazar.
RUN chown dokuders:dokuders /app
USER dokuders
RUN reflex export --frontend-only --no-zip

FROM python-base AS web
COPY rxconfig.py ./
COPY --from=frontend /app/.web/build/client/ .web/build/client/
COPY --from=frontend /app/.web/backend/ .web/backend/
COPY --from=frontend /app/.web/routes.json .web/routes.json
RUN chown -R dokuders:dokuders /app/.web \
    && install -d -o dokuders -g dokuders /app/uploaded_files
USER dokuders
# Reflex 0.11 'run --env prod' paketi yeniden derler. ASGI fabrikası hazır paketi
# aynı portta sunar; çalışma imajında Bun, Node veya npm kurulumu gerekmez.
ENV REFLEX_ENV_MODE=prod __REFLEX_SKIP_COMPILE=true __REFLEX_MOUNT_FRONTEND_COMPILED_APP=true
# Traefik'in X-Forwarded-Proto başlığına güven: yoksa yönlendirmeler https yerine http adresine gider.
# Web yalnız iç Docker ağından erişilebilir; istemci IP'si zaten uygulama katmanında atılıyor.
CMD ["uvicorn", "dokuders.web.app:app", "--factory", "--host", "0.0.0.0", "--port", "3000", "--no-access-log", "--log-level", "warning", "--proxy-headers", "--forwarded-allow-ips", "*"]
