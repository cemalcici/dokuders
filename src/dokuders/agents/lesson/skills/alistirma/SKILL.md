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
- Derste çözülmüş örneği ya da quiz'i tekrar ettirme; aynı fikri biraz farklı bir durumda iste.
- Yalnız dersin kaynaklarının gösterdiği araç ve yolları gerektir. Dokümanda olmayan bir şeyi
  (başka kütüphane, CI, mock) isteme.
- Ne teslim edileceğini açık yaz ("bir test fonksiyonu yaz ve bir cümleyle açıkla"), ama
  çözümü verme.

## Rubrik

- `rubric` iyi bir cevabın içermesi gerekenlerdir: 2-4 kısa Türkçe madde, her biri "- " ile
  ayrı satırda. Her madde kaynak parçalardan doğrulanabilir ve cevapta gözlenebilir olur.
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
- `prompt`: "Dersteki dönüşüm fonksiyonunu farklı bir girdi DataFrame'iyle test etmek
  istiyorsun. Bunun için bir pytest testi yaz ve SparkSession'ı testin nereden aldığını bir
  cümleyle açıkla." (Fonksiyon parçada hangisiyse ona göre yaz; parçada olmayan bir dönüşüm
  uydurma.)
- `rubric`:
  - "- SparkSession'ı bir pytest fixture'ından alır ve teste parametre olarak geçirir."
  - "- Girdi ve beklenen DataFrame'i testin içinde kurar."
  - "- Sonucu beklenenle assertDataFrameEqual ile karşılaştırır."
- `concepts`: `["Pytest", "SparkSession"]`, sözlükte bu yazımla varsa.
- `sources`: üç maddeyi de destekleyen parçaların `{url, heading}` değerleri, aynen.
