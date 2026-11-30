"""Yerel F05 deney JSON'larını karşılaştırılabilir bir Markdown tablosuna dönüştürür."""

import json

from dokuders.evals import EVALS_DIR, write_text
from dokuders.evals.run import MEAN_KEYS, THRESHOLD_SCOPE, metric_cell

METRIC_LABELS = ("Recall@5", "MRR@10", "Evidence@5", "Bağlam (karakter)")
THRESHOLD_KEYS = ("threshold", "answerable_rate", "unanswerable_rate", "balanced_accuracy")


def render_summary(results: list[dict]) -> str:
    """Deneyleri, kaynak metriklerini ve eşik oranlarını tek tabloya yazar.

    Tüm deneylerde görülen kaynaklar aynı sütunlara yerleştirilir.
    Böylece herhangi bir kaynakta ölçüm eksikse hücresi boş gösterilebilir.

    Args:
        results: Yerel sonuç dosyalarından okunan deneyler.

    Returns:
        Deney tablosu ve bağlam ölçümüyle ilgili notlar.
    """
    # Genel ölçümleri ilk grupta tut ve diğer kaynakları sıralı göster.
    sources = ["overall", *sorted({key for result in results for key in result["aggregates"]} - {"overall"})]
    labels = ["Model", "Varyant", "Arama", "Parent"]
    labels.extend(f"{source} {metric}" for source in sources for metric in METRIC_LABELS)
    labels.extend(["Eşik", f"Cevaplanabilir doğru ({THRESHOLD_SCOPE})",
                   f"Cevaplanamaz doğru ({THRESHOLD_SCOPE})", f"Balanced accuracy ({THRESHOLD_SCOPE})"])
    rows = [labels, ["---"] * len(labels)]

    # JSON'ların kaynak kapsamı değişse de sütun sırasını sabit tut.
    for result in results:
        config = result["config"]
        cells = [config["model"], config["variant"], config["search"], "Evet" if config["parent"] else "Hayır"]
        for source in sources:
            values = result["aggregates"].get(source, {})
            cells.extend(metric_cell(key, values.get(key)) for key in MEAN_KEYS)
        threshold = result["threshold"] or {}
        cells.extend(metric_cell(key, threshold.get(key)) for key in THRESHOLD_KEYS)
        rows.append(cells)
    table = "".join("| " + " | ".join(row) + " |\n" for row in rows)
    return (
        table
        + "\nPrefix varyantı başlık yolunu başlıklı her chunk'ta tekrarlar ve `context_chars` değerini artırır.\n"
        + "Parent bağlamı aynı sayfada aynı başlık yoluna sahip bölümleri birleştirir.\n"
    )


def main() -> None:
    """Sonuç dizinindeki JSON dosyalarından summary.md dosyasını üretir.

    Dosya sırası sabit kalır, böylece aynı deneyler tekrar raporlandığında
    satırların yeri değişmez.

    Raises:
        FileNotFoundError: Raporlanacak deney bulunamazsa.
        OSError: Sonuç dosyaları okunamaz veya rapor yazılamazsa.
    """
    directory = EVALS_DIR / "results"
    paths = sorted(directory.glob("*.json"))
    if not paths:
        raise FileNotFoundError(f"Deney sonucu bulunamadı: {directory}")

    # Bir rapor satırı için her JSON'daki yapılandırmayı ve ölçümleri kullan.
    results = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    path = directory / "summary.md"
    write_text(path, render_summary(results))
    print(path)


if __name__ == "__main__":
    main()
