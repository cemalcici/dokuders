# dokuders

🇬🇧 [English](README.md)

[![CI](https://github.com/cemalcici/dokuders/actions/workflows/ci.yml/badge.svg)](https://github.com/cemalcici/dokuders/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

dokuders resmi teknik dokümantasyonu kişiye özel bir kursa dönüştürür. Ne öğrenmek istediğini söylersin; dokümanı (dbt, Apache Spark, PySpark, Apache Airflow, GitHub Actions, Apache Kafka, LangChain, LangGraph, Deep Agents, FastAPI, FastMCP, Jinja) okur, dokümanda neyin olup neyin olmadığını gösterir, onayına bir müfredat sunar ve kaynağa bağlı dersler yazar: quiz, "çıktıyı tahmin et" kod bloğu ve alıştırma. Nasıl öğrendiğini öğrenir ve sonraki dersi buna göre uyarlar.

Kendi sunucunda çalıştırdığın (self-hosted), tek kullanıcılı bir uygulamadır: kendi bilgisayarına ya da sunucuna kurarsın, bir kurulum şifresiyle korursun ve model çağrılarını kendi [OpenRouter](https://openrouter.ai) anahtarınla ödersin.

> Arayüz ve üretilen kurslar şimdilik Türkçe. Kaynak dokümantasyon İngilizce kalır.

Belgeler: **<https://dokuders.cemalcici.com>**

## Nasıl çalışır

1. **Grilling.** Kurs ajanı hedefini, seviyeni ve kapsamı anlamak için en çok 5 kısa soru sorar; her sorunun önerilen bir cevabı vardır.
2. **Kapsam raporu.** Dokümanda neyin olduğunu ve neyin olmadığını, sayfa ve başlıkları kanıt göstererek listeler.
3. **Müfredat.** En çok 5 modül × 4 ders. Kapsam raporundaki her konu ya bir derse ya "sonraki adım"a gider; hiçbir konu sessizce düşmez.
4. **Senin onayın.** Onaylarsın ya da değişiklik istersin (bir tasarım çalışmasında en çok üç öneri).
5. **Dersler.** Anlatım, quiz, "çıktıyı tahmin et" kod bloğu ve alıştırma; her biri bir doküman parçasına bağlı.
6. **Değerlendirici.** Alıştırma cevapları bir rubriğe, kod tahminleri beklenen sonuca göre değerlendirilir.
7. **Ders sohbeti.** Derse dair soru sorarsın; alıştırma açıkken sohbet yalnız ipucu verir.
8. **Öğrenen profil.** Olay günlüğü, kanıta dayalı gözlemler yazan yansıtıcı, bu gözlemleri düzeltebildiğin "Seni nasıl tanıyorum" paneli ve sonraki dersin uyarlanması.
9. **Öğrenme rotası.** Birden çok aracı kapsayan hedefler tek kaynaklı kurslardan oluşan bir rotaya bölünür; daha önce tamamladığın aşamalar atlanır.

Yayımladığın kurslar salt okunur **vitrinde** görünür: herkes okuyabilir, quizler çözümlü örnek olarak görünür, hiçbir şey kaydedilmez.

## Hızlı başlangıç (5 dakika)

Gerekenler: Docker ve Compose v2.24 ya da üzeri, bir OpenRouter API anahtarı.

```sh
git clone https://github.com/cemalcici/dokuders.git
cd dokuders
cp .env.example .env
```

`openssl rand -hex 32` ile bir kurulum şifresi üret ve `.env` dosyasında iki satırı doldur:

```sh
OWNER_KEY=<openssl rand -hex 32 çıktısı>
OPENROUTER_API_KEY=<OpenRouter anahtarın>
```

`OWNER_KEY` en az 32 karakter uzunluğunda olmalı ve en az 12 farklı karakter içermeli; yoksa uygulama açılmaz.

```sh
docker compose up -d --build
```

<http://localhost:3000/giris> adresini aç, `OWNER_KEY` ile giriş yap ve ilk kursunu oluştur. Bütün portlar `127.0.0.1`'e bağlıdır. Phoenix izleme yerelde <http://localhost:6006> adresinde çalışır.

Sunucu kurulumu, HTTPS ve bütün ayarlar [belgelerde](https://dokuders.cemalcici.com).

## Mimari

Dört Compose servisi: `web` (Reflex arayüzü ve FastAPI tek süreçte), `mcp` (MCP üzerinden doküman keşfi ve sayfa indirme), `postgres` (pgvector'lü PostgreSQL) ve isteğe bağlı `phoenix` (izleme). Ajanlar deepagents, LangGraph ve LangChain ile kurulur; modeller OpenRouter üzerinden çağrılır. Temel ilke: **"LLM önerir, kod karar verir"**.

Ayrıntılar: [ARCHITECTURE.tr.md](ARCHITECTURE.tr.md).

## Katkı

Katkılarını bekliyoruz. Geliştirme ortamı, testler ve commit kuralları [CONTRIBUTING.tr.md](CONTRIBUTING.tr.md) dosyasında.

## Lisans

[MIT](LICENSE). Yazı tipleri ve doküman alıntıları kendi lisanslarını korur: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
