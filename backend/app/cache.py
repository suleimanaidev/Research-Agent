"""
cache.py — Research caching, deduplication & idempotency.

When a user submits a research request, we compute a deterministic cache key
from the normalized inputs. If a valid (non-expired) report exists for that
key, we return it instead of re-running the whole LangGraph workflow (which
would re-call the LLM, Tavily, OpenAlex, and Qdrant).

Cache key inputs:
  - Normalized research topic
  - Research mode (use_web_search override)
  - Provider + active model (so switching models invalidates the cache)

Normalization:
  - Strip leading/trailing whitespace
  - Collapse repeated whitespace
  - Lowercase (so "AI in Healthcare" == "ai in healthcare")

Expiration is configurable via settings.report_cache_ttl_hours.
"""

import hashlib
import re

from app.config import settings


def normalize_topic(topic: str) -> str:
    """Normalize a topic: strip + collapse whitespace + lowercase."""
    topic = (topic or "").strip()
    topic = re.sub(r"\s+", " ", topic)
    return topic.lower()


def _active_model() -> str:
    """Return the model name for the currently selected provider."""
    provider = settings.provider.strip().lower()
    if provider == "groq":
        return settings.groq_model
    if provider == "openai":
        return settings.openai_model
    if provider == "deepseek":
        return settings.deepseek_model
    return settings.gemini_model


def make_cache_key(topic: str, use_web_search) -> str:
    """
    Build a deterministic cache key from the normalized research inputs.

    The key changes if the topic, search mode, or provider/model changes —
    so genuinely different research requests never collide.
    """
    normalized = normalize_topic(topic)
    raw = "|".join([
        normalized,
        str(use_web_search),
        settings.provider.strip().lower(),
        _active_model(),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_expired(created_at: str, ttl_hours: int) -> bool:
    """Return True if the given ISO timestamp is older than ttl_hours."""
    from datetime import datetime, timedelta

    try:
        created = datetime.fromisoformat(created_at)
    except ValueError:
        return True  # unparseable → treat as expired (safe)

    return datetime.utcnow() - created > timedelta(hours=ttl_hours)
