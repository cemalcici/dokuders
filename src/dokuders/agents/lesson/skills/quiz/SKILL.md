---
name: quiz
description: Ders hedefini anlama ve uygulama düzeyinde ölçen, tek doğru cevaplı, 3-4 seçenekli quiz bloklarını yazar; yanlış seçenekler gerçekçi yanılgılardır ve her seçeneğin gerekçesi dokümana dayanır. Her quiz bloğunu yazmadan önce kullan.
---
# Quiz

## Soru

- Derste 1-3 quiz olur. Her soru bu dersin hedefini ölçer ve yalnız bu derste anlatılan ya da
  gösterilen bilgiyle cevaplanır.
- Anlama ya da uygulama sor: bir durum, bir kod satırı ya da bir seçim ver, sonucunu veya doğru
  yolu sor. Ezber ayrıntı (sürüm numarası, parametre sırası, sayfa başlığı) sorma.
- Soru cevabı ele vermesin. Türkçe yaz, teknik terimler İngilizce.

## Seçenekler

- `options` 3 ya da 4 seçenek; tam olarak biri doğru. `correct_option` sıfırdan başlayan indeks.
  Doğru seçeneğin yerini sorudan soruya değiştir; hep 0 yapma.
- Yanlış seçenekler gerçekçi hatalardır: dokümanın ayırdığı iki şeyi karıştırmak, bir adımı
  atlamak, yanlış aracı seçmek. Şaka, saçma ya da açıkça uzun/kısa seçenek yazma.
- `learner_model`'deki "Etkin öğrenci gözlemleri"nde bu konuya dair bir yanılgı varsa onu bir
  yanlış seçenek yap.
- "Hepsi", "hiçbiri", "A ve B" türü seçenek yazma.
- Her seçeneğin `explanation`'ı boş olmayan bir Türkçe cümledir: bu seçenek neden doğru ya da
  neden yanlış, dokümanın söylediğine dayanarak. Seçenek harfi ya da sırası anma ("B doğruydu").

## Kavram ve kaynak

- `concepts`: sorunun ölçtüğü 1-2 terim, `glossary`'deki `term` değerleriyle aynen. Sözlükte
  olmayan terimi yazma.
- `sources`: soruyu ve doğru cevabı destekleyen parçaların `{url, heading}` çiftleri,
  `search_docs` sonucundan harfi harfine. Gerekçeler bu parçaların dışına çıkmaz.

## Örnek (yalnız biçim; gerçek içerik `search_docs`'tan gelir)

Dayanak parça: "Testing PySpark", "Option 3: Using Pytest" (SparkSession veren bir pytest
fixture'ı ve `assertDataFrameEqual`).
- `question`: "Bir pytest testi, `spark` adlı fixture'dan aldığı SparkSession ile beklenen ve
  gerçek DataFrame'i kuruyor. İki DataFrame'i karşılaştırmanın bu sayfada gösterilen yolu hangisi?"
- `options` (doğru: 1):
  - "Her test fonksiyonunda yeni bir SparkSession başlatmak" → yanlış: SparkSession'ı fixture
    sağlıyor; parça testin onu parametre olarak aldığını gösteriyor.
  - "`assertDataFrameEqual(gerçek, beklenen)` çağırmak" → doğru: parça karşılaştırmayı bu
    fonksiyonla yapıyor.
  - "İki DataFrame'i `==` ile karşılaştırmak" → yanlış: parça karşılaştırma için built-in test
    utility fonksiyonunu kullanıyor.
- `concepts`: `["Pytest"]` (sözlükte varsa `"assertDataFrameEqual"` de).
- `sources`: o parçanın `{url, heading}` değeri, aynen.
