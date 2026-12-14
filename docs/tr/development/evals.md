# Değerlendirme (evals)

🇬🇧 [English](https://dokuders.cemalcici.com/latest/development/evals/)

`src/dokuders/config.py` içindeki varsayılanlar (embedding modeli, başlık ön eki, mesafe eşiği, izin verilen LLM'ler) zevkten değil ölçümden gelir. Eval kodu `src/dokuders/evals/` altında, veri ve sonuçlar `evals/` altındadır.

| Yol | İçerik |
| --- | --- |
| `evals/corpus.json` | Arama derleminin sayfaları (dbt, PySpark, Airflow) |
| `evals/dataset.jsonl` | 60 Türkçe soru: her birinin kanıt cümlesi sayfada birebir geçen 45 cevaplanabilir ve 15 cevaplanamaz soru |
| `evals/review_sample.md` | İnsan incelemesi için üretilmiş soru örneklemi |
| `evals/grilling_scenarios.jsonl` | Grilling eval'i için 6 kurs isteği |
| `evals/results/` | Çalışma başına JSON, `summary.md` (arama) ve `grilling_summary.md` |
| `evals/cache/` | İndirilmiş Markdown (git'e girmez) |

Komutları proje kökünde, Compose yığını açıkken çalıştır. `web` konteyneri `./evals`'i bağlar ve senin `OPENROUTER_API_KEY`'ini kullanır; yani eval'ler ücretlidir.

## Arama: embedding, parçalama ve arama yöntemi

1. Derlemi kur:

    ```sh
    docker compose exec web python -m dokuders.evals.corpus
    ```

2. Her embedding adayı için taban collection'ı yükle:

    ```sh
    for model in baai/bge-m3 intfloat/multilingual-e5-large qwen/qwen3-embedding-8b openai/text-embedding-3-small; do
      docker compose exec -T web python -m dokuders.evals.ingest --model "$model" || break
    done
    ```

3. Soru setini üret ve `evals/review_sample.md`'yi incele (yalnız `dataset.jsonl`'i yeniden kurmak için gerekir):

    ```sh
    docker compose exec web python -m dokuders.evals.generate
    ```

4. Adayları karşılaştır ve raporu yaz:

    ```sh
    for model in baai/bge-m3 intfloat/multilingual-e5-large qwen/qwen3-embedding-8b openai/text-embedding-3-small; do
      docker compose exec -T web python -m dokuders.evals.run --model "$model" --variant base --search vector || break
    done
    docker compose exec web python -m dokuders.evals.report
    ```

5. Seçilen model `MODEL` değişkenindeyken parçalama ve arama varyantlarını karşılaştır:

    ```sh
    docker compose exec web python -m dokuders.evals.ingest --model "$MODEL" --heading-prefix
    docker compose exec web python -m dokuders.evals.run --model "$MODEL" --variant prefix --search vector
    docker compose exec web python -m dokuders.evals.run --model "$MODEL" --variant base --search vector --parent
    docker compose exec web python -m dokuders.evals.run --model "$MODEL" --variant base --search hybrid
    docker compose exec web python -m dokuders.evals.report
    ```

Çalışmayı Phoenix'teki `dokuders-retrieval-v1` dataset'ine deney olarak da kaydetmek için `run`'a `--phoenix` ekle.

### Güncel sonuçlar

Metrikler: MRR@10, Evidence@5 (kanıt cümlesi ilk 5 bağlamda mı) ve bağlam boyutu. Recall@5 hepsinde 1,0'a yakındı ve adayları ayırmadı.

| Yapılandırma | MRR@10 | Evidence@5 | Bağlam (karakter) |
| --- | ---: | ---: | ---: |
| `qwen/qwen3-embedding-8b`, başlık ön eki, vektör | **0,941** | **0,978** | 5.566 |
| `qwen/qwen3-embedding-8b`, taban, vektör | 0,917 | 0,956 | 5.171 |
| `qwen/qwen3-embedding-8b`, parent document | 0,917 | 0,978 | 11.205 |
| `qwen/qwen3-embedding-8b`, hibrit (RRF) | 0,840 | 0,778 | 6.543 |
| `baai/bge-m3`, vektör | 0,865 | 0,889 | 5.366 |
| `intfloat/multilingual-e5-large`, vektör | 0,845 | 0,800 | 4.835 |
| `openai/text-embedding-3-small`, vektör | 0,770 | 0,711 | 3.946 |

Kararlar: başlık ön ekli Qwen. Parent document aynı kanıt için bağlamı ikiye katladı. Hibrit arama kötüleştirdi, çünkü sorular Türkçe, belgeler İngilizce ve ortak terim az. 0,30 mesafe eşiği 45 cevaplanabilir sorunun hepsini geçirdi ve 15 cevaplanamaz sorunun 13'ünü durdurdu (örneklem içi).

## Grilling: kurs modelini seçmek

```sh
docker compose exec web python -m dokuders.evals.grilling --models all
```

`all` yerine tek bir model ya da virgülle ayrılmış bir liste ver. `--rescore` kayıtlı transkriptleri model çağırmadan yeniden puanlar; `--phoenix` çalışmaları `dokuders-grilling-v1` dataset'ine deney olarak ekler. Rapor ve transkriptler `evals/results/grilling_*` dosyalarına yazılır.

Her model 6 senaryoyu simüle edilmiş bir öğrenenle çalıştırır. Denetimler arasında şunlar var: görüşme bitti mi, soru sınırına uyuldu mu, sorular geçerli mi, içindekiler kullanıldı mı, kapsam görülen sayfalara dayanıyor mu, "dokümanda yok" işaretlendi mi ve kesin mi, seviye dayanağı geçerli mi, kapsam sorusu soruldu mu.

| Model | Kalite | Saniye | Maliyet (USD) |
| --- | ---: | ---: | ---: |
| `openai/gpt-5.6-luna` | %100 | 30,3 | 0,01 |
| `deepseek/deepseek-v4.1-flash` | %100 | 37,1 | 0,01 |
| `anthropic/claude-sonnet-5.5` | %100 | 19,2 | 0,16 |
| `anthropic/claude-haiku-5.5` | %96,7 | 19,0 | 0,01 |
| `google/gemini-3.5-flash-lite` | %95,0 | 11,0 | 0,01 |

`ALLOWED_LLMS`'te yalnız %100 alan modeller var; Luna maliyet nedeniyle varsayılan.

## Sınırlar

Setler küçük (45 cevaplanabilir soru, yani bir soru yaklaşık 2,2 puan; 6 grilling senaryosu, her biri bir kez), eşik örneklem içinde seçildi ve simüle öğrenen her zaman önerilen cevabı seçiyor. Sayıları bir regresyon tabanı olarak kullan ve bir varsayılanı değiştirmeden önce transkriptleri oku. Ders yazarı ve değerlendirici için henüz otomatik bir eval yok.
