"""F05 dataset'ini Phoenix'e yükler ve aynı retrieval ile bir deney çalıştırır."""

from collections.abc import Callable

from dokuders.config import PHOENIX_URL
from dokuders.evals.run import SCORE_KEYS, score_retrieval

DATASET_NAME = "dokuders-retrieval-v1"


def make_evaluator(key: str) -> Callable:
    """Phoenix için verilen metriği hesaplayan cevaba duyarlı evaluator döndürür."""

    def evaluate_metric(output, expected, metadata):
        """Cevaplanabilir satırı puanlar, kapsam dışı satıra sayısal puan vermez."""
        if not metadata["answerable"]:
            return {"label": "kapsam dışı"}
        return score_retrieval(output["urls"], output["context"], expected["expected_url"],
                               expected["evidence"])[key]

    return evaluate_metric


def publish_experiment(rows: list[dict], config: dict, retrieval: Callable[[str], dict]) -> None:
    """Sabit adlı Phoenix dataset'inde seçilen retrieval deneyini kaydeder.

    Dataset varsa içeriğini yerel satırlarla karşılaştırır. Aksi halde
    farklı bir soru setinin sonucunu karşılaştırılabilir diye kaydedebiliriz.

    Args:
        rows: Yerel JSONL dataset'inin satırları.
        config: Model, varyant, arama yöntemi ve parent seçimi.
        retrieval: Yerel ölçümle aynı retrieval işlevi.

    Raises:
        httpx.HTTPError: Phoenix erişimi veya deney kaydı başarısızsa.
        ValueError: Aynı adlı dataset'in içeriği yerel örneklerden farklıysa.
    """
    from phoenix.client import Client
    from phoenix.client.experiments import run_experiment

    examples = [
        {"input": {"question": row["question"], "source": row["source"]},
         "output": {"expected_url": row["expected_url"], "evidence": row["evidence"]},
         "metadata": {"answerable": row["answerable"], "id": row["id"]}}
        for row in rows
    ]
    client = Client(base_url=PHOENIX_URL)
    # SDK, ada göre aramada eksik kaydı ValueError ile bildirir.
    try:
        dataset = client.datasets.get_dataset(dataset=DATASET_NAME)
    except ValueError as error:
        if str(error) != f"Dataset not found: {DATASET_NAME}":
            raise
        dataset = client.datasets.create_dataset(name=DATASET_NAME, examples=examples)
    else:
        existing = {example["metadata"]["id"]: {key: example[key] for key in ("input", "output", "metadata")}
                    for example in dataset}
        if existing != {example["metadata"]["id"]: example for example in examples}:
            raise ValueError(f"Phoenix dataset differs from local dataset.jsonl: {DATASET_NAME}")

    def task(input):
        """Phoenix örneğinin sorusunu yerel ölçümdeki retriever ile çalıştırır."""
        return retrieval(input["question"])

    # Deney adı ve metadata, Phoenix tablosunda aynı koşulları bulmayı sağlar.
    name = f"{config['model']} | {config['variant']} | {config['search']}"
    if config["parent"]:
        name += "+parent"
    run_experiment(client=client, dataset=dataset, task=task, experiment_name=name,
                   evaluators={key: make_evaluator(key) for key in SCORE_KEYS},
                   experiment_metadata=config)
