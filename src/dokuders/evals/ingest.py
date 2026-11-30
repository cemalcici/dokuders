"""F05 corpus sayfalarını cache üzerinden seçilen modele ve varyanta yükler."""

import argparse
import asyncio
import json
import logging

from dokuders.config import EMBEDDING_CANDIDATES
from dokuders.evals import EVALS_DIR, cache_path, collection_name, write_text
from dokuders.rag.ingest import fetch_page_via_mcp, ingest_markdown

logger = logging.getLogger(__name__)


async def ingest_corpus(pages: list[dict], model: str, heading_prefix: bool) -> None:
    """Cache'i doldurur ve okunabilen sayfaları F05 collection'ına yükler.

    Aynı Markdown'ı bütün adaylar paylaşır. MCP veya dizinleme hatası alan
    sayfa atlanır. İşlenen sayfaların durumları ve toplamları gösterilir.

    Args:
        pages: Corpus manifestindeki sıralı sayfalar.
        model: Sayfaların embedding modeli.
        heading_prefix: Başlık yolunu chunk metnine ekler.

    Raises:
        OSError: Cache dosyası okunamaz veya yazılamazsa.
    """
    target = collection_name(model, "prefix" if heading_prefix else "base")
    ok = 0
    for page in pages:
        url = page["url"]
        path = cache_path(url)
        # Dosya yoksa sayfayı MCP'den al. Sonraki modeller aynı metni kullanır.
        try:
            markdown = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            try:
                markdown = await fetch_page_via_mcp(url)
            except Exception as error:
                logger.warning("MCP sayfası atlandı: %s (%s)", url, error)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text(path, markdown)

        # Sayfa başına chunk'ları tek embedding grubu olarak yükle.
        try:
            count = ingest_markdown(markdown, url, page["source"], model=model, collection=target,
                                    heading_prefix=heading_prefix)
        except Exception as error:
            logger.warning("Sayfa dizinlenemedi: %s (%s)", url, error)
            continue
        if not count:
            logger.warning("Sayfa hiç chunk üretmedi: %s", url)
            continue
        ok += 1
        logger.info("%s: %s (%d chunk)", target, url, count)
    print(f"{target}: {ok} başarılı, {len(pages) - ok} başarısız")


def main() -> None:
    """Komut satırındaki model ve varyantla corpus'u yükler.

    Açık model seçimi, varsayılan üretim collection'ına yanlışlıkla
    ölçüm verisi yazılmasını önler.

    Raises:
        OSError: Corpus veya cache dosyalarına erişilemezse.
    """
    # Argümanları ve corpus'u yüklemeden önce doğrula.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, choices=EMBEDDING_CANDIDATES)
    parser.add_argument("--heading-prefix", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    # MCP ve embedding çağrılarını seçili collection'a yönlendir.
    pages = json.loads((EVALS_DIR / "corpus.json").read_text(encoding="utf-8"))
    asyncio.run(ingest_corpus(pages, args.model, args.heading_prefix))


if __name__ == "__main__":
    main()
