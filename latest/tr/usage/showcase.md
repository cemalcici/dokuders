# Vitrin

🇬🇧 [English](https://dokuders.cemalcici.com/latest/usage/showcase/)

Vitrin (**Örnek kurslar**, `/vitrin`) ziyaretçilerin kurslarını okuyabildiği tek yerdir. Kurulumda yayımlanan kursları listeler. Herkes giriş yapmadan açabilir.

## Kurs yayımlama

1. Giriş yap ve kurs sayfasını aç.
2. **Vitrine ekle**'ye tıkla. Onay penceresi başlığın, hedefin ve hazır derslerin herkese açık olacağını söyler.
3. Onayla.

Yayından kaldırmak için **Vitrinden çıkar**'a tıkla. Onay penceresi olmadan hemen geçerli olur.

## Ziyaretçiler ne görür

- Kursun başlığı, hedefi, modül ve ders başlıkları, sözlüğü ve sonraki adımları (ertelenen konular).
- Hazır dersler, salt okunur.
- Quizler çözümlü örnek olarak: doğru şık işaretli, her şıkkın açıklaması açık. Quizler tıklanmaz; vitrinde etkileşim yok ve hiçbir şey kaydedilmez.

Ziyaretçiler kod açıklamalarını, alıştırma cevaplarını, rubrikleri, uyarlama notlarını, profilini ya da öğrenme rotalarını görmez. Vitrin hiçbir zaman model çağırmaz; ziyaretçiler OpenRouter kredini harcayamaz.

## Sınırlar

Vitrin okumaları uygulama sürecinde dakikada 600'lük ortak bir bütçeyi paylaşır. Bütçeyi aşan istek `429` alır.

## Vitrin API'si

Aynı veri API önekinin altında JSON olarak da sunulur (yerelde boş, `docker-compose.prod.yml` ile `/dokuders/_api`):

| Yöntem ve yol | Sonuç |
| --- | --- |
| `GET /showcase` | Yayımlanan kurslar |
| `GET /showcase/{course_id}` | Hedef, modül ve ders başlıkları, sözlük, ertelenen konular |
| `GET /showcase/{course_id}/lessons/{lesson_id}` | Hazır bir ders; quizlerde `correct_option` ve şık açıklamaları var, kod açıklaması ve rubrik çıkarılmış |

Blok ve şık indeksleri 0'dan başlar.
