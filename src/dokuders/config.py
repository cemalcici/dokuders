"""API, MCP istemcisi ve RAG katmanı için ortam değişkenlerini okur."""

import os

# F03 başlangıç modelleri, ölçümlerde kodu değiştirmeden denenebilsin diye ortamdan seçilir.
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "openai/text-embedding-3-small")
LLM_MODEL = os.getenv("LLM_MODEL", "anthropic/claude-haiku-5.5")
# Varsayılan adres Compose servis adını kullanır, yerel çalışma adresi ortamdan verilebilir.
MCP_URL = os.getenv("MCP_URL", "http://mcp:8001/mcp")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")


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
