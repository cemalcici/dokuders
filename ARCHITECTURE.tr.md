# Mimari

🇬🇧 [English](ARCHITECTURE.md)

dokuders tek kullanıcılı, kendi sunucunda çalıştırdığın (self-hosted) bir uygulamadır. Tek bir sahip kurar, `OWNER_KEY` ile giriş yapar ve model çağrılarını kendi OpenRouter anahtarıyla öder. Ziyaretçiler kursları yalnız salt okunur vitrinde okuyabilir.

## Servisler

| Servis | İmaj / giriş noktası | Görev | Yerel port |
| --- | --- | --- | ---: |
| `web` | `Dockerfile` (`web` aşaması), `uvicorn dokuders.web.app:app --factory` | Reflex arayüzü ve FastAPI rotaları tek süreçte, arka plan ajan işleri | 3000 |
| `mcp` | `Dockerfile` (`mcp` aşaması), `python -m dokuders.mcp_server.server` | `get_toc`, `fetch_page`, `page_outline` araçlarını sunan MCP sunucusu (Streamable HTTP, `/mcp`) | 8001 |
| `postgres` | `pgvector/pgvector:pg17-bookworm` | İlişkisel veri, pgvector embedding'leri, LangGraph checkpoint'leri ve Store | 5432 |
| `phoenix` | `arizephoenix/phoenix` | İsteğe bağlı OpenTelemetry izleme ve eval deneyleri | 6006, 4317 |

`docker-compose.yml` bütün portları `127.0.0.1`'e bağlar. Alt yol dağıtımının provası için isteğe bağlı bir nginx `proxy` servisi de vardır (`--profile proxy`, port 8088). `docker-compose.prod.yml` host portu yayımlamaz, Phoenix olmadan çalışır (`PHOENIX_URL` boş) ve reverse proxy ağına yalnız `web`'i bağlar. Şemayı API açılışta, tekrar çalıştırılabilir biçimde uygular (`src/dokuders/db/schema.sql`).

```mermaid
flowchart LR
    owner([Sahibin tarayıcısı]) -- "HTTPS, WebSocket" --> web
    visitor([Vitrin ziyaretçisi]) -- "salt okunur" --> web
    subgraph web["web (Reflex + FastAPI)"]
        ui[Reflex arayüzü] --> api[FastAPI servisleri]
        api --> agents[Ajanlar]
    end
    agents -- "get_toc / fetch_page / page_outline" --> mcp[mcp sunucusu]
    mcp -- "SSRF denetimli HTTP" --> docs[(Resmi dokümanlar:<br/>llms.txt, Sphinx, HTML)]
    agents -- "sohbet + embedding" --> openrouter[(OpenRouter)]
    api --> pg[(PostgreSQL + pgvector<br/>tablolar, checkpoint, Store)]
    agents -. "izler (isteğe bağlı)" .-> phoenix[Phoenix]
```

### Dokümana erişim (MCP)

Ajanlar dokümanı doğrudan indirmez; MCP sunucusunu çağırır.

- `get_toc(url, section, query, limit)` içindekileri keşfeder. Üç adapter'ı sırayla dener: site kökündeki `llms.txt`, verilen dizindeki Sphinx `objects.inv`, son olarak verilen HTML sayfasındaki ve bir düzey derinde onun bağlandığı sayfalardaki bağlantılar. Filtresiz çağrıda yalnız bölüm adlarını ve sayılarını döndürür; büyük bir dizin ajanın bağlamını doldurmaz.
- `fetch_page(url)` Markdown ya da düz metin döndürür; HTML ana içeriği bağlantılar ve kod blokları korunarak Markdown'a çevrilir.
- `page_outline(url)` bir sayfanın yalnız başlıklarını döndürür. Onaydan önce, hiçbir sayfa gövdesinin saklanmadığı ve embed edilmediği aşamada kullanılır.

### Arama

Onaydan sonra onaylı modüllerin sayfaları indirilir, parçalanır (Markdown başlıklarına göre; kod blokları bölünmez) ve OpenRouter üzerinden `qwen/qwen3-embedding-8b` ile bir pgvector collection'ına embed edilir. Her parça başlık yolunu ön ek olarak taşır. Arama yalnız vektörledir. 0,30 mesafe eşiği hangi sonuçların ilgili olduğunu belirler; ders yazımı ve sohbet, başlığı sorgudaki bir sözcükle eşleşen bölümü 0,45'e kadar da kabul eder; `/ask` ucunda en yakın sonucu eşiğin üstünde kalan soru LLM'e hiç gitmez. Bu seçimler `evals/` altındaki ölçümlerden gelir ([eval sayfası](https://dokuders.cemalcici.com)).

## Ajanlar

| Ajan | Kurulum | Kod | Beceriler (`SKILL.md`) | Görev |
| --- | --- | --- | --- | --- |
| Kurs ajanı (grilling) | `create_deep_agent`, alt ajansız | `agents/course/agent.py` | `course/skills/grilling` | `ask_learner` (`interrupt()`) ile en çok 5 soru sorar, içindekileri okur, doğrulanmış bir `CourseBrief` ile biter |
| Kurs tasarım ajanı | `create_deep_agent`, iki alt ajanlı | `agents/course/design.py` | — | Alt ajanları yönetir, `propose_curriculum` adımında insan onayı için durur |
| ↳ Kaynak keşifçisi (`kaynak-kesifcisi`) | deepagents `SubAgent` | `agents/course/design.py` | `course/subagent_skills/kapsam-raporu` | `get_toc` ve `page_outline` ile kapsam raporunu yazar |
| ↳ Müfredat tasarımcısı (`mufredat-tasarimcisi`) | deepagents `SubAgent` | `agents/course/design.py` | `course/subagent_skills/mufredat` | Modülleri, dersleri, sözlüğü ve ertelenen konuları yazar |
| Ders yazarı | `create_deep_agent`, alt ajansız, öğretme notu dışında salt okunur dosya sistemi, 60 adım sınırı | `agents/lesson/agent.py` | `lesson/skills/{anlatim,quiz,kod-blogu,alistirma,uyarlama}` | Onaylı sayfalarda arar, dersi `submit_lesson` ile teslim eder |
| Değerlendirici | `create_agent` (yapısal çıktı) | `agents/evaluator/agent.py` | `evaluator/degerlendirme` | Rubrik maddelerini, kod tahmininde iki sabit ölçütü tek tek işaretler; işaretlerle uyuşmayan hükmü kod reddeder |
| Ders sohbeti | `create_agent` | `agents/chat/agent.py` | `chat/ders-sohbeti`, `chat/ipucu` | Kurs sayfalarından cevap verir; ipucu modunu middleware ekler |
| Yansıtıcı | `create_agent` (yapısal çıktı) | `agents/reflector/agent.py` | `reflector/yansitma` | Kanıta dayalı gözlem ekler, günceller ya da emekliye ayırır |
| Rota ajanı | `create_deep_agent`, alt ajansız | `agents/path/agent.py` | `path/skills/rota` | En çok 3 soru sorar, 2-6 tek kaynaklı aşama önerir, tamamlananları atlar |

Bütün yollar `src/dokuders/` altındadır. Prosedürler prompt'ta değil `SKILL.md` dosyalarında durur; bkz. [beceriler sayfası](https://dokuders.cemalcici.com). Deep agent'lar salt okunur bir dosya sistemi backend'i alır ve genel amaçlı alt ajanları yoktur (ders yazarı tek bir dosyaya, Store'daki öğretme notuna yazabilir); böylece prompt injection becerileri değiştiremez ya da sayaçları atlatamaz. Model kurs başına `src/dokuders/config.py` içindeki `ALLOWED_LLMS` listesinden seçilir; yansıtıcı `REFLECTOR_LLM_MODEL` kullanır.

## Veri modeli

PostgreSQL üç tür veri tutar.

**Tablolar** (`src/dokuders/db/schema.sql`):

| Tablo | İçerik |
| --- | --- |
| `sources` | Kayıtlı doküman kaynakları: `slug`, `name`, `docs_url`, `toc_format` (`llms_txt`, `sphinx`, `html`) |
| `learners` | Tek sahip satırı |
| `courses` | Hedef, seviye, kaynak, LLM ve embedding modeli, thread kimliği, kapsam raporu, brief, ertelenen konular, durum, `is_showcase`, isteğe bağlı rota aşaması |
| `modules` | Sıralı modüller ve onaydan sonra indirilen sayfa URL'leri |
| `lessons` | Sıralı ders planları, üretilen bloklar (Pydantic ile doğrulanan JSON), uyarlama notu, durum |
| `glossary` | Kurs terimleri ve açıklamaları |
| `progress` | Ders başına ilerleme |
| `quiz_attempts`, `exercise_submissions` | Quiz seçimleri ve sonuçları; alıştırma cevapları ve kod tahminleri, hüküm ve geri bildirim |
| `learning_paths` | Onaylanmış öğrenme rotaları ve aşamaları |
| `learning_events` | Yalnız eklenen olay günlüğü (aşağıda) |
| `langchain_pg_collection`, `langchain_pg_embedding` | pgvector collection'ları ve parçalar |

**Olay günlüğü.** `learning_events` yalnız eklenir: repository'de bu tablo için UPDATE ya da DELETE yoktur ve olaylar kurs silinse de kalır (`ON DELETE SET NULL`). Türler arasında `course_requested`, `grilling_answer`, `quiz_attempt`, `code_prediction`, `exercise_feedback`, `chat_question`, `lesson_completed`, `learner_correction`, `background_imported` ve `curriculum_decision` var.

**LangGraph Store ve checkpoint'ler.** Öğrenen modeli (kavram hakimiyeti ve gözlemler) olay günlüğünden türetilir ve LangGraph `PostgresStore`'da `("learner", "<id>")` ad alanında `"model"` anahtarıyla saklanır. Öğretme notları `("learner", "<id>", "memories")` altındadır. Grilling, tasarım ve sohbet thread'leri `PostgresSaver` ile saklanır; yarıda kalan bir görüşme yeniden başlatmadan sonra sürer.

## Güvenlik ilkeleri

**LLM önerir, kod karar verir.** Model içerik önerir; deterministik kod, bir şey kaydedilmeden ya da gösterilmeden önce onu doğrular.

- **Kanıt doğrulaması.** `finish_grilling`, aynı çalışmada dönen bir içindekiler kaydıyla eşleşmeyen kapsam maddelerini reddeder. `report_scope` yalnız gerçekten görülen sayfa ve başlıkları kabul eder. Her ders bloğu aynı çalışmadaki bir aramadan dönmüş bir parçaya dayanmalı; kodun anlamlı satırlarının en az %80'i o parçada birebir geçmeli; quiz, kod ve alıştırma kavramları sözlükte olmalı. Yansıtıcı gözlemleri gerçek olay kimliklerine dayanmalı.
- **Kapsam muhasebesi.** `submit_curriculum`, kapsam raporundaki her konunun ya bir modülde ya da gerekçesiyle ertelenenler listesinde olmasını ister ve en çok 5 modül × 4 ders sınırını uygular.
- **İpucu modu sunucuda.** Sohbet modunu model değil sunucu belirler: alıştırma gönderilene kadar `ipucu`, sonra `normal`. Bir middleware her model çağrısına ipucu becerisini ekler. Sohbet rubriği hiç görmez.
- **Quiz cevapları sunucuda kalır.** Öğrenen cevap vermeden tarayıcıya doğru şık, rubrik ya da kod açıklaması gitmez; seçimi sunucu denetler.
- **SSRF koruması.** `mcp_server/fetch.py` yalnız 80 ve 443 portlarında `http`/`https` kabul eder, host'un bütün adreslerini çözer ve genel olmayanları (özel ağ, loopback, link-local, metadata) reddeder, her yönlendirme adımını yeniden denetler, onaylanan IP'ye bağlanır ve boyutu (5 MiB), yönlendirme sayısını (5) ve süreyi (30 sn) sınırlar.
- **Safe markdown.** Model ve öğrenen metni ham HTML kapalı ve uzak görseller yüklenmeden çizilir (`web/ui.py` içindeki `safe_markdown`).
- **Kurulum şifresi.** `OWNER_KEY` en az 32 karakter ve en az 12 farklı karakter içermiyorsa uygulama açılmaz. Karşılaştırma sabit zamanlıdır; yanlış denemeler 0,5 sn gecikir ve dakika başına sınırlanır (429), doğru anahtar ise çalışmaya devam eder. Anahtar yalnız sunucu tarafındaki arayüz durumunda tutulur ve 30 dakika işlem olmayınca bırakılır.
- **Vitrin.** Salt okunur; model çağrısı ve yazma yok. Quizler tıklanmaz, çözümlü örnek olarak (doğru şık ve açıklamalar) gösterilir. Dakika başına bütçe: 600 okuma.
- **Üretim sıkılaştırması.** `DOKUDERS_SECURE_COOKIE=1`, `/docs`, `/redoc` ve `/openapi.json` rotalarını kapatır. Uygulama istemci IP'si loglamaz; sayfalar ve API yanıtları Content Security Policy ve diğer güvenlik başlıklarını taşır. Web ve MCP konteynerleri root olmayan kullanıcıyla, Linux yetkileri olmadan çalışır.

## Bilinen sınırlar

Arka plan işleri, hız sınırı sayaçları ve yansıtma kuyruğu tek süreçte yaşar (kodda `shortcut:` ile işaretli); birden çok worker için ortak depo gerekir. 4096 boyutlu embedding'ler pgvector indeks sınırını aştığı için arama tam taramadır (kurs başına derlemde yeterli). Bir anlatım cümlesinin kaynağını doğru özetlediğini kod denetleyemez.
