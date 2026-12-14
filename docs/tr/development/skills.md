# Beceriler

🇬🇧 [English](https://dokuders.cemalcici.com/latest/development/skills/)

Ajan prosedürleri prompt'lara gömülmez. Her ajanın bilgisi, ajan kodunun yanında kendi `SKILL.md` dosyasında durur; bir ajanın davranışını Python'a dokunmadan değiştirebilirsin.

## Nerede duruyorlar

```sh
find src/dokuders/agents -name SKILL.md
```

| Beceri | Ajan | Amaç |
| --- | --- | --- |
| `course/skills/grilling` | Kurs ajanı | Görüşme adımları, soru sınırı, `CourseBrief` kuralları |
| `course/subagent_skills/kapsam-raporu` | Kaynak keşifçisi | Kapsam raporu: dokümanda ne var, ne yok |
| `course/subagent_skills/mufredat` | Müfredat tasarımcısı | Modüller, dersler, sözlük, ertelenen konular |
| `lesson/skills/anlatim` | Ders yazarı | Anlatım blokları |
| `lesson/skills/quiz` | Ders yazarı | Quiz blokları |
| `lesson/skills/kod-blogu` | Ders yazarı | "Çıktıyı tahmin et" kod blokları |
| `lesson/skills/alistirma` | Ders yazarı | Alıştırma ve rubrik |
| `lesson/skills/uyarlama` | Ders yazarı | Öğrenen profiline uyarlama |
| `evaluator/degerlendirme` | Değerlendirici | Rubrik maddelerini ve kod tahminlerini işaretleme |
| `chat/ders-sohbeti` | Ders sohbeti | Kurs sayfalarından cevap verme |
| `chat/ipucu` | Ders sohbeti | Alıştırma açıkken ipucu modu |
| `reflector/yansitma` | Yansıtıcı | Kanıta dayalı gözlem yazma |
| `path/skills/rota` | Rota ajanı | Öğrenme rotası aşamaları ve atlama |

Kurslar Türkçe olduğu için beceriler de Türkçe yazılmıştır.

## Nasıl yüklenirler

- Deep agent'lar (kurs, ders, rota) beceri dizinini salt okunur bir dosya sistemi backend'i üzerinden alır (`skills=["/skills/"]`). Model her becerinin `name` ve `description` alanlarını görür ve gerektiğinde dosyanın tamamını okur.
- Tasarım alt ajanları, değerlendirici, sohbet ve yansıtıcı `SKILL.md` gövdesini sistem prompt'u olarak yükler. Sohbetin ipucu becerisini middleware yalnız ipucu modunda ekler.

Her `SKILL.md` YAML frontmatter ile başlar:

```markdown
---
name: grilling
description: Bu becerinin ne zaman kullanılacağı, bir iki cümleyle.
---
# Grilling
...
```

Testler frontmatter'ın varlığını ve ders becerilerinde `name`'in dizin adıyla eşleştiğini denetler. Ajanlar bu dosyalara yazamaz: backend salt okunurdur.

## Örnek: soru sınırını değiştirmek

Grilling becerisi şöyle başlar:

```markdown
**Soru sınırı: 5**
```

Bunu `3` yap, yeniden derle (`docker compose up -d --build web` ya da `reflex run`'ı yeniden başlat) ve yeni bir kurs oluştur: ajan artık en çok üç soru sorar ve brief'e daha erken geçer. Python'da hiçbir şey değişmedi; akış, prosedür değiştiği için değişti.

Becerinin nerede bittiğini ve kodun nerede başladığını bil:

- `ask_learner`'da 8 soruluk sabit bir güvenlik sınırı, öğrenme rotası aşamasında da 2 soruluk sınır vardır. 8'in üstündeki bir beceri sınırının etkisi olmaz.
- Kanıt kuralları (içindekiler kayıtları, başlıklar, aranmış parçalar), kapsam muhasebesi, 5 × 4 müfredat boyutu ve üç öneri sınırı kodda uygulanır. Bir beceri ajanı daha katı yapabilir ama bunları gevşetemez.

## Beceriyi güvenle değiştirmek

1. `SKILL.md`'yi düzenle; frontmatter'ı koru.
2. Yeniden derle ya da yeniden başlat, sonra akışı gerçek bir hedefle baştan sona dene.
3. Grilling değişikliklerinde grilling eval'ini çalıştır ve `evals/results/grilling_summary.md` ile karşılaştır (bkz. [Değerlendirme](evals.md)).
4. Yalnız puanlara değil birkaç transkripte de bak: ilk grilling eval'i bütün deterministik denetimleri geçtiği halde transkriptlerde anlamsal hatalar vardı.
5. Pull request'te davranış değişikliğini ve nasıl kontrol ettiğini anlat.
