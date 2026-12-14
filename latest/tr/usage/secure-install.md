# Güvenli kurulum

🇬🇧 [English](https://dokuders.cemalcici.com/latest/usage/secure-install/)

dokuders sunucunu internete açmadan önce bu listeyi kontrol et. Kurulum adımları [Sunucuya kurulum](install-vds.md) sayfasında.

## Kontrol listesi

1. **Yalnız HTTPS ile sun.** Düz HTTP'de kurulum şifresi şifrelenmeden gider. `DOKUDERS_API_URL` değerini (üretim compose dosyasında `DOKUDERS_PUBLIC_URL`) `https://` adresin yap.
2. **Yalnız gereken portları aç.** Sunucunun güvenlik duvarında SSH, 80 ve 443'e izin ver. Docker, yayımlanan portlarda güvenlik duvarı kurallarını aşabilir; bu yüzden `docker-compose.yml` içindeki `127.0.0.1:` önekini koru.
3. **Güçlü sırlar üret.** `OWNER_KEY` ve `POSTGRES_PASSWORD` değerlerini `openssl rand -hex 32` ile ayrı ayrı oluştur. `.env` dosyasını Git'e ekleme ve yalnız sen okuyabil: `chmod 600 .env`.
4. **`DOKUDERS_SECURE_COOKIE=1` yap.** Herkese açık API belgelerini kapatır. `docker-compose.prod.yml` bunu zaten yapar.
5. **OpenRouter anahtarını sınırla.** OpenRouter'da anahtara kredi sınırı koy; anahtar sızarsa maliyeti sınırlı kalır.
6. **Önüne hız sınırı koy.** dokuders istekleri ziyaretçi başına değil, bütün kurulum için sayar. Cloudflare kullanıyorsan dokuders yolun için bir hız sınırı kuralı ekle.
7. **Her güncellemeden önce yedek al.** [İşletim](install-vds.md#isletim) bölümüne bak.

## Güncel tut

Yeni sürümü çek, sonra güncel taban imajlarla yeniden derle:

```sh
docker compose build --pull --no-cache
docker compose pull postgres
docker compose up -d web
```

PostgreSQL imajı 17 sürümünde ve Debian 12'de (bookworm) kalır. Yedek alıp geri yüklemeden ikisini de değiştirme: farklı bir Debian sürümü metin sıralamasını değiştirip indeksleri bozabilir.

## Hazır gelen korumalar

- Kursların, profilin ve bütün model çağrıları kurulum şifresi ister. Ziyaretçi yalnız ana sayfayı, giriş, durum ve vitrin sayfalarını kullanabilir.
- Sayfalar ve API yanıtları Content Security Policy, `X-Content-Type-Options` ve `Referrer-Policy` taşır. Başka siteler dokuders'i çerçeve içinde gösteremez.
- Adresin `https://` ise yanıtlar HSTS de taşır. Tarayıcı o alan adında bir yıl boyunca düz HTTP'yi reddeder; **aynı alan adındaki başka uygulamalar da buna dahildir**.
- Web ve MCP konteynerleri root olmadan çalışır. Üç konteyner de gereksiz Linux yetkilerini bırakır; MCP ve PostgreSQL'in kök dosya sistemi salt okunurdur.
- Bir dakikada 20 yanlış şifreden sonraki yanlış denemeler `429` alır. Doğru şifre çalışmaya devam eder.

Proxy'n ya da CDN'in sayfalara betik ekliyorsa Content Security Policy bunları engeller. Bu özelliği dokuders için kapat.

## Güvenlik açığı bildir

[Güvenlik politikasını](https://github.com/cemalcici/dokuders/blob/main/SECURITY.md) izle.
