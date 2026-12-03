# dokuders

Docker Compose v2.24 veya üzeriyle uygulamayı başlat:

```sh
[ -f .env ] || cp .env.example .env
docker compose up -d --build
```

[http://localhost:3000/yeni-kurs](http://localhost:3000/yeni-kurs) adresinde kurs aç. Yerelde sahip olarak kurs oluşturmak için `.env` dosyanda `DOKUDERS_LOCAL_OWNER=1` ve geçerli bir `OPENROUTER_API_KEY` ayarla. `docker compose down` servisleri durdurur ve veri birimlerini korur.

| Servis | Yerel port |
| --- | ---: |
| Reflex ve FastAPI (`web`) | 3000 |
| PostgreSQL | 5432 |
| MCP (Streamable HTTP) | 8001 |
| Phoenix UI | 6006 |
| Phoenix OTLP gRPC | 4317 |

Compose'da HTTP istemcileri de 3000 portunu kullanır. Örneğin, `/health` ve `/docs` aynı adrestedir. Web imajı ön yüzü derleme sırasında üretir ve Uvicorn hazır dosyaları Reflex ve FastAPI ile aynı porttan sunar.

### Yerel Reflex geliştirme

```sh
docker compose up -d postgres mcp phoenix
REFLEX_ENV_FILE=.env PG_DSN=postgresql://postgres:postgres@localhost:5432/dokuders \
  MCP_URL=http://localhost:8001/mcp PHOENIX_URL=http://localhost:6006 uv run reflex run
```

Geliştirme kipinde arayüz varsayılan olarak 3000, API 8000 portunda açılır. `uv run reflex run --env prod --backend-host 0.0.0.0` üretim kipinde ikisini tek porttan sunar ve ön yüzü yeniden derler.

### Alt yol provası

Aynı değişkenleri imaj derlerken ve çalıştırırken kullan. Reflex ön yüz yolunu, WebSocket ve yükleme adreslerini derleme sırasında pakete yazar. `DOKUDERS_*` yollarını değiştirirsen `docker compose up --build` ile web imajını yeniden derle.

```sh
export DOKUDERS_FRONTEND_PATH=/dokuders
export DOKUDERS_BACKEND_PATH=/dokuders/_api
export DOKUDERS_API_URL=http://127.0.0.1:8088
docker compose --profile proxy up -d --build
```

[http://127.0.0.1:8088/dokuders/yeni-kurs](http://127.0.0.1:8088/dokuders/yeni-kurs) adresinde arayüzü, `/dokuders/_api/health` adresinde API'yi dene. Yayın adresini belirtmek için `DOKUDERS_DEPLOY_URL` kullanılabilir.

### Dokploy ile canlıya alım

Üretimde `docker-compose.prod.yml` kullanılır. Traefik özgün `Host` başlığını ve WebSocket yükseltmesini web servisine geçirir. Uygulama `/dokuders` önekini beklediği için **Strip Path kapalı** olmalıdır. [Kurulum, demo verisi ve geri alma adımları](docs/deploy.md)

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
curl -fsS http://localhost:3000/ingest -H 'Content-Type: application/json' \
  -d '{"url":"https://docs.getdbt.com/docs/build/unit-tests.md","source":"dbt"}'

curl -fsS http://localhost:3000/ask -H 'Content-Type: application/json' \
  -d "{\"question\":\"dbt'de unit test ne zaman çalışır?\"}"
```

## Değerlendirme (F05)

Komutları Compose projesinin kökünde çalıştırın. API konteyneri OpenRouter anahtarını kullanır ve `./evals` bind mount'u üzerinden corpus, Markdown cache ve sonuçları repoya yazar.

1. Servisleri güncelleyin ve corpus'u çıkarın.

   ```sh
   docker compose up -d --build
   docker compose exec web python -m dokuders.evals.corpus
   ```

2. Dört embedding adayının taban collection'larını yükleyin. İlk başarılı indirme cache'e yazılır ve sonraki adaylar aynı Markdown'ı kullanır.

   ```sh
   for model in baai/bge-m3 intfloat/multilingual-e5-large qwen/qwen3-embedding-8b openai/text-embedding-3-small; do
     docker compose exec -T web python -m dokuders.evals.ingest --model "$model" || break
   done
   ```

3. Soru setini üretin ve `evals/review_sample.md` içindeki alıntıları inceleyin.

   ```sh
   docker compose exec web python -m dokuders.evals.generate
   ```

4. Embedding adaylarını aynı dataset ve vektör aramasıyla kıyaslayın.

   ```sh
   for model in baai/bge-m3 intfloat/multilingual-e5-large qwen/qwen3-embedding-8b openai/text-embedding-3-small; do
     docker compose exec -T web python -m dokuders.evals.run --model "$model" --variant base --search vector || break
   done
   docker compose exec web python -m dokuders.evals.report
   ```

5. Rapordan seçilen modeli `MODEL` değişkenine atayın. Başlık prefix'i ve parent bağlamını vektör aramasıyla ölçün. Seçilen chunking ayarını koruyarak arama yöntemlerini kıyaslayın.

   ```sh
   docker compose exec web python -m dokuders.evals.ingest --model "$MODEL" --heading-prefix
   docker compose exec web python -m dokuders.evals.run --model "$MODEL" --variant prefix --search vector
   docker compose exec web python -m dokuders.evals.run --model "$MODEL" --variant base --search vector --parent
   docker compose exec web python -m dokuders.evals.run --model "$MODEL" --variant base --search hybrid
   docker compose exec web python -m dokuders.evals.report
   ```

   Hybrid ölçümünde seçime göre `--variant prefix` veya `--parent` kullanın. Phoenix'e de kaydedilecek ölçümlere `--phoenix` ekleyin. Yerel sonuçlar `evals/results/`, karşılaştırma tablosu `evals/results/summary.md` altında yazılır.

## Veri modeli (F06)

- `learners` tek site sahibini ve tarayıcı oturumunun SHA-256 özetiyle tanınan ziyaretçileri tutar. Özel kurslar ve olaylar öğrenciye göre ayrılır.
- `courses` öğrencinin hedefini, kaynak ve embedding modelini, seçtiği BYOK LLM modelini, thread kimliğini, kapsam raporunu ve kurs durumunu saklar.
- BYOK anahtarı oturum belleğinde kalır. Değişmez olay günlüğü, iç içe JSON alanlarında da gizli bilgi anahtarlarını reddeder.
- Ziyaretçi içeriği ve Store modeli PostgreSQL'e tarayıcı oturum anahtarından türetilen, sunucuda saklanmayan bir anahtarla AES-GCM şifreli yazılır. `enc:v2:` biçimi her şifreli değeri öğrenciye ve tablo.sütun konumuna bağlar. Sahip ve vitrin verisi açık kalır.
- Ziyaretçi kayıtlarında kimlikler (oturum özeti dahil), pozisyonlar, modül, ders ve sözlük satırı sayıları, modül başına URL sayısı, durumlar, alıştırma `verdict` değeri, quiz tamsayıları ve doğruluğu, olay türü ve zaman damgaları görünür. Belge kaynağını gösteren `source_id`, `llm_model`, `embedding_model`, F07'nin ziyaretçiler için `uuid4` ile üreteceği `thread_id`, alanların NULL olup olmadığı ve şifreli içeriğin 64 baytlık uzunluk kovası da görünür.
- Oturum anahtarını unutmak içeriği yedeklerde de erişilemez kılar (crypto-shredding). F14 temizliği 7 gün kullanılmayan ziyaretçileri siler.
- Ziyaretçi prompt'ları Phoenix/OpenTelemetry'ye gönderilmez. F07 ve sonrası ajanlar izleme callback'lerinden önce `tracing_allowed` denetimini yapar. Ziyaretçi checkpoint'leri yalnız sunucu sürecinin belleğinde tutulur. Sunucu yeniden başlatılırsa tamamlanmamış kurs oluşturma çalışmaları kaybolur. Sahibin checkpoint'leri PostgreSQL'de saklanır.
- Vitrin, sahibin yayınladığı kursları ve hazır derslerin `public_view` görünümünü sunar. Ziyaretçi silinince PostgreSQL bağlı kayıtları siler, çağıran da commit sonrası Store modelini temizler.
- `modules` sıralı modülleri ve onaydan sonra çekilecek sayfaları saklar.
- `lessons` sıralı ders planlarını, üretilen blokları ve uyarlama notunu saklar.
- `glossary` kursun İngilizce teknik terimlerini ve Türkçe açıklamalarını saklar.
- `progress` öğrencinin her dersteki ilerleme durumunu ve zamanlarını saklar.
- `quiz_attempts` quiz seçeneklerini, sonuçları ve deneme sırasını saklar.
- `exercise_submissions` açık uçlu cevapları ve değerlendirme sonuçlarını saklar.

- `learning_events` kurslar arası öğrenme sinyallerini ve yapılandırılmış özgeçmiş beyanlarını yalnız eklenen bir olay günlüğünde saklar. Beyanlar kavram hakimiyetine etki etmez.
- Öğrenci modeli, bu günlükten türetilen kavram hakimiyetini ve kanıtlı gözlemleri LangGraph Store'da `("learner", str(learner_id))` ad alanında `"model"` anahtarıyla tutar.
- `refresh_learner_model` modelin tek yazarıdır. Yeni olayları sırayla işler, öğrenci düzeltmelerini uygular ve F11 yansıtıcısına bir bağlantı noktası sağlar.

Compose PostgreSQL servisi çalışırken repository testlerini aşağıdaki komutla çalıştırın.

```bash
TEST_PG_DSN=postgresql://postgres:postgres@localhost:5432/dokuders uv run pytest tests/test_repo.py
```

## F07 · Kurs ajanı I

Reflex’teki **Yeni kurs** sayfasında hedefi, isteğe bağlı kaynağı ve OpenRouter modelini seç. Önerilen şıkkı, başka bir şıkkı veya kendi cevabını gönder. Son cevap kaydedilince kurs tasarımı başlar. Sayfa yenilenince `?course=` kimliğiyle güncel adım yeniden okunur. İstersen kursa başlamadan önce özgeçmişten mesleki beyan çıkarabilirsin.

| Yöntem ve yol | İstek ve sonuç |
| --- | --- |
| `GET /sources`, `GET /llms` | Kayıtlı doküman kaynakları ve seçilebilir model adayları |
| `POST /courses` | `{"goal":"…","source_slug":null}` ile kurs kimliği ve ilk adım |
| `POST /courses/{course_id}/answer` | `{"answer":"…","number":1}` ile sonraki adım |
| `GET /courses/{course_id}/grilling` | Bekleyen soru, kaydedilmiş cevapla devam adımı, başlayan tasarım veya yeniden başlatma seçeneği |
| `POST /courses/{course_id}/resume` | Kaydedilmiş cevaptan sonra görüşmeye devam eder |
| `POST /courses/{course_id}/restart` | Tamamlanmamış görüşmeyi aynı kurs için yeni bir thread'de başlatır |
| `POST /learner/background` | JSON `{"text":"…"}` (20.000 karakter) veya multipart `file` (2 MB ve 20 sayfaya kadar PDF) ile mesleki beyan özeti |
| `DELETE /learner` | Ziyaretçinin kurslarını, öğrenme olaylarını, profilini ve checkpoint'lerini siler |

Sahip, `OWNER_KEY` ortam değişkenine karşılık gelen `X-Owner-Key` başlığını gönderir ve sunucunun `OPENROUTER_API_KEY` değerini kullanır. Yalnız kendi bilgisayarında geliştirme yaparken başlıksız sahip erişimi için `.env` dosyana `DOKUDERS_LOCAL_OWNER=1` ekle. Sunucuda bu ayarı etkinleştirme. `/ask` ve `/ingest` sunucu anahtarını kullanır ve sahip erişimi ister.

Ziyaretçi `X-Dokuders-Session` ve kendi anahtarıyla `X-OpenRouter-Key` (BYOK) başlıklarını gönderir. Her iki öğrenci türü de `X-LLM-Model` ile `/llms` listesinden bir aday seçebilir. Ziyaretçi trace'leri kapalıdır. Özgeçmiş çıkarımı her iki öğrenci türü için de izlenmez ve yalnız yapısal özet saklanır. Tarayıcı çerezine oturum verme ve ziyaretçi anahtar formu F14’te gelecek.

```bash
docker compose exec web python -m dokuders.evals.grilling --models all
```

Tekli veya virgülle ayrılmış model kimlikleri de verilebilir. Rapor ve transcript'ler `evals/results/grilling_*` dosyalarına yazılır. `--phoenix` sentetik örnekleri `dokuders-grilling-v1` dataset'ine ekler ve ölçümleri model başına deney olarak yükler.


## F08 · Kurs ajanı II

Görüşme bitince kaynak keşifçisi dokümanın içindekilerini ve başlıklarını inceler. `page_outline` herkese açık belge sayfasını sunucuda indirir ve yalnız başlıklarını döndürür. Onaydan önce belge gövdesi saklanmaz ve embedding üretilmez. Müfredat tasarımcısı, kapsam raporundaki sayfalardan sıralı modüller, ders hedefleri ve bir terim sözlüğü hazırlar. **Yeni kurs** ekranı ilerlemeyi gösterir. Rapor ve müfredat hazır olduğunda **Onayla** ya da **Değişiklik iste** seçeneği çıkar. Değişiklik isteğinde geri bildirim yazmak gerekir. Her tasarım çalışması **Öneri 1** ile başlar ve en çok üç öneri sunar.

| Yöntem ve yol | İstek ve sonuç |
| --- | --- |
| `GET /courses/{course_id}/design` | `designing`, `proposal`, `ingesting`, `ready` veya `error` |
| `POST /courses/{course_id}/design/decision` | `{"decision":"reject","message":"…","proposal_number":1}` veya aynı numarayla `approve` |
| `POST /courses/{course_id}/design/restart` | Onay öncesi yeni tasarım çalışması açar. Onaydan sonra eksik belge yüklemesini tekrar dener. |

Onay, kapsam raporunu ve müfredatı tek veritabanı işlemiyle kaydeder. Arka plan işi modül sayfalarını sırayla yükler. Üretim collection'ında bulunan sayfalar paylaşılır. Yeni embedding'ler öğrencinin OpenRouter anahtarını kullanır. Bir sayfa yüklenemezse diğerleri işlenir. Yeniden deneme hazır sayfaları atlar.

İlerleme satırları yalnız genel doküman başlıkları ve sayılar taşır, API sürecinin belleğinde kalır. Ziyaretçinin OpenRouter anahtarı ve oturumundan türetilen şifreleme anahtarı kendi başlattığı tasarım ve belge yükleme işleri boyunca yalnız bellekte tutulur ve hiçbir yere yazılmaz. Ziyaretçinin raporu, müfredatı ve karar olayları şifreli saklanır. Sahibin verisi şifresiz saklanır. API yeniden başlarsa ziyaretçi tasarımını yeniden başlatabilir. Sahibin bekleyen önerisi PostgreSQL checkpoint'inden okunabilir.

## F09 · Ders yazarı

Müfredatı onaylayınca belgeler yüklenir ve ilk modülün ilk dersi aynı arka plan işinde yazılır. **Hazır** ekranından **Kursa git** bağlantısıyla kapsamı, sıralı dersleri ve sözlüğü aç. Sonraki dersler için **Dersi hazırla** düğmesini kullan. Üretim başarısız olursa aynı düğmeyle yeniden dene.

Ders yazarı dört beceri kullanır. Kaynak araması önce açık modülün onaylı sayfalarına, gerekirse önceki modüllere bakar. Ders anlatım, quiz, isteğe bağlı kod tahmini ve alıştırma bloklarından oluşur. Quiz gerekçesi seçimden sonra, kod açıklaması tahminden sonra görünür. Kod çalıştırılmaz. Tüm quizler doğru cevaplanınca ve alıştırma gönderilince ders tamamlanır.

| Yöntem ve yol | İstek ve sonuç |
| --- | --- |
| `GET /courses/{course_id}` | Kurs hedefi, kapsam, müfredat, ders durumları ve sözlük |
| `GET /courses/{course_id}/lessons/{lesson_id}` | Ders durumu, öğrenciye açık bloklar, deneme geçmişi ve ilerleme |
| `POST …/generate` | Planlı veya hatalı ders için arka plan üretimini başlatır |
| `POST …/quiz` | `{"block_index":1,"chosen_option":0}` ile seçilen şıkkı değerlendirir |
| `POST …/code-reveal` | `{"block_index":2,"prediction":"…"}` ile tahmini kaydeder ve açıklamayı açar |
| `POST …/exercise` | `{"block_index":3,"answer":"…"}` ile alıştırma cevabını kaydeder |

Blok ve şık indeksleri sıfırdan başlar. Ziyaretçi ders içeriği, kod tahmini ve alıştırma cevabı şifreli kaydedilir. Üretim çağrıları ziyaretçiler için izlenmez, embedding sorgusu öğrencinin OpenRouter anahtarını kullanır.

## F10 · Alıştırma değerlendirmesi ve ders sohbeti

Alıştırma cevabı kaydedilince değerlendirme arka planda başlar. Değerlendirici yalnız alıştırmanın kaynak parçalarını ve rubriğini kullanır. Geçerli sonuç, geri bildirimle birlikte kaydedilir ve öğrenci modelindeki kavram hakimiyetine işlenir. Ders ayrıntısı, her alıştırma için `submitted`, `evaluation` (`none`, `pending`, `done`, `failed`), `verdict` ve `feedback` döndürür. `pending` sırasında aynı ders uç noktasını sorgula. `failed` durumunda kayıtlı cevap yeniden değerlendirilebilir.

Ders sohbeti onaylı kurs sayfalarında, geçerli modülden başlayarak arar. Arayüz `chat_mode` alanından alıştırma gönderilene kadar `ipucu`, sonra `normal` modunu okur. Sohbet cevabında ve geçmişinde ilgili kaynakların URL ve başlık çiftleri döner. Sohbet soruları ve değerlendirme olayları ziyaretçiler için şifreli saklanır. Ziyaretçi sohbet geçmişi süreç belleğinde, sahip geçmişi PostgreSQL'de tutulur.

| Yöntem ve yol | İstek ve sonuç |
| --- | --- |
| `GET /courses/{course_id}/lessons/{lesson_id}/chat` | `[{role, content, sources, mode}]` biçiminde sohbet geçmişi |
| `POST /courses/{course_id}/lessons/{lesson_id}/chat` | `{"message":"…"}` (1–1000 karakter) ile `{answer, sources, mode}`. Aynı ders için tur sürüyorsa 409. |
| `POST /courses/{course_id}/lessons/{lesson_id}/exercise/{block_index}/evaluate` | Başarısız değerlendirme için tekrar deneme başlatır (202). |

```bash
UV_NO_CACHE=1 uv run --no-sync pytest -q
```
