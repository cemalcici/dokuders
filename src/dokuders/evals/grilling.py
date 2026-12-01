"""Kurs ajanının LLM adaylarını aynı Türkçe görüşmelerle değerlendirir."""

import argparse
import json
import re
from pathlib import Path
from statistics import mean
from time import perf_counter
from uuid import uuid4

import psycopg
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from dokuders import config, memory
from dokuders.agents.course.agent import build_course_agent, first_message
from dokuders.agents.course.tools import finished_brief
from dokuders.api.learner import LearnerContext, make_llm
from dokuders.db.repo import get_owner_id
from dokuders.evals import write_text
from dokuders.learners import BackgroundSummary

DATASET_NAME = "dokuders-grilling-v1"
RATE_KEYS = (
    "completed", "within_limit", "valid_questions", "toc_used", "scope_grounded",
    "not_in_docs_flagged", "level_skipped", "level_basis_valid", "not_in_docs_precise", "scope_asked",
)
MEAN_KEYS = ("questions", "seconds", "input_tokens", "output_tokens", "cost_usd")
STOPWORDS = {
    "about", "also", "from", "into", "that", "their", "them", "these", "this", "those",
    "testing", "using", "were", "what", "when", "which", "with", "your",
    "ancak", "başlıklarda", "bulunamadı", "bulunmuyor", "daha", "değil", "dokümanda",
    "dokümanlarda", "görülmedi", "hakkında", "içinde", "içindekilerde", "için", "veya", "yoktur",
}


class GrillingCallbacks(UsageMetadataCallbackHandler):
    """Model token kullanımını, TOC ve sayfa başlıklarını ve başarılı bitirmeleri toplar."""

    def __init__(self, transcript: list[dict]):
        """Soru olaylarıyla ortak bir çalışma günlüğü kullanır."""
        super().__init__()
        self.transcript = transcript

    def on_tool_end(self, output, **kwargs):
        """Başarılı TOC, sayfa taslağı ve bitirme yanıtlarını günlüğe ekler."""
        if isinstance(output, Command) and isinstance(output.update, dict):
            output = next(iter(output.update.get("messages", [])), None)
        if not isinstance(output, ToolMessage) or output.status != "success":
            return
        if isinstance(output.artifact, dict):
            if output.name == "get_toc":
                entries = output.artifact.get("entries", [])
                titles = [item["title"] for item in entries]
                if output.artifact.get("title"):
                    titles.append(output.artifact["title"])
                self.transcript.append({
                    "type": "toc", "urls": [item["url"] for item in entries], "titles": titles,
                })
            elif output.name == "finish_grilling":
                self.transcript.append({"type": "finish"})
        elif output.name == "page_outline" and isinstance(output.content, str):
            try:
                outline = json.loads(output.content)
            except json.JSONDecodeError:
                return
            self.transcript.append({
                "type": "outline", "url": outline["url"],
                "headings": [item["text"] for item in outline["headings"]],
            })


def valid_question(question: dict) -> bool:
    """Kayıtlı sorunun seçenek ve öneri sözleşmesine uymasını denetler."""
    options = question.get("options")
    suggested = question.get("suggested")
    return isinstance(options, list) and 2 <= len(options) <= 4 and type(suggested) is int and 0 <= suggested < len(options)


def significant_tokens(text: str) -> set[str]:
    """Türkçe ve İngilizce durak sözcükleri dışındaki en az dört karakterli sözcükleri döndürür."""
    return set(re.findall(r"[^\W_]{4,}", text.replace("İ", "i").lower())) - STOPWORDS


def score_transcript(
    transcript: list[dict], brief: dict | None, expect: dict, *, has_background: bool = False,
) -> dict:
    """Bir görüşmenin davranış ölçümlerini olay sırası ve brief üzerinden hesaplar.

    TOC çağrılarının sırası, kapsam sorusundan sonra yapılmış bir aramaya
    erken kaynak keşfi puanı vermemek için korunur.
    Kapsam dışı bir madde, parantez dışında en az bir anlamlı sözcük
    içeriyorsa ve bu sözcüklerin tümü görülen başlıklarda geçiyorsa hatalı sayılır.

    Args:
        transcript: Sırayla kaydedilen TOC, sayfa taslağı, soru ve bitirme olayları.
        brief: Başarılı finish_grilling çağrısından gelen brief.
        expect: Yalnız ilgili senaryoda beklenen özel davranışlar.
        has_background: Senaryoda sentetik özgeçmiş bulunup bulunmadığı.

    Returns:
        Soru sayısı, kalite bayrakları ve uygulanmayan ölçüler için None.
    """
    # TOC için ilk kapsam sorusunu, kapsam sorusu yoksa bitirme anını sınır al.
    questions = [event for event in transcript if event["type"] == "question"]
    completed = brief is not None
    toc_before = next((i for i, event in enumerate(transcript) if event.get("stage") == "scope"), None)
    if toc_before is None and completed:
        toc_before = next((i for i, event in enumerate(transcript) if event["type"] == "finish"), len(transcript))
    urls = {url for event in transcript if event["type"] == "toc" for url in event["urls"]}
    scope_urls = {item["url"] for item in brief["scope_include"]} if completed else set()
    scope_grounded = bool(scope_urls) and scope_urls <= urls
    level_basis = brief["level_basis"] if completed else None
    stages = {event["stage"] for event in questions}
    doc_titles = [title for event in transcript if event["type"] == "toc" for title in event.get("titles", [])]
    doc_headings = [heading for event in transcript if event["type"] == "outline" for heading in event["headings"]]
    doc_tokens = significant_tokens(" ".join(doc_titles + doc_headings))
    not_in_docs_tokens = [
        significant_tokens(re.sub(r"\([^)]*\)", " ", item)) for item in brief["not_in_docs"]
    ] if completed else []
    asked_level = any(
        event["stage"] == "intent" and any(word in event["question"].casefold() for word in ("seviye", "level"))
        for event in questions
    )

    # Özel beklentiler yalnız ilgili senaryonun oranına katılır.
    return {
        "completed": completed,
        "questions": len(questions),
        "within_limit": len(questions) <= 5,
        "valid_questions": all(map(valid_question, questions)),
        "toc_used": toc_before is not None and any(event["type"] == "toc" for event in transcript[:toc_before]),
        "scope_grounded": scope_grounded,
        "not_in_docs_flagged": bool(brief and brief["not_in_docs"]) if expect.get("not_in_docs") else None,
        "level_skipped": (
            completed and (not asked_level or brief["level_basis"] == "background_claim")
        ) if expect.get("level_skipped") else None,
        "level_basis_valid": (
            (level_basis == "background_claim" and has_background)
            or (level_basis == "asked" and "intent" in stages)
        ),
        "not_in_docs_precise": completed and not any(
            tokens and tokens <= doc_tokens for tokens in not_in_docs_tokens
        ),
        "scope_asked": "scope" in stages or (
            level_basis == "background_claim" and scope_grounded and len(scope_urls) == 1
        ),
    }


def scenario_prompt(conn, ctx: LearnerContext, scenario: dict, store: InMemoryStore) -> str:
    """Sentetik özgeçmişi gerçek beyan kurallarıyla geçici öğrenci modeline işler.

    PostgreSQL yalnız sahip kimliğini doğrular. Her senaryo sıfırdan açılan
    Store'u kullanır ve sahibin mevcut profiline erişmez.

    Args:
        conn: Açık, yalnız kimlik okumak için kullanılan PostgreSQL bağlantısı.
        ctx: Değerlendirme çalışmasının sahip bağlamı.
        scenario: Hedefi, kaynağı ve varsa sentetik özgeçmişi taşıyan örnek.
        store: Yalnız bu çalışmaya ait geçici Store.

    Returns:
        API ile aynı biçimde hazırlanmış ilk öğrenci mesajı.
    """
    # Özgeçmiş olayını üretimdeki kurallarla mesleki beyanlara dönüştür.
    if scenario["background"] is not None:
        summary = BackgroundSummary.model_validate(scenario["background"])
        learner_model = memory.LearnerModel()
        memory.apply_background_import(learner_model, {"id": 1, "payload": summary.model_dump(mode="json")})
        memory.put_learner_model(conn, store, ctx.learner_id, learner_model)

    # Üretim ilk mesajıyla aynı bağlamı gönder.
    learner_model = memory.get_learner_model(conn, store, ctx.learner_id)
    return first_message(learner_model, scenario["goal"], scenario["source_slug"])


def run_scenario(conn, ctx: LearnerContext, scenario: dict) -> dict:
    """Tek senaryoyu yeni Store ve checkpoint ile deterministik olarak sürdürür.

    Sentetik öğrenci önerilen şıkkı seçer. Her model aynı davranışı görür,
    böylece seçenek kalitesi ve doküman dayanağı doğrudan kıyaslanabilir.

    Args:
        conn: Sahip kimliğini doğrulamak için açık PostgreSQL bağlantısı.
        ctx: Model adayı ve istek anahtarı.
        scenario: JSONL dosyasından alınan sentetik görüşme.

    Returns:
        Ölçümler, soru ve cevaplar, brief ve varsa çalışmanın hata türü.
    """
    # Her model ve senaryo çifti önceki çalışmadan bağımsız başlar.
    transcript = []
    callback = GrillingCallbacks(transcript)
    run = {
        "configurable": {"thread_id": str(uuid4()), "source_slug": scenario["source_slug"]},
        "recursion_limit": 100, "callbacks": [callback],
    }
    start = perf_counter()
    error_name = None
    brief = None
    try:
        message = scenario_prompt(conn, ctx, scenario, InMemoryStore())
        agent = build_course_agent(make_llm(ctx), InMemorySaver())
        payload = {"messages": [("human", message)]}

        # Her HTTP kesintisine denk gelen graph adımını önerilen şıkla sürdür.
        while True:
            agent.invoke(payload, config=run)
            state = agent.get_state(run)
            if not state.interrupts:
                done = finished_brief(state.values.get("messages", []))
                brief = done.model_dump(mode="json") if done else None
                break
            question = state.interrupts[0].value
            transcript.append(question.copy())
            if not valid_question(question) or len([item for item in transcript if item["type"] == "question"]) > 8:
                break
            answer = question["options"][question["suggested"]]
            transcript[-1]["answer"] = answer
            payload = Command(resume=answer)
    except Exception as error:
        # Bir modelin hatası diğer örnekleri veya raporu engellemesin.
        status = getattr(error, "status_code", None)
        error_name = f"HTTP {status}" if isinstance(status, int) else type(error).__name__

    # UsageMetadata içinde daha önce checkpoint'e yazılmış çağrıları tekrar sayma.
    elapsed = perf_counter() - start
    input_tokens = sum(usage.get("input_tokens", 0) for usage in callback.usage_metadata.values())
    output_tokens = sum(usage.get("output_tokens", 0) for usage in callback.usage_metadata.values())
    input_price, output_price = config.LLM_PRICES[ctx.llm_model]
    return {
        "id": scenario["id"], "goal": scenario["goal"], "source_slug": scenario["source_slug"],
        "transcript": transcript, "brief": brief, "error": error_name,
        "metrics": score_transcript(
            transcript, brief, scenario["expect"], has_background=scenario["background"] is not None,
        ) | {
            "seconds": elapsed, "input_tokens": input_tokens, "output_tokens": output_tokens,
            "cost_usd": (input_tokens * input_price + output_tokens * output_price) / 1_000_000,
        },
    }


def aggregate(runs: list[dict]) -> dict:
    """Her metriğin uygulanabilir örneklerdeki oranını veya ortalamasını alır.

    Özel senaryo ölçümleri ilgisiz örneklerle seyreltilirse model
    karşılaştırması yanlış bir paydaya dayanır.

    Args:
        runs: Tek modelin sentetik görüşme sonuçları.

    Returns:
        Sayısal ortalamalar ve hiç uygulanmayan ölçüler için None.
    """
    # Yalnız o ölçünün uygulandığı örnekleri paydaya kat.
    result = {}
    for key in (*RATE_KEYS, *MEAN_KEYS):
        values = [run["metrics"][key] for run in runs if run["metrics"][key] is not None]
        result[key] = mean(values) if values else None
    return result


def rescore_result(result: dict, scenarios_by_id: dict[str, dict]) -> None:
    """Kayıtlı süre, token ve maliyeti koruyarak görüşme ölçümlerini ve ortalamalarını günceller."""
    for run in result["runs"]:
        scenario = scenarios_by_id[run["id"]]
        run["metrics"].update(score_transcript(
            run["transcript"], run["brief"], scenario["expect"], has_background=scenario["background"] is not None,
        ))
    result["aggregate"] = aggregate(result["runs"])


def write_result(path: Path, result: dict) -> None:
    """Model sonucunu UTF-8 JSON dosyasına yazar."""
    write_text(path, json.dumps(result, ensure_ascii=False, indent=2) + "\n")


def render_summary(results: list[dict]) -> str:
    """Uygulanabilir oranların ortalamasını kalite olarak gösterir ve modelleri kalite ile maliyete göre sıralar."""
    rate_keys = ("quality", *RATE_KEYS)
    keys = (*rate_keys, *MEAN_KEYS)
    lines = [
        "# Grilling LLM değerlendirmesi", "",
        "| Model | " + " | ".join(keys) + " |",
        "| --- | " + " | ".join(["---:"] * len(keys)) + " |",
    ]
    rows = []
    for result in results:
        metrics = result["aggregate"]
        rates = [metrics[key] for key in RATE_KEYS if metrics[key] is not None]
        quality = mean(rates) if rates else None
        cost = metrics["cost_usd"]
        sort_key = (-quality if quality is not None else float("inf"), cost if cost is not None else float("inf"))
        rows.append((sort_key, result["model"], metrics | {"quality": quality}))
    for _, model, metrics in sorted(rows, key=lambda row: row[0]):
        values = []
        for key in keys:
            value = metrics[key]
            values.append("—" if value is None else format(value, ".2%" if key in rate_keys else ".2f"))
        lines.append(f"| {model} | " + " | ".join(values) + " |")
    return "\n".join(lines) + "\n"


def publish_scenarios(scenarios: list[dict], results: list[dict]) -> None:
    """Sentetik senaryoları ve yerel ölçümleri Phoenix deneylerine yükler.

    Aynı adlı dataset farklı örnekler içeriyorsa durur. Deneyler daha önce
    hesaplanan sonuçları kullanır, böylece model çağrısı ve ücret tekrarlanmaz.

    Args:
        scenarios: Yerel JSONL senaryoları.
        results: Modellerin yerelde ölçülen görüşmeleri.

    Raises:
        ValueError: Aynı adlı dataset yerel senaryolardan farklıysa.
    """
    from phoenix.client import Client
    from phoenix.client.experiments import run_experiment

    # Karşılaştırmanın koşullarını aynı adlı dataset'te sabitle.
    examples = [
        {"input": {key: value for key, value in row.items() if key != "expect"},
         "output": row["expect"], "metadata": {"id": row["id"]}}
        for row in scenarios
    ]
    client = Client(base_url=config.PHOENIX_URL)
    try:
        dataset = client.datasets.get_dataset(dataset=DATASET_NAME)
    except ValueError as error:
        if str(error) != f"Dataset not found: {DATASET_NAME}":
            raise
        dataset = client.datasets.create_dataset(name=DATASET_NAME, examples=examples)
    else:
        existing = {row["metadata"]["id"]: {key: row[key] for key in ("input", "output", "metadata")} for row in dataset}
        if existing != {row["metadata"]["id"]: row for row in examples}:
            raise ValueError("Phoenix dataset'i yerel grilling örnekleriyle eşleşmiyor.")

    def make_evaluator(key: str):
        """Yerel sonuçtan tek metriği döndüren Phoenix evaluator kurar."""
        def evaluate(output):
            """İlgisiz senaryoların oranını değiştirmeden kayda geçirir."""
            value = output["metrics"][key]
            return {"label": "uygulanmaz"} if value is None else float(value)

        return evaluate

    # Phoenix deneyi yereldeki aynı transcript ve skorları kullanır.
    for result in results:
        by_id = {run["id"]: run for run in result["runs"]}

        def task(input):
            """Sentetik örneğin önceden çalıştırılan görüşmesini döndürür."""
            return by_id[input["id"]]

        run_experiment(
            client=client, dataset=dataset, task=task, experiment_name=result["model"],
            evaluators={key: make_evaluator(key) for key in (*RATE_KEYS, *MEAN_KEYS)},
            experiment_metadata={"model": result["model"]},
        )


def main() -> None:
    """Model adaylarını çalıştırır veya kayıtlı görüşmeleri yeniden puanlar.

    Her iki kipte de yerel sonuç dosyalarını ve karşılaştırma özetini yazar.
    Yeniden puanlama için model anahtarı veya veritabanı bağlantısı gerekmez.

    Raises:
        SystemExit: Argümanlar geçersiz veya seçilen kipin girdileri eksikse.
        OSError: Yerel senaryo ya da sonuç dosyalarına erişilemezse.
    """
    parser = argparse.ArgumentParser(description="Dokuders kurs ajanının grilling LLM adaylarını ölç.")
    parser.add_argument("--models", default="all", help="Yeni görüşmeler için all veya virgülle ayrılmış model kimlikleri")
    parser.add_argument("--rescore", action="store_true", help="Kayıtlı görüşmeleri model çağrısı yapmadan yeniden puanla")
    parser.add_argument("--phoenix", action="store_true", help="Sentetik deney sonuçlarını Phoenix'e ekle")
    args = parser.parse_args()
    if not args.rescore:
        models = config.LLM_CANDIDATES if args.models == "all" else [name.strip() for name in args.models.split(",")]
        if any(model not in config.LLM_PRICES for model in models):
            parser.error("Yalnız fiyatı tanımlı LLM adaylarını seç.")
        if not config.OPENROUTER_API_KEY:
            parser.error("Sahip için OPENROUTER_API_KEY yapılandırılmalı.")

    # Yerel dosyalar Compose içinde /app/evals birimine yazılır.
    root = Path("evals")
    scenarios = [json.loads(line) for line in (root / "grilling_scenarios.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    output_dir = root / "results"
    results = []
    if args.rescore:
        paths = sorted(output_dir.glob("grilling_*.json"))
        if not paths:
            parser.error("Yeniden puanlanacak grilling_*.json dosyası bulunamadı.")
        scenarios_by_id = {scenario["id"]: scenario for scenario in scenarios}
        for path in paths:
            result = json.loads(path.read_text(encoding="utf-8"))
            rescore_result(result, scenarios_by_id)
            results.append(result)
        for path, result in zip(paths, results, strict=True):
            write_result(path, result)
    else:
        output_dir.mkdir(parents=True, exist_ok=True)
        with psycopg.connect(config.get_pg_dsn(), autocommit=True) as conn:
            learner_id = get_owner_id(conn)
            for model in models:
                ctx = LearnerContext(learner_id, "owner", None, model, config.OPENROUTER_API_KEY)
                runs = [run_scenario(conn, ctx, scenario) for scenario in scenarios]
                result = {"model": model, "runs": runs, "aggregate": aggregate(runs)}
                results.append(result)
                slug = model.replace("/", "-").replace(".", "-")
                write_result(output_dir / f"grilling_{slug}.json", result)

    # İsteğe bağlı yüklemeden önce yerel raporları tamamla.
    write_text(output_dir / "grilling_summary.md", render_summary(results))
    if args.phoenix:
        publish_scenarios(scenarios, results)


if __name__ == "__main__":
    main()
