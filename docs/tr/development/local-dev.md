# Yerel geliştirme

🇬🇧 [English](https://dokuders.cemalcici.com/latest/development/local-dev/)

## Kurulum

Gerekenler: Python 3.12 ya da üzeri, [uv](https://docs.astral.sh/uv/), Docker ve Compose v2.24 ya da üzeri.

```sh
git clone https://github.com/cemalcici/dokuders.git
cd dokuders
uv sync
cp .env.example .env
```

`.env` dosyasında `OWNER_KEY` (`openssl rand -hex 32`) ve `OPENROUTER_API_KEY` değerlerini ayarla. `.env` git'e girmez ve imajlara hiç kopyalanmaz (`.dockerignore` bir izin listesidir).

## Seçenek 1: her şey Docker'da

```sh
docker compose up -d --build
```

Üretime benzer derlemeyi denemek için bunu kullan. Kod değişikliğinden sonra aynı komutla yeniden derle. Arayüz ve API 3000 portunu paylaşır.

## Seçenek 2: Reflex'i çalışma kopyandan çalıştır

Yardımcı servisleri Docker'da, uygulamayı hot reload ile çalıştır:

```sh
docker compose up -d postgres mcp phoenix
PG_DSN=postgresql://postgres:postgres@localhost:5432/dokuders MCP_URL=http://localhost:8001/mcp \
  PHOENIX_URL=http://localhost:6006 uv run --env-file .env reflex run
```

Geliştirme kipinde arayüz 3000, API 8000 portunda çalışır. Aynı komut `--env prod --backend-host 0.0.0.0` ile ikisini tek porttan sunar ve ön yüzü yeniden derler.

3000 portunda zaten bir `web` konteyneri çalışıyorsa önce onu durdur: `docker compose stop web`.

## Alt yol dağıtımının provası

Üretim uygulamayı `/dokuders` gibi bir yol altında sunabilir. Pakete dahil nginx proxy'si (`--profile proxy`) bunu yerelde yeniden üretir. Reflex yolları derleme sırasında ön yüze yazar; bu yüzden derlerken ve çalıştırırken aynı değişkenleri kullan:

```sh
export DOKUDERS_FRONTEND_PATH=/dokuders
export DOKUDERS_BACKEND_PATH=/dokuders/_api
export DOKUDERS_API_URL=http://127.0.0.1:8088
docker compose --profile proxy up -d --build
```

Arayüz için <http://127.0.0.1:8088/dokuders/yeni-kurs>, API için <http://127.0.0.1:8088/dokuders/_api/health> adresini aç. Host portunu `DOKUDERS_PROXY_PORT` ile değiştir.

## Yararlı uçlar

| Yol | Amaç |
| --- | --- |
| `/health` | Hazırlık: `{"status":"ok","db":"ok"}` ya da `503` |
| `/docs` | OpenAPI arayüzü (`DOKUDERS_SECURE_COOKIE=1` iken kapalı) |
| `/durum` | Arayüzdeki durum sayfası |
| `http://localhost:8001/mcp` | MCP sunucusu; `get_toc` ve `fetch_page`'i denemek için herhangi bir MCP istemcisini bağla |
| `http://localhost:6006` | Phoenix izleri |

Sahip uçları `X-Owner-Key` başlığı ister, ör. (Docker'da 3000, `reflex run` ile 8000 portu):

```sh
curl -fsS http://localhost:3000/learner/profile -H "X-Owner-Key: $OWNER_KEY"
```

## Veritabanı

```sh
docker compose exec postgres psql -U postgres -d dokuders
```

`src/dokuders/db/schema.sql` API açılışında uygulanır ve tekrar çalıştırılması güvenlidir. Şema değişikliklerini, dosyanın zaten yaptığı gibi, mevcut veritabanlarında da çalışacak biçimde yaz (`IF NOT EXISTS`, korumalı `DO` blokları).

## Sonra

- [Test ve CI](testing-ci.md)
- [Beceriler](skills.md)
