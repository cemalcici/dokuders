# Sunucuya kurulum (VDS)

🇬🇧 [English](https://dokuders.cemalcici.com/latest/usage/install-vds/)

dokuders Docker Compose bulunan her Linux sunucusunda çalışır. Burada iki kurulum anlatılıyor: önünde Caddy olan düz bir sunucu ve `docker-compose.prod.yml` kullanan bir Dokploy (Traefik) sunucusu.

> **HTTPS zorunlu**
>
> dokuders'i bir alan adı ya da IP adresi üzerinden açıyorsan yalnız HTTPS ile sun. Düz HTTP'de kurulum şifresi WebSocket üzerinden şifresiz gider.

## Başlamadan önce

- DNS kaydı sunucuyu gösteren bir alan adı (ör. `ders.example.com`).
- Sunucuda Docker ve Compose v2.24 ya da üzeri.
- Üç sır. İlk ikisini ayrı ayrı `openssl rand -hex 32` ile üret:
    - `OWNER_KEY`: kurulum şifresi (en az 32 karakter, en az 12 farklı karakter).
    - `POSTGRES_PASSWORD`: veritabanı parolası. Hex kullan: bağlantı URL'sine girdiği için yalnız URL'de güvenli karakterler içermeli.
    - `OPENROUTER_API_KEY`: [OpenRouter](https://openrouter.ai) hesabında oluşturduğun anahtar.

Değerleri tırnaksız yaz.

## Seçenek A: Caddy'li düz sunucu

Uygulama `127.0.0.1:3000`'de kalır; Caddy TLS'i sonlandırır, HTTP'yi HTTPS'e yönlendirir ve WebSocket'i geçirir.

1. Güvenlik duvarında TCP 80 ve 443'ü aç. 3000 portunu dışarı açma.
2. Sunucuda depoyu klonla ve `.env` dosyasını oluştur:

    ```sh
    git clone https://github.com/cemalcici/dokuders.git
    cd dokuders
    cp .env.example .env
    ```

3. `.env` dosyasını kendi alan adınla doldur:

    ```sh
    OWNER_KEY=<openssl rand -hex 32>
    POSTGRES_PASSWORD=<openssl rand -hex 32>
    OPENROUTER_API_KEY=<OpenRouter anahtarın>
    DOKUDERS_API_URL=https://ders.example.com
    DOKUDERS_DEPLOY_URL=https://ders.example.com
    DOKUDERS_SECURE_COOKIE=1
    PHOENIX_URL=
    ```

    `DOKUDERS_SECURE_COOKIE=1` herkese açık API belgelerini (`/docs`, `/redoc`, `/openapi.json`) kapatır. `PHOENIX_URL=` (boş) izlemeyi kapatır.

4. Web servisini derleyip başlat; PostgreSQL ve MCP bağımlılık olarak başlar, Phoenix başlamaz:

    ```sh
    docker compose up -d --build web
    ```

5. [Caddyfile](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy) dosyana bir site bloğu ekle ve Caddy'yi yeniden yükle. Caddy sertifikayı kendisi alır ([otomatik HTTPS](https://caddyserver.com/docs/automatic-https)):

    ```caddyfile
    ders.example.com {
        reverse_proxy 127.0.0.1:3000
    }
    ```

6. `https://ders.example.com/health` adresinin `{"status":"ok","db":"ok"}` döndürdüğünü doğrula. Sonra `https://ders.example.com/giris` adresini aç ve giriş yap.

Uygulamayı alan adı yerine IP adresiyle sunuyorsan o IP için geçerli ve tarayıcılarının güvendiği bir TLS sertifikası kullan.

## Seçenek B: `docker-compose.prod.yml` ile Dokploy ya da Traefik

`docker-compose.prod.yml` bir üretim dosyasıdır: yeniden başlatma politikaları, bellek sınırları, host portu yok, Phoenix yok ve Traefik'in kullandığı harici `dokploy-network` ağına yalnız `web` katılır. Uygulama `/dokuders` alt yolunda sunulur (arayüz `/dokuders`, API `/dokuders/_api`).

> **Herkese açık adresini ver**
>
> `docker-compose.prod.yml`, `DOKUDERS_PUBLIC_URL` değişkenini zorunlu tutar (şema ve alan adı, yol yok; ör. `https://ders.example.com`). Değer derleme sırasında ön yüze yazılır ve hem `DOKUDERS_API_URL` hem `DOKUDERS_DEPLOY_URL` olarak kullanılır; eksikse derleme durur.

1. Dokploy'da bir proje ve içinde bir **Docker Compose** servisi aç. Git deposunu ve revizyonu seç, compose yolunu `docker-compose.prod.yml` yap. Sunucuda harici `dokploy-network` ağının olduğundan emin ol.
2. Servisin **Environment** ekranına `POSTGRES_PASSWORD`, `OWNER_KEY`, `OPENROUTER_API_KEY` ve `DOKUDERS_PUBLIC_URL` değerlerini gir. `PG_DSN` girme; compose dosyası onu `POSTGRES_PASSWORD`'dan kurar.
3. **Domains** ekranında `web` servisi için bir alan adı ekle ([Dokploy compose domain ayarları](https://docs.dokploy.com/docs/core/docker-compose/domains)):

    | Ayar | Değer |
    | --- | --- |
    | Service | `web` |
    | Host | alan adın |
    | Path | `/dokuders` |
    | Internal Path | boş |
    | Container Port | `3000` |
    | Strip Path | **kapalı** |
    | HTTPS | açık, alan adına uygun sertifikayla |

    **Strip Path kapalı olmalı.** Uygulama her istekte `/dokuders` önekini bekler; Traefik özgün yolu, `Host` başlığını ve WebSocket yükseltmesini geçirmeli.

4. Dağıt ve `https://<alan-adın>/dokuders/_api/health` adresinin `{"status":"ok","db":"ok"}` döndürdüğünü doğrula. Bir kurs aç ve tarayıcının ağ sekmesinde WebSocket'in bağlandığını kontrol et.

Başka bir alt yol kullanmak için `DOKUDERS_FRONTEND_PATH` ve `DOKUDERS_BACKEND_PATH` değerlerini (`build.args` ve `environment` altında) ve `web` healthcheck'indeki URL'yi değiştirip yeniden derle. Yol, alan adı ya da `DOKUDERS_SECURE_COOKIE` değişikliği web imajının yeniden derlenmesini gerektirir.

## İşletim

**Log gizliliği.** Uygulama istemci IP'si loglamaz. Reverse proxy'n erişim logu yazıyorsa (ör. Dokploy'daki Traefik), ayarlarını kontrol et ve istemiyorsan bu uygulama için IP kaydını kapat.

**Hız sınırları.** Sınırlar süreç başına sayılır ve IP kullanmaz: dakikada 20 başarısız kurulum şifresi girişi, sahibin 120 model işlemi ve 600 vitrin okuması. Fazlası `429` alır. Toplu kötüye kullanıma karşı CDN ya da proxy katmanında kural ekle.

**Yedek.** Her güncellemeden önce `pg_dump` al:

```sh
docker compose exec -T postgres pg_dump -U postgres -d dokuders -Fc > dokuders-$(date +%F).dump
```

Dokploy'da aynısını sunucuda `docker exec <postgres-konteyneri>` ile çalıştır.

**Güncelleme.** Yeni revizyonu çek (ya da Dokploy'da yeniden dağıt) ve yeniden derle. API şema değişikliklerini açılışta kendisi uygular.

**Geri yükleme.** Geri yükleme sırasında yazı olmasın diye `web`'i durdur, arşivi yükle, sonra `web`'i yeniden başlat:

```sh
docker compose stop web
docker compose exec -T postgres pg_restore -U postgres -d dokuders \
  --clean --if-exists --no-owner --no-privileges --single-transaction --exit-on-error < dokuders.dump
docker compose start web
```

**Geri alma.** Önceki çalışan Git revizyonunu aynı proje ve volume adlarıyla yeniden dağıt. Veritabanının da geri dönmesi gerekiyorsa güncelleme öncesi arşivi yukarıdaki gibi yükle.
