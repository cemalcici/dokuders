# Evals

🇹🇷 [Türkçe](https://dokuders.cemalcici.com/latest/tr/development/evals/)

The defaults in `src/dokuders/config.py` (embedding model, heading prefix, distance threshold, allowed LLMs) come from measurements, not taste. The eval code is in `src/dokuders/evals/`; data and results are in `evals/`.

| Path | Contents |
| --- | --- |
| `evals/corpus.json` | Pages of the retrieval corpus (dbt, PySpark, Airflow) |
| `evals/dataset.jsonl` | 60 Turkish questions: 45 answerable, each with an evidence sentence that appears verbatim on the page, and 15 unanswerable |
| `evals/review_sample.md` | Sample of generated questions for human review |
| `evals/grilling_scenarios.jsonl` | 6 course requests for the grilling eval |
| `evals/results/` | Per-run JSON, `summary.md` (retrieval) and `grilling_summary.md` |
| `evals/cache/` | Downloaded Markdown (git-ignored) |

Run the commands from the project root with the Compose stack up. The `web` container mounts `./evals` and uses your `OPENROUTER_API_KEY`, so evals cost money.

## Retrieval: embedding, chunking and search

1. Build the corpus:

    ```sh
    docker compose exec web python -m dokuders.evals.corpus
    ```

2. Ingest a base collection for each embedding candidate:

    ```sh
    for model in baai/bge-m3 intfloat/multilingual-e5-large qwen/qwen3-embedding-8b openai/text-embedding-3-small; do
      docker compose exec -T web python -m dokuders.evals.ingest --model "$model" || break
    done
    ```

3. Generate the question set and review `evals/review_sample.md` (only needed to rebuild `dataset.jsonl`):

    ```sh
    docker compose exec web python -m dokuders.evals.generate
    ```

4. Compare the candidates and write the report:

    ```sh
    for model in baai/bge-m3 intfloat/multilingual-e5-large qwen/qwen3-embedding-8b openai/text-embedding-3-small; do
      docker compose exec -T web python -m dokuders.evals.run --model "$model" --variant base --search vector || break
    done
    docker compose exec web python -m dokuders.evals.report
    ```

5. With the chosen model in `MODEL`, compare chunking and search variants:

    ```sh
    docker compose exec web python -m dokuders.evals.ingest --model "$MODEL" --heading-prefix
    docker compose exec web python -m dokuders.evals.run --model "$MODEL" --variant prefix --search vector
    docker compose exec web python -m dokuders.evals.run --model "$MODEL" --variant base --search vector --parent
    docker compose exec web python -m dokuders.evals.run --model "$MODEL" --variant base --search hybrid
    docker compose exec web python -m dokuders.evals.report
    ```

Add `--phoenix` to `run` to also record the run as an experiment on the Phoenix dataset `dokuders-retrieval-v1`.

### Current results

Metrics: MRR@10, Evidence@5 (the evidence sentence is in the top-5 context) and context size. Recall@5 was near 1.0 for all and did not separate them.

| Configuration | MRR@10 | Evidence@5 | Context (chars) |
| --- | ---: | ---: | ---: |
| `qwen/qwen3-embedding-8b`, heading prefix, vector | **0.941** | **0.978** | 5,566 |
| `qwen/qwen3-embedding-8b`, base, vector | 0.917 | 0.956 | 5,171 |
| `qwen/qwen3-embedding-8b`, parent document | 0.917 | 0.978 | 11,205 |
| `qwen/qwen3-embedding-8b`, hybrid (RRF) | 0.840 | 0.778 | 6,543 |
| `baai/bge-m3`, vector | 0.865 | 0.889 | 5,366 |
| `intfloat/multilingual-e5-large`, vector | 0.845 | 0.800 | 4,835 |
| `openai/text-embedding-3-small`, vector | 0.770 | 0.711 | 3,946 |

Decisions: Qwen with heading prefix. Parent documents doubled the context for the same evidence. Hybrid search hurt because the questions are Turkish and the documents English, so they share few terms. The 0.30 distance threshold let all 45 answerable questions through and stopped 13 of 15 unanswerable ones (in-sample).

## Grilling: choosing the course model

```sh
docker compose exec web python -m dokuders.evals.grilling --models all
```

Pass one model or a comma-separated list instead of `all`. `--rescore` scores saved transcripts again without model calls; `--phoenix` adds the runs as experiments on the dataset `dokuders-grilling-v1`. Reports and transcripts go to `evals/results/grilling_*`.

Each model runs the 6 scenarios with a simulated learner. Checks include: conversation finished, question limit kept, valid questions, TOC used, scope grounded in seen pages, "not in the docs" flagged and precise, level basis valid, scope question asked.

| Model | Quality | Seconds | Cost (USD) |
| --- | ---: | ---: | ---: |
| `openai/gpt-5.6-luna` | 100% | 30.3 | 0.01 |
| `deepseek/deepseek-v4.1-flash` | 100% | 37.1 | 0.01 |
| `anthropic/claude-sonnet-5.5` | 100% | 19.2 | 0.16 |
| `anthropic/claude-haiku-5.5` | 96.7% | 19.0 | 0.01 |
| `google/gemini-3.5-flash-lite` | 95.0% | 11.0 | 0.01 |

Only models at 100% are in `ALLOWED_LLMS`; Luna is the default for cost.

## Limits

The sets are small (45 answerable questions, so one question is about 2.2 points; 6 grilling scenarios, one run each), the threshold was chosen in-sample, and the simulated learner always picks the suggested answer. Treat the numbers as a regression baseline and read transcripts before changing a default. The lesson writer and evaluator have no automated eval yet.
