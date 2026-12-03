# Katkı

🇬🇧 [English](CONTRIBUTING.md)

Yardımın için teşekkürler. Hata bildirimleri, belge düzeltmeleri ve pull request'ler açığız. Büyük değişikliklerde önce bir issue aç, yaklaşımda anlaşalım.

## Geliştirme ortamı

Gerekenler: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker ve Compose v2.24 ya da üzeri, model çağıran her şey için bir OpenRouter API anahtarı.

```sh
git clone https://github.com/cemalcici/dokuders.git
cd dokuders
uv sync
cp .env.example .env   # OWNER_KEY ve OPENROUTER_API_KEY'i doldur
```

Bütün yığını Docker'da çalıştır:

```sh
docker compose up -d --build
```

Ya da yardımcı servisleri Docker'da, Reflex uygulamasını kendi çalışma kopyandan hot reload ile çalıştır:

```sh
docker compose up -d postgres mcp phoenix
REFLEX_ENV_FILE=.env PG_DSN=postgresql://postgres:postgres@localhost:5432/dokuders \
  MCP_URL=http://localhost:8001/mcp PHOENIX_URL=http://localhost:6006 uv run reflex run
```

Geliştirme kipinde arayüz 3000, API 8000 portunu dinler. Ayrıntı: [yerel geliştirme](https://dokuders.cemalcici.com).

## Testler

```sh
TEST_PG_DSN=postgresql://postgres:postgres@localhost:5432/dokuders uv run pytest
```

- `TEST_PG_DSN` yoksa veritabanı testleri atlanır, diğerleri yine çalışır.
- Testler geliştirme verine dokunmaz. DSN'deki veritabanı adı `_test` ile bitmiyorsa test kurulumu aynı sunucuda `<ad>_test` veritabanını (burada `dokuders_test`) oluşturup kullanır ve başka bir hedefi reddeder.
- `tests/test_docstrings.py`, `src/dokuders` ve `tests` altındaki her modül, sınıf ve fonksiyonda docstring ister.
- Lint için `uv run ruff check` çalıştır.

CI her pull request'te aynı denetimleri çalıştırır.

## Commit mesajları

İngilizce [Conventional Commits](https://www.conventionalcommits.org/) kullan:

```text
feat: add Sphinx inventory caching
fix(mcp): reject redirects to private addresses
docs: explain OWNER_KEY rules
```

`feat` ve `fix` changelog'a girer ve sürüm numarasını belirler; `feat!` ya da `BREAKING CHANGE:` alt satırı geriye uyumsuz değişikliği işaretler. Diğer yararlı türler: `docs`, `test`, `refactor`, `chore`, `ci`. Geçmişteki eski commit'ler Türkçedir ve öyle kalır.

## Pull request süreci

1. Depoyu fork'la ve `main`'den bir dal aç.
2. Değişikliği odaklı tut. Davranış değişikliklerinde test ekle ya da güncelle.
3. Testlerin ve lint'in yerelde geçtiğinden emin ol.
4. Conventional Commits biçiminde başlıkla bir pull request aç ve PR şablonunu doldur: ne değişti, nasıl test ettin.
5. Bir bakımcı inceler ve CI yeşil olunca birleştirir.

`main` korumalıdır: doğrudan push ve force push engellidir; değişiklikler yalnız CI'ı geçen pull request'lerle girer.

## Kodun dili

Python docstring'leri ve yorumlar şu an Türkçe; İngilizce çevirisi v1.1.0 için planlanıyor. Yeni kod çevresindeki üslubu izleyebilir. Arayüzdeki ve üretilen kurslardaki metinler Türkçedir.

## Ajan becerilerini değiştirmek

Her ajanın prosedürü `src/dokuders/agents/` altında kendi `SKILL.md` dosyasındadır (`find src/dokuders/agents -name SKILL.md` ile listele). Davranışı Python prompt'larında değil orada değiştir. YAML frontmatter'ı (`name`, `description`) koru; testler denetler. Hiç çiğnenmemesi gereken kurallar yalnız beceride değil kodda da olmalı: sınırları ve kanıtı uygulayan koddur. Örnek için [beceriler](https://dokuders.cemalcici.com) sayfasına bak.

Bir beceriyi değiştirdikten sonra imajı yeniden derle (`docker compose up -d --build web`) ya da `reflex run`'ı yeniden başlat, akışı dene ve mümkünse ilgili eval'i yeniden çalıştır.

## Güvenlik açıkları

Açıklar için herkese açık issue açma. Deponun **Security** sekmesinden (GitHub security advisories) gizli olarak bildir.

## Lisans

Katkıda bulunarak katkılarının [MIT Lisansı](LICENSE) ile lisanslanmasını kabul edersin.
