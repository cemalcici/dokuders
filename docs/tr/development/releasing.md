# Sürümleme

🇬🇧 [English](https://dokuders.cemalcici.com/latest/development/releasing/)

Sürümler commit mesajlarından otomatik çıkar. Bakımcılar sürüm numarasını ya da changelog'u elle düzenlemez.

## Sürüm numaraları

dokuders [Semantic Versioning](https://semver.org/) izler: `MAJOR.MINOR.PATCH`.

| Değişiklik | Commit | Sürüm artışı |
| --- | --- | --- |
| Hata düzeltme | `fix: ...` | patch |
| Yeni özellik | `feat: ...` | minor |
| Geriye uyumsuz değişiklik | `feat!: ...` ya da `BREAKING CHANGE:` alt satırı | major |
| Belge, test, bakım | `docs:`, `test:`, `chore:`, `ci:`, `refactor:` | tek başına yok |

Commit mesajları İngilizcedir ve [Conventional Commits](https://www.conventionalcommits.org/) izler. İlk herkese açık sürümden önceki geliştirme geriye dönük olarak `v0.1.0` … `v0.17.0` etiketleriyle işaretlenmiştir. Aşağıdaki akıştan geçen ilk sürüm `v1.0.0`'dır; daha eski etiketlerin konteyner imajı ve belge sürümü yoktur.

## Sürüm akışı

1. Pull request'ler Conventional Commits mesajlarıyla `main`'e birleştirilir.
2. [release-please](https://github.com/googleapis/release-please) açık bir sürüm pull request'i tutar. Birleşen commit'leri toplar, sonraki sürümü önerir, `CHANGELOG.md`'yi ve `pyproject.toml` ile `uv.lock`'taki sürümü günceller (`release-please-config.json`'da ayarlı).
3. Bir bakımcı sürüm pull request'ini birleştirince release-please `vX.Y.Z` etiketini ve changelog'lu bir GitHub Release'i oluşturur.
4. Sürüm ve etiketi yayın iş akışlarını tetikler:
    - `image.yml` sürüm yayımlanınca çalışır, Docker imajını derler ve GitHub Container Registry'ye `ghcr.io/cemalcici/dokuders:X.Y.Z` ve `:latest` olarak gönderir;
    - `docs.yml` etiket gönderilince çalışır, belgeleri derler, mike ile `X.Y.Z` sürümü olarak yayımlar ve `latest` takma adını ona taşır.

## Sürümlü belgeler

<https://dokuders.cemalcici.com> sitesi MkDocs Material ile derlenir ve [mike](https://github.com/jimporter/mike) ile GitHub Pages'e yayımlanır. Her sürüm belgelerin kendi sürümünü ekler ve `latest` en yeni sürümü gösterir; eski bir kurulumu kullanan da ona uyan talimatları okuyabilir. İngilizce ve Türkçe `docs/en/` ve `docs/tr/`'den yan yana derlenir; her sayfa iki dilde de aynı dosya adıyla bulunur.

Belgeleri yerelde önizle (yapılandırma `mkdocs.yml`'de; derleme strict modda çalışır, kırık bağlantı derlemeyi düşürür):

```sh
uv run --group docs mkdocs serve
```

## Bir sürümü dağıtmak

- **Compose ile kendi sunucun:** sürüm etiketine geç ve yeniden derle (`git checkout vX.Y.Z && docker compose up -d --build`). Önce veritabanı yedeği al; bkz. [Sunucuya kurulum](../usage/install-vds.md#isletim).
- **Dokploy:** hareketli bir dal yerine sürüm etiketini dağıt; böylece geri alma, önceki etiketi yeniden dağıtmaktan ibaret olur.

GHCR imajı Dockerfile varsayılanlarıyla derlenir: kök yol ve `DOKUDERS_API_URL=http://localhost:3000`. Reflex bunları ön yüze gömdüğü için yayımlanan imaj yerel kullanıma uygundur; herkese açık bir alan adı ya da alt yol için etiketten kendi değerlerinle derle.

## Bakımcı kontrol listesi

1. `main`'de CI yeşil.
2. Sürüm pull request'inin changelog'u düzgün okunuyor; üretilen metni düzenlemek yerine bir dahaki sefere özgün PR başlıklarını düzelt.
3. Sürüm pull request'ini birleştir.
4. GitHub Release'in, GHCR imajının ve yeni belge sürümünün oluştuğunu doğrula.
