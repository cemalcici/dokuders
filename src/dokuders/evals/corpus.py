"""MCP içindekilerinden F05 ders kapsamına giren sayfaları seçer."""

import asyncio
import json
from collections import Counter
from urllib.parse import urlsplit

from dokuders.evals import EVALS_DIR, write_text
from dokuders.rag.ingest import call_mcp_tool

# Otomatik API referansındaki binlerce benzer imza sayfası ders içeriğine gürültü katar.
CORPUS = [
    {"source": "dbt", "toc_url": "https://docs.getdbt.com", "sections": ("Docs",)},
    {"source": "pyspark", "toc_url": "https://spark.apache.org/docs/latest/api/python/",
     "sections": ("getting_started", "user_guide", "tutorial", "development", "migration_guide")},
    {"source": "airflow", "toc_url": "https://airflow.apache.org/docs/apache-airflow/stable/",
     "sections": ("core-concepts", "authoring-and-scheduling", "tutorial")},
]


def includes_page(spec: dict, entry: dict) -> bool:
    """Kaynak kapsamına bölüm yolu veya özel URL kuralıyla karar verir."""
    path = urlsplit(entry["url"]).path
    if spec["source"] == "dbt":
        return "/docs/build/" in path
    section = entry["section"]
    if spec["source"] == "airflow" and section == "" and path.endswith("/best-practices.html"):
        return True
    return any(section == root or section.startswith(f"{root} > ") for root in spec["sections"])


async def build_corpus() -> list[dict]:
    """Her kaynak için TOC sayfalarını özgün sırasıyla toplar.

    Boş query, get_toc'un bölüm özetinden liste moduna geçmesini sağlar.
    Toplam eşleşme sayısını denetlemek eksik TOC ile ölçüm yapılmasını önler.

    Returns:
        Kaynak, URL ve başlık taşıyan tekil sayfa kayıtları.

    Raises:
        RuntimeError: MCP yanıtı hata, eksik liste veya boş kaynak bildirirse.
    """
    pages = []
    for spec in CORPUS:
        # shortcut: TOC tek yanıtla alınır. Kaynaklar 10.000 kaydı aşarsa MCP'ye sayfalama ekle.
        toc = await call_mcp_tool("get_toc", url=spec["toc_url"], query="", limit=10000)
        entries = toc["entries"]
        source = spec["source"]
        if len(entries) != toc["total_matches"]:
            raise RuntimeError(f"Incomplete TOC: {source}")

        # Aynı URL birden çok kez geçerse ilk TOC konumunu koru.
        seen = set()
        for entry in entries:
            url = entry["url"]
            if url not in seen and includes_page(spec, entry):
                seen.add(url)
                pages.append({"source": source, "url": url, "title": entry["title"]})
        if not seen:
            raise RuntimeError(f"No matching corpus pages: {source}")
    return pages


def main() -> None:
    """Corpus listesini yazar ve kaynak başına sayfa sayısını gösterir.

    Sayfaları yazmadan önce bütün kaynakları toplamak yarım bir corpus'un
    sonraki adımlarca tam veri sayılmasını önler.

    Raises:
        RuntimeError: Bir kaynağın TOC listesi tamamlanamazsa.
        OSError: Çıktı dizini veya corpus dosyası yazılamazsa.
    """
    # Önce bütün kaynakların seçimini tamamla.
    pages = asyncio.run(build_corpus())
    EVALS_DIR.mkdir(parents=True, exist_ok=True)
    # Girdi dosyasını sonraki komutlarla paylaş ve sayımları terminalde göster.
    write_text(EVALS_DIR / "corpus.json", json.dumps(pages, ensure_ascii=False, indent=2) + "\n")
    for source, count in Counter(page["source"] for page in pages).items():
        print(f"{source}: {count} sayfa")


if __name__ == "__main__":
    main()
