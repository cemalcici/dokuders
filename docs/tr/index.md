# dokuders

🇬🇧 [English](../)

dokuders resmi teknik dokümantasyonu kişiye özel bir kursa dönüştürür. dbt, Apache Spark, PySpark, Apache Airflow, GitHub Actions, Apache Kafka, LangChain, LangGraph, Deep Agents, FastAPI, FastMCP ve Jinja dokümanlarını okur, dokümanda neyin olup neyin olmadığını gösterir, onayına bir müfredat sunar ve kaynağa bağlı dersler yazar. Nasıl öğrendiğini öğrenir ve sonraki dersi buna göre uyarlar.

**Kendi sunucunda çalıştırdığın (self-hosted), tek kullanıcılı** bir uygulamadır: kendi bilgisayarına ya da sunucuna kurarsın, bir kurulum şifresiyle (`OWNER_KEY`) korursun ve model çağrılarını kendi OpenRouter anahtarınla (`OPENROUTER_API_KEY`) ödersin. Yayımladığın kursları herkes salt okunur vitrinde okuyabilir.

> **Not**
>
> Arayüz ve üretilen kurslar şimdilik Türkçe. Kaynak dokümantasyon İngilizce kalır.

## Akış

1. **Grilling**: her birinin önerilen cevabı olan en çok 5 soru.
2. **Kapsam raporu**: dokümanda ne var, ne yok; kanıtıyla.
3. **Müfredat**: en çok 5 modül × 4 ders; her konu ya derste ya "sonraki adım"da.
4. **Onay**: onaylarsın ya da değişiklik istersin.
5. **Dersler**: kaynağa bağlı anlatım, quiz, "çıktıyı tahmin et" kod bloğu ve alıştırma.
6. **Değerlendirici**: alıştırmalara rubriğe dayalı, kod tahminlerine beklenen sonuca dayalı geri bildirim.
7. **Ders sohbeti**: kurs sayfalarından cevap; alıştırma açıkken ipucu modu.
8. **Öğrenen profil**: düzeltebildiğin, kanıta dayalı gözlemler; sonraki ders uyarlanır.
9. **Öğrenme rotası**: birden çok aracı kapsayan hedefler tek kaynaklı aşamalara bölünür.

## Nereden devam etmeli

**Kullanım**

- [Yerel kurulum](usage/install-local.md)
- [Sunucuya kurulum (VDS)](usage/install-vds.md)
- [Güvenli kurulum](usage/secure-install.md)
- [Yapılandırma](usage/configuration.md)
- [Kurs oluşturma](usage/create-course.md)
- [Doküman kaynakları](usage/sources.md)
- [Vitrin](usage/showcase.md)

**Geliştirme**

- [Mimari](development/architecture.md)
- [Yerel geliştirme](development/local-dev.md)
- [Test ve CI](development/testing-ci.md)
- [Beceriler](development/skills.md)
- [Değerlendirme (evals)](development/evals.md)
- [Sürümleme](development/releasing.md)

Kaynak kod: <https://github.com/cemalcici/dokuders> (MIT lisansı).
