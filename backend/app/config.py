"""
config.py — Application settings using Pydantic Settings.

Single source of truth for all configuration. Pydantic reads values from
environment variables or the backend/.env file automatically.

LLM PROVIDER REGISTRY:
    The active LLM is selected with the PROVIDER key:
        "gemini"  → Google Gemini   (uses GEMINI_API_KEY)
        "groq"    → Groq            (uses GROQ_API_KEY)
        "openai"  → OpenAI          (uses OPENAI_API_KEY)

    Only the key for the SELECTED provider is required at startup; the
    others are optional. Each provider has its own default model name.

USAGE:
    from app.config import settings
    print(settings.provider)
    print(settings.llm_model_for_provider)
"""

from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """All configurable values for the Agentic Research Assistant."""

    # ── LLM provider registry ────────────────────────────────────────────────
    provider: str = "gemini"
    # One of: "groq" | "openai" | "gemini". Selects which LLM the agent uses.

    # ── Provider API keys (only the selected provider's key is required) ─────
    google_api_key: str = Field(
        "",
        validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    )
    groq_api_key: str = ""
    openai_api_key: str = ""
    deepseek_api_key: str = ""

    # ── Per-provider model names ─────────────────────────────────────────────
    gemini_model: str = "gemini-3.8-flash"
    groq_model: str = "qwen/qwen3.8-27b"
    openai_model: str = "gpt-4o-mini"
    deepseek_model: str = "deepseek-chat"

    # ── Web search ───────────────────────────────────────────────────────────
    tavily_api_key: str = ""
    # Empty string = not configured. The web_search node logs a warning.

    # ── Qdrant knowledge base (optional) ─────────────────────────────────────
    qdrant_url: str = ""
    # Empty string = no knowledge base. The kb_search node skips gracefully.

    qdrant_api_key: str = ""
    qdrant_collection: str = "user_knowledge_base"

    # ── Report export directory (Level 1: laptop file control) ───────────────
    export_dir: str = Field(
        default_factory=lambda: str(Path.home() / "Downloads"),
        description=(
            "Where the agent saves exported report files. Defaults to the OS "
            "Downloads folder. Relative paths resolve under backend/; absolute "
            "paths are used as-is."
        ),
    )

    # ── Database settings ─────────────────────────────────────────────────────
    db_path: str = "research_history.db"
    # Relative path — resolves to backend/research_history.db when uvicorn
    # is launched from the backend/ directory.

    # ── Cache settings ────────────────────────────────────────────────────────
    cache_enabled: bool = True
    # When True, identical research requests are served from cache (no LLM/
    # search calls) until the cache entry expires.

    report_cache_ttl_hours: int = 24
    # How long a completed report is considered fresh (24h = 1 day).

    tavily_cache_ttl_hours: int = 24
    openalex_cache_ttl_hours: int = 168   # 7 days

    # ── Server settings ───────────────────────────────────────────────────────
    port: int = 8000

    # ── Pydantic config ───────────────────────────────────────────────────────
    model_config = {
        "env_file": ".env",            # Read from .env file in the working directory
        "env_file_encoding": "utf-8",
        "extra": "ignore",             # Ignore extra env vars we don't know about
    }


# Module-level singleton — import this in other files
settings = Settings()
