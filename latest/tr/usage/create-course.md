# Kurs oluşturma

🇬🇧 [English](https://dokuders.cemalcici.com/latest/usage/create-course/)

`/giris` adresinde `OWNER_KEY` ile giriş yap, sonra **Yeni kurs** sayfasını (`/yeni-kurs`) aç.

## 1. Ne istediğini anlat

- **Ne oluşturalım?**: **Tek kurs** (tek doküman kaynağı, tek konu) ya da **Öğrenme rotası** (birden çok araç ya da geniş bir hedef).
- **Ne öğrenmek istiyorsun?**: hedefini kendi cümlelerinle yaz, ör. "PySpark ile birim testi yazmayı öğrenmek istiyorum".
- **Doküman kaynağı**: isteğe bağlı. **Otomatik seç**'te bırakırsan ajan kayıtlı bir kaynak seçer.
- **Model**: bu kursun OpenRouter modeli (bkz. [Yapılandırma](configuration.md#model-secimi)).

İstersen özgeçmişini yapıştırıp **Metinden beyanları çıkar**'a ya da PDF yükleyip (en çok 2 MB ve 20 sayfa) **PDF’den beyanları çıkar**'a tıkla. Yalnız yapısal bir özet (roller, beceriler, araçlar) saklanır ve doğrulanmış bilgi değil beyan sayılır: görüşmeyi kısaltabilir ama hakimiyeti hiçbir zaman artırmaz.

## 2. Grilling

Kurs ajanı en çok 5 soru sorar. Her sorunun 2-4 seçeneği ve tek satırlık gerekçesiyle önerilen bir cevabı vardır. Öneriyi, başka bir seçeneği seç ya da kendi cevabını yaz. Ajan soru sorarken dokümanın içindekilerini okur; kapsam soruları gerçekten var olan sayfalara dayanır. Sayfayı yenilersen görüşme kaldığı yerden sürer.

## 3. Kapsam raporu ve müfredat

Görüşme bitince tasarım ajanı iki uzmanı çalıştırır:

- **Kapsam raporu**: dokümanın kapsadığı konular, her biri gördüğü sayfa ve başlıklarla; kapsamadığı konular ("dokümanda yok") ve nelere bakıldığı. Onaydan önce yalnız içindekiler ve sayfa başlıkları okunur; hiçbir şey saklanmaz ya da embed edilmez.
- **Müfredat**: en çok 5 modül × 4 ders, bir sözlük ve "sonraki adım" listesi. Kapsam raporundaki her konu ya bir modülde ya gerekçesiyle sonraki adımlardadır.

**Onayla**'ya ya da **Değişiklik iste**'ye tıkla ve neyin değişmesi gerektiğini yaz. Bir tasarım çalışması en çok üç öneri sunar.

## 4. Dersler

Onaydan sonra onaylı modüllerin sayfaları indirilip embed edilir ve ilk ders arka planda yazılır. **Kursa git** kurs sayfasını açar: kapsam, dersler, sözlük ve sonraki adımlar. Bir dersi tamamladığında ve alıştırması değerlendirildiğinde sonraki ders kendiliğinden yazılır. İstediğin dersi açıp **Dersi hazırla**'ya da tıklayabilirsin; üretim başarısız olursa yeniden tıkla.

Bir derste şunlar vardır:

- Doküman sayfalarına bağlantılı **anlatım** blokları.
- **Quiz** soruları. Gerekçe seçimden sonra görünür; doğru şık yalnız doğru cevap verince açıklanır.
- **Çıktıyı tahmin et** kod blokları: tahminini yaz, sonra açıklama açılır. Değerlendirici tahminini açıklamayla karşılaştırıp doğru, kısmen ya da yanlış olduğunu geri bildirimle söyler. Değerlendirme başarısız olursa yeniden dene. Kod hiçbir zaman çalıştırılmaz.
- Açık uçlu bir **alıştırma**. Değerlendirici onu bir rubriğe göre (doğru, kısmen, yanlış) geri bildirimle değerlendirir. Değerlendirme başarısız olursa yeniden dene; cevabın kayıtlı kalır.

Bütün quizler doğru cevaplanıp alıştırma gönderilince ders tamamlanır. Kod tahminleri dersin tamamlanmasını etkilemez. Sayfanın altındaki **Önceki ders** ve **Sonraki ders** seni komşu derslere götürür; modül sınırında da çalışır.

## 5. Ders sohbeti

Her dersin bir sohbeti (**Ders sohbeti**) vardır. Cevaplar kurs sayfalarından, kaynak bağlantılarıyla gelir. Alıştırmayı gönderene kadar sohbet ipucu modundadır: yol gösterir ama çözümü vermez. Bunu prompt değil sunucu uygular.

## 6. Profilin

**Seni nasıl tanıyorum** (`/profil`) quiz cevaplarından, kod tahminlerinden ve alıştırma cevaplarından hesaplanan kavram hakimiyetini ve yansıtıcının gözlemlerini, her birini dayandığı cevaplara bağlı olarak gösterir. Bir gözlemi düzelt ya da kaldır; kaldırılan gözlem kaldırılmış kalır. Sonraki ders bu profili okur ve neyi uyarladığını bir uyarlama notuna yazar.

## 7. Öğrenme rotaları

"dbt'yi biliyorum; dbt'yi Spark üzerinde çalıştırmak istiyorum" gibi hedefler için **Öğrenme rotası**'nı seç. Rota ajanı en çok 3 soru sorar ve 2-6 aşama önerir; her aşama, sırasının gerekçesiyle birlikte normal, tek kaynaklı bir kurstur. Tamamladığın bir kursun ya da quiz ve alıştırma sonuçlarının bildiğini gösterdiği aşamalar, bu kanıt gerekçe gösterilerek atlanır; yalnız beyan bir aşamayı atlatmaz. Rotayı onayla, sonra her aşamayı **Başlat** ile başlat. Rotaların **Rotalarım** (`/rota`) altında listelenir.

## Yayımlama

Bir kursu paylaşmak için [Vitrin](showcase.md) sayfasına bak.

## Silme

**Kurslarım**'da ya da kurs sayfasında **Sil**'e tıkla ve onayla. Kursun dersleri, ilerlemesi ve sohbetleri kalıcı olarak silinir. Soru ve cevaplarını içeren öğrenme günlüğün ile profilin kalır. Vitrindeki kursu önce vitrinden çıkar; kursta süren bir iş ya da hazırlanan bir sohbet cevabı varsa bitmesini bekle. Kurs bir rotadan açıldıysa aşaması **Kurs silindi** olarak görünür; **Yeniden oluştur** sıfırdan yeni bir kurs açar.

Rotalar da **Rotalarım**'dan ya da rota sayfasından silinir. Rotadan açılan kurslar silinmez, bağımsız kurs olarak kalır.
