# Test ve CI

🇬🇧 [English](https://dokuders.cemalcici.com/latest/development/testing-ci/)

## Testleri çalıştırma

PostgreSQL'i başlat ve pytest'i `TEST_PG_DSN` ile çalıştır:

```sh
docker compose up -d postgres
TEST_PG_DSN=postgresql://postgres:postgres@localhost:5432/dokuders uv run pytest
```

Çalışırken tek bir dosyayı ya da testi çalıştır:

```sh
TEST_PG_DSN=... uv run pytest tests/test_repo.py -q
uv run pytest tests/test_get_toc.py -k sphinx
```

### Test veritabanı yalıtımı

Veritabanı testleri geliştirme veritabanına hiç yazmaz:

- `tests/conftest.py`, `TEST_PG_DSN`'deki adın sonuna `_test` ekleyerek ayrı bir veritabanı türetir (`dokuders` → `dokuders_test`), gerekirse aynı sunucuda oluşturur ve şemayı orada uygular.
- Veritabanı adı `_test` ile bitmeyen her DSN, yazmadan önce reddedilir.
- Otomatik bir fixture `PG_DSN`'i ortamdan kaldırır; birim testleri geliştirme bağlantısını yanlışlıkla kullanamaz.

`TEST_PG_DSN` yoksa PostgreSQL isteyen testler atlanır, diğerleri yine çalışır. Belge sitesinin testleri ayrıca docs bağımlılıklarını ister: `uv run --group docs pytest`.

### Testler neyi kapsar

- Parçalama, MCP adapter'ları (`tests/fixtures/` kayıtlı `llms.txt`, `objects.inv` ve HTML örneklerini tutar), şemalar ve korumalar için birim testleri.
- Gerçek PostgreSQL'e karşı repository ve API testleri.
- `tests/test_docstrings.py`: `src/dokuders` ve `tests` altındaki her modül, sınıf ve fonksiyonda docstring olmalı.
- `tests/security/`: açık listede olmayan her API rotası kurulum şifresi ister, açık rotalar dış servise istek göndermez ve yanıtlar güvenlik başlıklarını taşır.
- Ajan testleri sahte modeller kullanır; hiçbir test OpenRouter'ı çağırmaz.

## Lint

```sh
uv run ruff check
```

## Sürekli entegrasyon

GitHub Actions her pull request'te ve her push'ta `.github/workflows/ci.yml`'i çalıştırır:

- `uv lock --check` (lock dosyası `pyproject.toml` ile uyumlu mu),
- `ruff` lint,
- PostgreSQL (pgvector) servis konteyneri, docs bağımlılıkları ve `TEST_PG_DSN` ile pytest,
- docstring testi (pytest'in parçası),
- Git geçmişinde gitleaks ile sır taraması,
- kilitli Python bağımlılıklarında `pip-audit`,
- Dockerfile'da ve imajda `trivy` taraması; düzeltmesi olan yüksek ve kritik bulgular çalışmayı başarısız yapar. Kabul edilen bulgular gerekçesiyle `.trivyignore.yaml` dosyasına yazılır.

Değişiklikler `main`'e yalnız yeşil bir CI çalışmasıyla birleştirilir. Dependabot bağımlılıklar için güncelleme pull request'leri açar; bunlar da aynı denetimlerden geçer.

## Pull request açmadan önce

1. `TEST_PG_DSN` ayarlıyken testler yerelde geçiyor.
2. `uv run ruff check` temiz.
3. Yeni davranışın testi var; gevşetilen bir korumanın testi ve gerekçesi var.
4. Bir beceriyi ya da model varsayılanını değiştirdiysen ilgili [eval'i](evals.md) çalıştırdın ya da neden çalıştırmadığını açıkladın.
