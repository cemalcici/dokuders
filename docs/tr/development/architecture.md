# Mimari

🇬🇧 [English](https://dokuders.cemalcici.com/latest/development/architecture/)

Özet depoda: [ARCHITECTURE.tr.md](https://github.com/cemalcici/dokuders/blob/main/ARCHITECTURE.tr.md) (servisler, ajanlar, veri modeli, güvenlik ilkeleri ve bir diyagram). Bu sayfa kodu okurken ya da değiştirirken gereken ayrıntıları ekler.

## Kod haritası

| Yol (`src/dokuders/`) | İçerik |
| --- | --- |
| `web/` | Reflex sayfaları ve state (`app.py` rotaları kaydeder ve FastAPI'yi bağlar) |
| `api/` | FastAPI router'ları ve servisleri: kurslar, dersler, rotalar, profil, vitrin, sahip erişimi |
| `agents/` | Her ajan için bir paket, her biri kendi `SKILL.md` dosyalarıyla |
| `mcp_server/` | MCP sunucusu, SSRF güvenli indirici, `llms.txt`, Sphinx ve HTML adapter'ları, HTML'den Markdown'a dönüşüm |
| `rag/` | Parçalama, MCP üzerinden yükleme, pgvector deposu, arama |
| `db/` | `schema.sql` ve repository (bütün SQL) |
| `lessons/schemas.py` | Brief, kapsam raporu, müfredat, ders blokları ve geri bildirim için Pydantic modelleri |
| `memory.py` | Öğrenen modeli, Store ve checkpointer kurulumu, olayların yeniden oynatılması |
| `teaching_notes.py` | Store'da tutulan öğretme notları |
| `observability.py` | İsteğe bağlı Phoenix izleme |
| `evals/` | Arama ve grilling değerlendirme betikleri |
| `config.py` | Modeller, eşikler ve varsayılanlar |

## Tek süreç, iki giriş kapısı

`web`, FastAPI uygulaması içine bağlanmış Reflex'i çalıştırır. Arayüz aynı servis fonksiyonlarını süreç içinde çağırır; HTTP istemcileri FastAPI rotalarını kullanır. Sahip erişimi tek yerde denetlenir (`api/learner.py`): HTTP istemcileri `X-Owner-Key` gönderir, arayüz anahtarı sunucu tarafındaki state'te tutar. Uzun işler (kurs tasarımı, sayfa yükleme, ders yazımı, değerlendirme, yansıtma) bu süreç içindeki arka plan işlerinde çalışır; arayüz yoklar ya da güncellemeleri WebSocket üzerinden alır.

## Kurs yaşam döngüsü

```mermaid
stateDiagram-v2
    [*] --> grilling: POST /courses
    grilling --> designing: finish_grilling (doğrulanmış brief)
    designing --> proposal: propose_curriculum (interrupt)
    proposal --> designing: reject + geri bildirim
    proposal --> ingesting: approve
    ingesting --> ready: sayfalar embed edildi, ilk ders yazıldı
    ready --> [*]
```

- Grilling ve tasarım, PostgreSQL checkpointer'lı LangGraph grafikleri olarak çalışır. `ask_learner` ve `propose_curriculum` `interrupt()` çağırır; cevap ya da karar ayrı bir istekle gelir ve grafik checkpoint'ten devam eder.
- Onay, kapsam raporunu ve müfredatı tek işlemde kaydeder. Yükleme her sayfayı MCP üzerinden indirir, parçalar ve embed eder; collection'da zaten olan sayfalar paylaşılır, yeniden deneme bitmiş sayfaları atlar.
- İlk ders yüklemeden sonra yazılır. Sonraki ders, önceki ders tamamlanıp değerlendirildikten ve yansıtması bittikten sonra ya da öğrenen isteyince yazılır. Her ders bloklarını Pydantic ile doğrulanan tek bir JSON belgesi olarak saklar; quiz denemeleri ile alıştırma ve kod tahmini gönderimleri bloklara indeksle bağlanır.

## Öğrenen modeli

1. Anlamlı her eylem `learning_events`'e bir satır ekler.
2. `refresh_learner_model` (`memory.py`) öğrenen modelinin tek yazarıdır. Yeni olayları sırayla yeniden oynatır: quiz, kod tahmini ve alıştırma sonuçları kavram hakimiyetini günceller; öğrenen düzeltmeleri uygulanır.
3. Bir ders tamamlanıp alıştırması değerlendirilince yansıtıcı son olayları okur ve gözlem değişiklikleri önerir; müfredat onaylandıktan sonra da çalışır. Her biri olay kimliği göstermelidir; göstermeyenleri kod reddeder.
4. Ders yazarı hakimiyeti, gözlemleri, önceki en çok iki dersin sonuçlarını ve uyarlama notlarını okur ve sonraki ders için bir `adaptation_note` kaydeder.

Model türetilmiş veri olduğu için yansıtıcı ya da hakimiyet formülü değişirse günlükten yeniden kurulabilir.

## Koddaki korumalar

| Kural | Yer |
| --- | --- |
| Grilling'de en çok 8 soru (güvenlik sınırı; asıl sınır beceride), rota aşamasında en çok 2 | `agents/course/tools.py` `ask_learner` |
| Brief kapsamı, çalışmada görülen içindekiler kayıtlarıyla eşleşmeli | `agents/course/tools.py` `finish_grilling` |
| Kapsam kanıtı görülen sayfa ve başlıklar olmalı; "dokümanda yok" hükmü için başlıkları sunucu arar | `agents/course/design.py` `report_scope` |
| Her kapsam konusu bir modülde ya da ertelenmiş; en çok 5 modül × 4 ders | `agents/course/design.py` `submit_curriculum`, `lessons/schemas.py` |
| Bir tasarım çalışmasında en çok üç öneri | `agents/course/design.py` |
| Ders blokları aranmış parçalara dayanır; kod satırlarının en az %80'i birebir; sözlük kavramları | `agents/lesson/tools.py` `submit_lesson` |
| Ders yazarında 60 adım sınırı, öğretme notu dışında salt okunur dosya sistemi | `agents/lesson/agent.py` |
| Hüküm rubrik işaretleriyle uyuşmalı | `agents/evaluator/agent.py` |
| İpucu modunu sunucu seçer | `agents/chat/agent.py`, `api/lessons.py` |
| Gözlemler olay kanıtı ister | `memory.py` |
| Rota: kayıtlı kaynaklar, görülen odak başlıkları, 2-6 aşama, en çok 3 soru | `agents/path/tools.py` |
| SSRF, boyut, yönlendirme ve süre sınırları | `mcp_server/fetch.py` |

Bunlardan birini gevşeten değişiklik bir test ve pull request'te açık bir gerekçe ister.
