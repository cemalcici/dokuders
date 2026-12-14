# Yerel kurulum

🇬🇧 [English](https://dokuders.cemalcici.com/latest/usage/install-local/)

dokuders'i Docker Compose ile kendi bilgisayarında çalıştır.

## Gerekenler

- Docker ve Compose v2.24 ya da üzeri
- Bir [OpenRouter](https://openrouter.ai) API anahtarı
- `git` ve `openssl`

## Adımlar

1. Depoyu klonla ve `.env` dosyasını oluştur:

    ```sh
    git clone https://github.com/cemalcici/dokuders.git
    cd dokuders
    cp .env.example .env
    ```

2. Bir kurulum şifresi üret ve `.env` dosyasına `OWNER_KEY` olarak yaz:

    ```sh
    openssl rand -hex 32
    ```

    API açılışta denetler: en az 32 karakter ve en az 12 farklı karakter. Giriş formu en çok 512 karakter kabul eder.

3. OpenRouter anahtarını `.env` dosyasına `OPENROUTER_API_KEY` olarak yaz. Anahtar yoksa uygulama açılır ve vitrin çalışır, ama kurs oluşturma ve diğer bütün model çağrıları başarısız olur.

4. İstersen `POSTGRES_PASSWORD`'u boş bırak; yerelde PostgreSQL bu durumda `postgres` parolasını kullanır.

5. Yığını başlat:

    ```sh
    docker compose up -d --build
    ```

6. <http://localhost:3000/giris> adresini aç ve `OWNER_KEY` ile giriş yap.

## Neler çalışır

| Servis | Adres |
| --- | --- |
| Web arayüzü ve API (`web`) | <http://localhost:3000> (sağlık: `/health`, API belgeleri: `/docs`) |
| MCP sunucusu (`mcp`) | <http://localhost:8001/mcp> |
| PostgreSQL | `localhost:5432` |
| Phoenix arayüzü | <http://localhost:6006> |
| Phoenix OTLP gRPC | `localhost:4317` |

Bütün portlar yalnız `127.0.0.1`'e bağlıdır.

> **Phoenix prompt'larını görür**
>
> Yerelde Phoenix izleme varsayılan olarak açıktır. Model prompt'ları ve yanıtları yerel Phoenix konteynerine gönderilir. İzlemeyi kapatmak için `.env` dosyasında `PHOENIX_URL=` (boş) ayarla.

## Günlük komutlar

```sh
docker compose logs -f web      # uygulama logunu izle
docker compose down             # durdur; veri birimleri korunur
docker compose up -d --build    # değişiklikleri çektikten sonra yeniden derle
```

Mevcut PostgreSQL volume'ü farklı bir parolayla kurulduysa o parolayı `.env` dosyasına `POSTGRES_PASSWORD` olarak yaz. Bu değişken parolayı yalnız volume ilk oluşturulurken belirler.

## Sonra

- [İlk kursunu oluştur](create-course.md)
- [Sunucuda çalıştır](install-vds.md)
- [Bütün ayarlar](configuration.md)
