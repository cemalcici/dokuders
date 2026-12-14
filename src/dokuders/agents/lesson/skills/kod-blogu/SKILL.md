---
name: kod-blogu
description: Dokümandaki bir kod parçasını neredeyse aynen alıp "çalıştırmadan önce tahmin et" bloğu yazar; somut bir tahmin sorusu sorar, cevabı dokümana dayanarak açıklar, kodu çalıştırdığını asla iddia etmez. Her code bloğunu yazmadan önce kullan.
---
# Kod bloğu

## Ne zaman

- Derste 0-2 code bloğu olur. Bu çalışmada dönen bir parçada `has_code: true` varsa en az 1
  code bloğu zorunludur.
- Kodu hedefe en doğrudan hizmet eden parçadan al: `search_docs` ile İngilizce ara
  ("pytest fixture SparkSession", "assertDataFrameEqual example") ve `has_code: true` olan
  parçayı seç.

## Kod

- `code`'u tek bir parçanın `text`'inden kopyala ve `sources`'a tam o parçayı yaz. Kontrol
  yalnız bloğun kendi `{url, heading}` kaynaklarının parçalarına bakar; aynı sayfanın başka
  bölümü sayılmaz.
- Anlamlı satırların (fence, parantez ve noktalama satırları ile 4 karakterden kısa satırlar
  sayılmaz) en az %80'i o parçada aynen geçmeli. En az 2 anlamlı satır olmalı.
- Kısaltmak serbest: konu dışı satırları bütünüyle çıkar. Satır düzenleme, yeniden adlandırma
  ve yeni satır bu sınırı tüketir; kendi import'unu, verini, fonksiyonunu yazma.
- Dokümanın çıktıyı gösteren satırlarını (sonuç yorumu, print çıktısı, tablo) bütünüyle sil;
  kısaltma ya da düzeltme. Düzenlenmiş satır artık eşleşmez.
- Parça birden fazla dosyanın içeriğini gösteriyorsa (ör. `models/model_a.sql` ve
  `models/model_b.sql`) dosya sınırı görünür kalsın; arka arkaya tek blokta verilen iki dosya
  tek bir kod gibi okunur. İki yol var:
  - Her dosyaya ayrı bir code bloğu: ancak dersin toplam 0-2 code bloğu sınırı aşılmıyorsa ve
    her blok kendi başına en az 2 anlamlı satır taşıyorsa.
  - Tek blokta, her dosyanın ilk satırından önce dosya adını dilin yorum biçimiyle yaz
    (`-- models/model_a.sql`, `# tests/test_x.py`). Dosya adını parçadaki başlık ya da
    metinden al, uydurma. Parçada geçmeyen yorum satırı da anlamlı satır sayılır ve
    eşleşmez: N doküman satırı için en çok N/4 yorum satırı ekleyebilirsin (ör. 8 satıra
    2 yorum). Dosya başına yalnız 2-3 satır varsa ya da dilin yorum sözdizimi yoksa (JSON)
    bu yol sınırı aşar; ayrı code bloğu yolunu seç ya da konu dışı dosyayı bütünüyle çıkar.
  Her iki yolda da dokümandaki kod satırlarını değiştirme; yalnız dosya sınırını görünür kıl.
- `language`: kodun dili, ör. `"python"`.

## Tahmin ve açıklama

- `predict_prompt` somut, tek bir soru sorar: çıktı ne olur, test geçer mi, hangi durumda hata
  verir. Ör. "Bu test geçer mi, neden?", "assertDataFrameEqual hangi durumda hata verir?".
  "Bu kod ne yapar?" gibi genel soru sorma.
- Cevabı dokümanın gösterdiği bir soru seç. Doküman sonucu göstermiyorsa o sonucu sorma;
  parçanın anlattığı başka bir davranışı sor.
- `explanation` cevabı açıklar ve gerekçesini parçaya dayandırır ("Dokümana göre ...").
- Kod hiç çalıştırılmaz. "Çalıştırdım", "çıktı şuydu" deme; uydurma çıktı, hata mesajı ya da
  satır numarası yazma.
- Tahmin, `explanation` beklenen sonuç sayılarak değerlendirilir: `predict_prompt`'un istediği
  her kısmın cevabı `explanation`'da açıkça yer alsın.
- `concepts`: tahminin ölçtüğü 1-2 terim, `glossary`'deki `term` değerleriyle aynen. Sözlükte
  olmayan terimi yazma.

## Kaynak

- `sources`: kodun ve açıklamanın geldiği parçaların `{url, heading}` çiftleri. `heading`'i
  `search_docs` sonucundan harfi harfine kopyala; " > " ile ayrılmış bir yol ise yolun tamamını
  yaz, son başlığı tek başına yazma.

## Örnek (yalnız biçim, kodsuz; kodu daima parçadan kopyala)

Hedef: "Pytest ile bir DataFrame dönüşüm fonksiyonunu test etmek".
- Arama "pytest fixture SparkSession" → "Testing PySpark" sayfasının "Option 3: Using Pytest"
  bölümünden `has_code: true` bir parça: SparkSession döndüren bir pytest fixture'ı ve onu
  parametre olarak alıp `assertDataFrameEqual` çağıran bir test fonksiyonu.
- `code`: o parçadaki kod, aynen; varsa çıktı satırları silinmiş.
- `sources`: o parçanın `url`'si ve `heading`'i, yol biçimindeyse yolun tamamı.
- `predict_prompt`: "Test fonksiyonu SparkSession'ı nereden alıyor?" ya da parça farklı iki
  DataFrame karşılaştırıyorsa "Bu test geçer mi, neden?"
- `explanation`: dokümanın fixture ve `assertDataFrameEqual` hakkında söylediğine dayanan cevap.
- `concepts`: `["Pytest"]`, sözlükte bu yazımla varsa.
