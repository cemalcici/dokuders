"""Onaylanan kursun genel dokümanlarını ihtiyaç oldukça embedding dizinine ekler."""

import asyncio
import logging
from collections.abc import Callable
from functools import partial
from time import monotonic, sleep
from uuid import uuid4

import psycopg

from dokuders import config
from dokuders.api.learner import LearnerContext
from dokuders.db import repo
from dokuders.lessons.schemas import ScopeReport
from dokuders.rag.ingest import fetch_page_via_mcp, ingest_markdown
from dokuders.rag.store import get_embeddings, get_vectorstore

logger = logging.getLogger(__name__)


def ingest_course_pages(ctx: LearnerContext, course_id: int, progress: Callable[[str, str], None]) -> bool:
    """Modülleri sırayla yükler ve tüm sayfaları hazır olan modülleri damgalar."""
    with psycopg.connect(config.get_pg_dsn(), autocommit=True) as conn:
        tree = repo.get_course_tree(conn, ctx.learner_id, course_id, cipher=ctx.cipher)
        if tree["status"] not in {"active", "completed"}:
            raise ValueError("Yalnız onaylanan kursun sayfaları yüklenebilir.")
        report = ScopeReport.model_validate(tree["scope_report"])
        titles = {page.url: page.title for item in report.covered for page in item.pages}
        source = tree["brief"]["source_slug"]
        model = tree["embedding_model"]
        pending = [module for module in tree["modules"] if module["ingested_at"] is None]
        pages = dict.fromkeys(url for module in pending for url in module["page_urls"])
        embeddings = None
        if pages:
            if ctx.kind == "visitor":
                embeddings = get_embeddings(model, api_key=ctx.api_key)
                conn.execute(
                    "INSERT INTO langchain_pg_collection (uuid, name) VALUES (%s, %s) ON CONFLICT (name) DO NOTHING",
                    (uuid4(), model),
                )
            else:
                embeddings = get_vectorstore(model, model).embeddings
        ingest = partial(
            ingest_markdown, source=source, model=model,
            heading_prefix=config.HEADING_PREFIX, embeddings=embeddings,
        )
        results = {}
        for module in pending:
            for url in module["page_urls"]:
                if url not in results:
                    results[url] = _ingest_page(
                        conn, model, url, ingest, progress, titles[url], len(results) + 1, len(pages),
                    )
            if all(results[url] for url in module["page_urls"]):
                repo.mark_module_ingested(conn, ctx.learner_id, module["id"])
        if all(results.values()):
            progress("ingestion", "Hazır")
            return True
        return False


def _ingest_page(conn, model: str, url: str, ingest, progress, title: str, position: int, total: int) -> bool:
    """Paylaşılan collection'da sayfayı denetler ve yoksa içeriğini yükler."""
    try:
        # İki ziyaretçi aynı sayfayı seçerse yalnız ilki sağlayıcıya ödeme yapar.
        # Yükleyicinin yazma kilidinden farklı anahtar kullan, ayrı bağlantısı beklemesin.
        key = f"lazy:{model}:{url}"
        deadline = monotonic() + 30
        with conn.transaction():
            while monotonic() < deadline:
                if conn.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", (key,),
                ).fetchone()[0]:
                    break
                sleep(max(0, min(0.25, deadline - monotonic())))
            else:
                logger.warning("Belge sayfası yükleme kilidi zaman aşımına uğradı: %s", url)
                return False
            if _page_present(conn, model, url):
                return True
            progress("ingestion", f"Sayfa yükleniyor ({position}/{total}): {title}")
            markdown = asyncio.run(fetch_page_via_mcp(url))
            if ingest(markdown, url) > 0:
                return True
    except Exception:
        # Sağlayıcı veya MCP hata metni özel veri taşıyabilir, yalnız genel URL'yi kaydet.
        logger.warning("Belge sayfası yüklenemedi: %s", url)
        return False
    logger.warning("Belge sayfası boş: %s", url)
    return False


def _page_present(conn, model: str, url: str) -> bool:
    """Üretim collection'ında URL metadata'sıyla en az bir chunk arar."""
    return conn.execute(
        """
        SELECT 1 FROM langchain_pg_embedding AS e
        JOIN langchain_pg_collection AS c ON c.uuid = e.collection_id
        WHERE c.name = %s AND e.cmetadata->>'url' = %s LIMIT 1
        """,
        (model, url),
    ).fetchone() is not None
