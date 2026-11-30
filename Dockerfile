FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
# Uygulama komutlarının sanal ortamdaki Python ve paketleri kullanmasını sağlar.
ENV PATH="/app/.venv/bin:$PATH"

# Bağımlılıkları ayrı katmanda kurarak kaynak kodu değiştiğinde bu katmanı yeniden kullanır.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Kaynak dosyaları kopyalandıktan sonra uygulama paketini kurar.
COPY src/ src/
RUN uv sync --frozen --no-dev
