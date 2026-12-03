# Vitrin

🇬🇧 [English](../../../usage/showcase/)

Vitrin (**Örnek kurslar**, `/vitrin`) bir kurulumun herkese açık tek parçasıdır. Sahibin yayımladığı kursları listeler. Herkes giriş yapmadan açabilir.

## Kurs yayımlama

1. Giriş yap ve kurs sayfasını aç.
2. **Vitrine ekle**'ye tıkla. Onay penceresi başlığın, hedefin ve hazır derslerin herkese açık olacağını söyler.
3. Onayla.

Yayından kaldırmak için **Vitrinden çıkar**'a tıkla. Onay penceresi olmadan hemen geçerli olur.

## Ziyaretçiler ne görür

- Kursun başlığı, hedefi, modül ve ders başlıkları, sözlüğü ve sonraki adımları (ertelenen konular).
- Hazır dersler, salt okunur.
- Quizler tıklanabilir: sunucu yalnız seçilen şıkkın doğru olup olmadığını söyler ve o şıkkın açıklamasını döndürür. Doğru şıkkı açıklamaz ve hiçbir şey kaydedilmez.

Ziyaretçiler alıştırma cevaplarını, rubrikleri, uyarlama notlarını, profilini ya da öğrenme rotalarını görmez. Vitrin hiçbir zaman model çağırmaz; ziyaretçiler OpenRouter kredini harcayamaz.

## Sınırlar

Vitrin istekleri uygulama sürecinde dakikalık bütçeleri paylaşır: 600 okuma ve 120 quiz denetimi. Bütçeyi aşan istek `429` alır.

## Vitrin API'si

Aynı veri API önekinin altında JSON olarak da sunulur (yerelde boş, `docker-compose.prod.yml` ile `/dokuders/_api`):

| Yöntem ve yol | Sonuç |
| --- | --- |
| `GET /showcase` | Yayımlanan kurslar |
| `GET /showcase/{course_id}` | Hedef, modül ve ders başlıkları, sözlük, ertelenen konular |
| `GET /showcase/{course_id}/lessons/{lesson_id}` | Cevapları çıkarılmış hazır bir ders |
| `POST /showcase/{course_id}/lessons/{lesson_id}/quiz` | `{"block_index": 1, "option": 0}` → seçilen şıkkın doğruluğu ve açıklaması |

Blok ve şık indeksleri 0'dan başlar.
