import os

EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "openai/text-embedding-3-small")
LLM_MODEL = os.getenv("LLM_MODEL", "anthropic/claude-haiku-5.5")
MCP_URL = os.getenv("MCP_URL", "http://mcp:8001/mcp")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")


def get_pg_dsn() -> str:
    dsn = os.getenv("PG_DSN")
    if not dsn:
        raise KeyError("PG_DSN")
    return dsn
