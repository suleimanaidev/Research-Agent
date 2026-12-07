"""
documents.py — Read-only helpers for the Qdrant knowledge base.

The research agent uses the configured embedding model to search existing
knowledge-base entries. Document ingestion is intentionally not exposed by the
application.
"""

import logging

from app.config import settings

logger = logging.getLogger(__name__)

# Keep this model aligned with the vectors already stored in Qdrant.
EMBEDDING_MODEL = "all-MiniLM-L6-v2"

# Module-level cache so the embedding model is loaded only once.
_embeddings = None


def _get_embeddings():
    """Return a cached HuggingFaceEmbeddings instance (loaded lazily)."""
    global _embeddings
    if _embeddings is None:
        from langchain_huggingface import HuggingFaceEmbeddings
        logger.info(f"Loading embedding model: {EMBEDDING_MODEL}")
        _embeddings = HuggingFaceEmbeddings(model_name=EMBEDDING_MODEL)
    return _embeddings


def list_documents() -> list:
    """Return a summary of documents currently stored in Qdrant."""
    from qdrant_client import QdrantClient

    if not settings.qdrant_url:
        return []

    client = QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key)
    name = settings.qdrant_collection

    if not client.collection_exists(name):
        return []

    counts: dict[str, int] = {}
    offset = None
    while True:
        result = client.scroll(
            collection_name=name,
            limit=256,
            offset=offset,
            with_payload=["source"],
            with_vectors=False,
        )
        points, next_offset = result[0], result[1]
        for point in points:
            source = (point.payload or {}).get("source", "unknown")
            counts[source] = counts.get(source, 0) + 1
        if next_offset is None:
            break
        offset = next_offset

    return [
        {"source": source, "chunks": count}
        for source, count in sorted(counts.items())
    ]
