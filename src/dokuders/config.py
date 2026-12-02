"""API, MCP istemcisi ve RAG katmanı için ortam değişkenlerini okur."""

import os

# F05 örneklem içi ölçümünde 45 cevaplanabilir ve 15 cevaplanamaz Türkçe soru kullanıldı.
# Vektör MRR@10 sırası: Qwen 0.917, bge-m3 0.865, e5 0.845, te3-small 0.770.
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "qwen/qwen3-embedding-8b")
# Başlık ön eki MRR@10 ve Evidence@5 değerlerini 0.917/0.956'dan 0.941/0.978'e çıkardı.
# Parent-document aynı Evidence@5 için 2.2 kat bağlam gerektirdiği için elendi.
# Türkçe sorular İngilizce belgelerle az terim paylaştığı için hibrit RRF elendi (0.840/0.778).
HEADING_PREFIX = True
# 0.30 eşiğinde 45/45 cevaplanabilir soru geçer, 13/15 cevaplanamaz soru LLM'den önce elenir.
# En uzak cevaplanabilir soru 0.276'da, cevaplanamazların çoğu 0.31 ve üzerinde.
# Prompt ikinci ret katmanıdır. Eşikte yanlışlıkla elenen soruya ikinci şans yoktur.
DISTANCE_THRESHOLD = float(os.getenv("DISTANCE_THRESHOLD", "0.30"))
EMBEDDING_CANDIDATES = [
    "baai/bge-m3",
    "intfloat/multilingual-e5-large",
    "qwen/qwen3-embedding-8b",
    "openai/text-embedding-3-small",
]
# Modeller bu sorgu ve belge prefix'leriyle eğitildi. Adil kıyas için aynı biçimi kullan.
EMBEDDING_PREFIXES = {
    "baai/bge-m3": ("", ""),
    "intfloat/multilingual-e5-large": ("query: ", "passage: "),
    "qwen/qwen3-embedding-8b": (
        "Instruct: Given a question in Turkish, retrieve English documentation passages that answer it\nQuery: ",
        "",
    ),
    "openai/text-embedding-3-small": ("", ""),
}
LLM_MODEL = os.getenv("LLM_MODEL", "anthropic/claude-haiku-5.5")
REFLECTOR_LLM_MODEL = os.getenv("REFLECTOR_LLM_MODEL", LLM_MODEL)
# F07 grilling ölçümünde (evals/results/grilling_summary.md) adaylar.
LLM_CANDIDATES = [
    "anthropic/claude-sonnet-5.5",
    "anthropic/claude-haiku-5.5",
    "openai/gpt-5.6-luna",
    "google/gemini-3.5-flash-lite",
    "deepseek/deepseek-v4.1-flash",
]
# Ölçümde bütün kalite kontrollerini geçenler. Haiku seviye dayanağını (özgeçmiş yokken
# "beyan") yanlış yazdı, Gemini kapsam sorusunu atladı; ikisi seçilemez. İlk eleman varsayılan:
# Cemal'in kararıyla (2026-12-03) maliyet için Luna; Sonnet daha hızlı ama yaklaşık 8-10 kat pahalı.
ALLOWED_LLMS = [
    "openai/gpt-5.6-luna",
    "anthropic/claude-sonnet-5.5",
    "deepseek/deepseek-v4.1-flash",
]
# Sahibin kurs ajanı modeli: ortam değişkeni yoksa listedeki varsayılan.
COURSE_LLM_MODEL = os.getenv("COURSE_LLM_MODEL", ALLOWED_LLMS[0])
# OpenRouter fiyatları, 2026-12-01
LLM_PRICES = {
    "anthropic/claude-sonnet-5.5": (2.00, 10.00),
    "anthropic/claude-haiku-5.5": (0.10, 0.50),
    "openai/gpt-5.6-luna": (0.20, 1.20),
    "google/gemini-3.5-flash-lite": (0.30, 2.50),
    "deepseek/deepseek-v4.1-flash": (0.05, 0.57),
}
# Varsayılan adres Compose servis adını kullanır, yerel çalışma adresi ortamdan verilebilir.
MCP_URL = os.getenv("MCP_URL", "http://mcp:8001/mcp")
PHOENIX_URL = os.getenv("PHOENIX_URL", "http://phoenix:6006")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
VISITOR_TTL_DAYS = 7


def get_pg_dsn() -> str:
    """PostgreSQL bağlantı adresini kullanım anında okur ve eksikse KeyError verir.

    F01 healthcheck'i ve F02 lifespan'ı, eksik bağlantı ayarını modül
    import edilirken çökmeden kendi hata yollarında ele alabilir.

    Returns:
        Ortamda tanımlı PostgreSQL bağlantı adresi.

    Raises:
        KeyError: PG_DSN tanımsız veya boşsa.
    """
    dsn = os.getenv("PG_DSN")
    # Eksik ayarı psycopg bağlantısı açılmadan çağırana bildir.
    if not dsn:
        raise KeyError("PG_DSN")
    return dsn
