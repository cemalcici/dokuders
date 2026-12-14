# Yapılandırma

🇬🇧 [English](https://dokuders.cemalcici.com/latest/usage/configuration/)

dokuders ortam değişkenleriyle yapılandırılır. Docker Compose ile proje kökündeki `.env` dosyasına yaz; `.env.example` yaygın olanları listeler.

`docker-compose.prod.yml` uygulamaya yalnız `POSTGRES_PASSWORD`, `OWNER_KEY`, `OPENROUTER_API_KEY` ve `DOKUDERS_PUBLIC_URL` değerlerini geçirir. Orada model gibi başka bir ayarı değiştirmek için onu `web` servisinin `environment` bölümüne ekle.

## Ortam değişkenleri

### Zorunlu

| Değişken | Açıklama |
| --- | --- |
| `OWNER_KEY` | Kurulum şifresi. En az 32 karakter ve en az 12 farklı karakter; yoksa uygulama açılmaz. `openssl rand -hex 32` ile üret. |
| `OPENROUTER_API_KEY` | Bütün sohbet ve embedding çağrılarında kullanılan OpenRouter anahtarın. Yoksa uygulama açılır ve vitrin çalışır, ama model işlemleri başarısız olur. |

### Veritabanı ve servisler

| Değişken | Varsayılan | Açıklama |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | `postgres` (yerel compose) | PostgreSQL volume'ü ilk oluşturulurken belirlenen parola. `docker-compose.prod.yml`'de zorunlu. URL'de güvenli karakterler (hex) kullan. |
| `PG_DSN` | `POSTGRES_PASSWORD`'dan kurulur | PostgreSQL bağlantı adresi. Compose ile boş bırak. |
| `MCP_URL` | `http://mcp:8001/mcp` | MCP sunucusunun adresi. |
| `PHOENIX_URL` | `http://phoenix:6006` (yerel compose) | Phoenix adresi. İzlemeyi kapatmak için boş bırak. |

### Web ve dağıtım

| Değişken | Varsayılan | Açıklama |
| --- | --- | --- |
| `DOKUDERS_PUBLIC_URL` | — (`docker-compose.prod.yml`'de zorunlu) | Sunucu kurulumunun herkese açık kökeni; üretim compose'u aşağıdaki iki değer için bunu kullanır. |
| `DOKUDERS_API_URL` | `http://localhost:3000` | Tarayıcının WebSocket ve yüklemeler için kullandığı herkese açık köken (Reflex `api_url`). Sunucuda kendi HTTPS adresini yaz. |
| `DOKUDERS_DEPLOY_URL` | boş | Arayüzün herkese açık kökeni (Reflex `deploy_url`). |
| `DOKUDERS_FRONTEND_PATH` | boş | Arayüzün alt yolu, ör. `/dokuders`. |
| `DOKUDERS_BACKEND_PATH` | boş | API'nin alt yolu, ör. `/dokuders/_api`. |
| `DOKUDERS_SECURE_COOKIE` | `0` | Herkese açık sunucuda `1`: `/docs`, `/redoc` ve `/openapi.json`'ı kapatır. |
| `DOKUDERS_PROXY_PORT` | `8088` | İsteğe bağlı yerel nginx proxy'sinin (`--profile proxy`) host portu. |

`DOKUDERS_*` değerleri imaj derlenirken ön yüze yazılır. Değiştirdikten sonra yeniden derle: `docker compose up -d --build`.

### Modeller ve arama

| Değişken | Varsayılan | Açıklama |
| --- | --- | --- |
| `COURSE_LLM_MODEL` | `ALLOWED_LLMS`'in ilk elemanı | İstek model seçmediğinde kullanılan model. |
| `LLM_MODEL` | `anthropic/claude-haiku-5.5` | `/ask` ucunun modeli; yansıtıcının varsayılanı. |
| `REFLECTOR_LLM_MODEL` | `LLM_MODEL` değeri | Öğrenen gözlemlerini yazan yansıtıcının modeli. |
| `EMBEDDING_MODEL` | `qwen/qwen3-embedding-8b` | Embedding modeli. Collection'lar modele göre ayrıdır; değiştirirsen sayfalar yeniden embed edilir. |
| `DISTANCE_THRESHOLD` | `0.30` | Bu vektör mesafesinin üstündeki arama sonucu ilgisiz sayılır. |
| `OPENROUTER_API_BASE` | OpenRouter varsayılanı | OpenRouter sohbet istemcisi için özel taban URL. |

Varsayılanlar ölçümlerden gelir; değiştirmeden önce [Değerlendirme](../development/evals.md) sayfasına bak.

## Kurulum şifresi

`OWNER_KEY` kurulumunun tek kapısıdır. Şifre olmadan yalnız ana sayfa, giriş, durum ve vitrin sayfaları ile salt okunur `/health`, `/sources`, `/llms` ve `/showcase` uçları açılır.

- `openssl rand -hex 32` kullan (64 hex karakter). Başka bir yerde kullandığın şifreyi kullanma.
- Karşılaştırma sabit zamanlıdır. Her yanlış deneme 0,5 saniye gecikir; bir dakikada 20 yanlış denemeden sonra uç `429` döner, ama doğru anahtar yine çalışır.
- Girişten sonra anahtar yalnız sunucu tarafındaki arayüz durumunda tutulur ve 30 dakika işlem olmayınca bırakılır.
- HTTP istemcileri anahtarı `X-Owner-Key` başlığında gönderir.
- Değiştirmek için `.env`'i düzenle ve yeniden başlat: `docker compose up -d`.

## Model seçimi

Kurs oluştururken modelini bir listeden seçersin; o kursun ders yazarı, değerlendiricisi ve ders sohbeti aynı modeli kullanır. Liste `src/dokuders/config.py` içindeki `ALLOWED_LLMS`'dir:

| Model | Not |
| --- | --- |
| `openai/gpt-5.6-luna` | Varsayılan: bütün grilling denetimlerini en düşük maliyetle geçti |
| `anthropic/claude-sonnet-5.5` | Daha hızlı, yaklaşık 8-10 kat pahalı |
| `deepseek/deepseek-v4.1-flash` | Bütün grilling denetimlerini geçti |

Listede yalnız grilling eval'inin bütün denetimlerini geçen modeller var. Başka bir OpenRouter modeli sunmak için onu `ALLOWED_LLMS`'e (maliyet etiketi için fiyatlarını `LLM_PRICES`'a) ekle, tercihen onunla [grilling eval'ini](../development/evals.md) çalıştır ve imajı yeniden derle.
