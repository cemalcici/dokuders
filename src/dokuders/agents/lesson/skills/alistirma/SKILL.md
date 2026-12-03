---
name: alistirma
description: Ders hedefini uygulatan, 5-10 dakikalık, metin ya da kısa kodla cevaplanan tek açık uçlu alıştırmayı ve değerlendiriciye özel 2-4 maddelik kaynaklı rubriği yazar; rubrik öğrenciye sızmaz. Exercise bloğunu yazmadan önce kullan.
---
# Alıştırma

## Görev

- Derste tam 1 exercise olur; genelde son bloktur.
- `prompt` küçük, açık uçlu bir iştir: hedefi yeni bir durumda uygulatır, 5-10 dakikada
  biter. Cevap metin ya da kısa bir kod parçasıdır (~15 satır).
- Uygulama kodu çalıştırmaz: görev ortam kurmayı, çalıştırmayı ya da çıktı yapıştırmayı
  gerektirmesin.
- Dersteki kodu kopyalayıp yalnız adları veya sabit değerleri değiştirerek görev bitmesin.
  Öğrenilen adımları farklı biçimde birleştirmeyi ya da yeni bir karar vermeyi gerektir.
  Örneğin ders kodu 'a' ve 'b' içeren satırları sayıyorsa yalnız 'a' içerenleri saydırma.
- Yalnız dersin kaynaklarının gösterdiği araç ve yolları gerektir. Dokümanda olmayan bir şeyi
  (başka kütüphane, CI, mock) isteme.
- Ne teslim edileceğini açık yaz ("bir test fonksiyonu yaz ve bir cümleyle açıkla"), ama
  çözümü verme.

## Rubrik

- `rubric` iyi bir cevabın içermesi gerekenlerdir: 2-4 kısa Türkçe madde, her biri "- " ile
  ayrı satırda. Her madde kaynak parçalardan doğrulanabilir ve cevapta gözlenebilir olur.
- `prompt` içinde ayrı ayrı istenen her teslim için bir rubrik maddesi yaz. Kodla birlikte
  bir cümlelik açıklama isteniyorsa açıklamayı kendi maddesinde değerlendir.
- Üslup, uzunluk ya da "temiz kod" maddesi yazma; dokümanın dışından ölçüt ekleme.
- Rubrik öğrenciye hiç gösterilmez; F10 değerlendiricisi kullanır. `prompt` rubriği sızdırmaz:
  maddeleri kontrol listesi, ipucu ya da "şunları içersin" listesi olarak yazma.

## Kavram ve kaynak

- `concepts`: alıştırmanın ölçtüğü 1-3 terim, `glossary`'deki `term` değerleriyle aynen.
- `sources`: görevi ve her rubrik maddesini destekleyen parçaların `{url, heading}` çiftleri,
  `search_docs` sonucundan harfi harfine.

## Örnek (yalnız biçim; gerçek içerik `search_docs`'tan gelir)

Hedef: "Pytest ile bir DataFrame dönüşüm fonksiyonunu test etmek". Dayanak parçalar: "Testing
PySpark", "Option 3: Using Pytest" ve "Putting It All Together!".
- `prompt`: "Dersin dönüşüm fonksiyonunu, normal girdinin yanı sıra boş bir DataFrame ile
  sınamak için bir pytest testi yaz. Boş girdi için nasıl bir sonuç beklediğini bir cümleyle
  açıkla." (Bu görevi, boş girdi davranışı kaynaktan çıkarılabiliyorsa kullan.)
- `rubric`:
  - "- SparkSession'ı bir pytest fixture'ından alır ve teste parametre olarak geçirir."
  - "- Normal ve boş girdiler için beklenen DataFrame'leri kurar."
  - "- İki girdinin sonucunu da assertDataFrameEqual ile karşılaştırır."
  - "- Boş girdi için beklediği sonucu bir cümleyle açıklar."
- `concepts`: `["Pytest", "SparkSession"]`, sözlükte bu yazımla varsa.
- `sources`: tüm maddeleri destekleyen parçaların `{url, heading}` değerleri, aynen.
