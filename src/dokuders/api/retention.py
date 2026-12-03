"""Ziyaretçi kayıtlarını oturum anahtarına gerek duymadan süre dolunca temizler."""

import asyncio
import logging
from datetime import timedelta

import psycopg
from starlette.concurrency import run_in_threadpool

from dokuders import config, memory
from dokuders.api.lessons import discard_reflections
from dokuders.db import repo

logger = logging.getLogger(__name__)


def purge_stale_visitors() -> None:
    """Yedi gündür görülmeyen ziyaretçileri, rotalarını, modellerini ve thread'lerini siler.

    Listeyi aldıktan sonra silme anında ziyaretçinin yaşını satır kilidiyle
    yeniden denetler. Store ve checkpoint temizliği başarısız olursa SQL
    silmesi geri alınır, böylece bir sonraki tarama aynı kaydı yeniden dener.
    Bir ziyaretçinin hatası diğer ziyaretçilerin temizliğini durdurmaz.
    """
    ttl = timedelta(days=config.VISITOR_TTL_DAYS)
    with psycopg.connect(config.get_pg_dsn(), autocommit=True) as conn:
        for learner_id in repo.stale_visitor_ids(conn, ttl):
            try:
                with conn.transaction():
                    try:
                        thread_ids = repo.delete_learner(conn, learner_id, older_than=ttl)
                    except LookupError:
                        continue
                    memory.delete_learner_memory(memory.get_store(), learner_id)
                    memory.delete_learner_threads(memory.get_visitor_checkpointer(), thread_ids)
                discard_reflections(learner_id)
            except Exception as error:
                logger.warning("Ziyaretçi temizliği tamamlanamadı (%s).", type(error).__name__)


async def visitor_retention_loop() -> None:
    """Başlangıçta ve sonrasında saatte bir tarar, bağlantı hatasını bir sonraki saate bırakır."""
    while True:
        try:
            await run_in_threadpool(purge_stale_visitors)
        except Exception as error:
            logger.warning("Ziyaretçi temizliği taraması tamamlanamadı (%s).", type(error).__name__)
        await asyncio.sleep(3600)
