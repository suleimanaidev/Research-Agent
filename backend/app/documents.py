"""
documents.py — Document upload + ingestion into the Qdrant knowledge base.

WHAT THIS DOES:
  Takes an uploaded file (PDF / TXT / MD / CSV / JSON), extracts its text,
  splits it into chunks, embeds each chunk with a local sentence-transformer
  model, and stores the vectors in the Qdrant collection configured in .env.

  This is the "write" side of the RAG pipeline. The "read" side is the
  kb_search node in agent.py, which queries the same collection during
  research.

CONNECTION TO THE REST OF THE APP:
  - Uses the SAME embedding model as agent.py (all-MiniLM-L6-v2, 384 dims)
  - Uses the SAME collection (settings.qdrant_collection, default user_knowledge_base)
  - The collection is created automatically if it does not exist yet
"""

import io
import logging
import uuid

from fastapi import HTTPException

from app.config import settings

logger = logging.getLogger(__name__)

# The local embedding model — must match the one used in agent.py's kb_search.
EMBEDDING_MODEL = "all-MiniLM-L6-v2"
VECTOR_SIZE = 384  # all-MiniLM-L6-v2 produces 384-dimensional vectors

# Allowed text-based extensions (plus PDF)
TEXT_EXTENSIONS = {"txt", "md", "markdown", "csv", "json", "py", "html", "htm", "log"}

# Module-level cache so we don't reload the embedding model on every upload
_embeddings = None


def _get_embeddings():
    """Return a cached HuggingFaceEmbeddings instance (loaded lazily)."""
    global _embeddings
    if _embeddings is None:
        from langchain_huggingface import HuggingFaceEmbeddings
        logger.info(f"Loading embedding model: {EMBEDDING_MODEL}")
        _embeddings = HuggingFaceEmbeddings(model_name=EMBEDDING_MODEL)
    return _embeddings


def _get_client():
    """Return a QdrantClient for the configured cluster."""
    from qdrant_client import QdrantClient

    if not settings.qdrant_url:
        raise HTTPException(
            status_code=503,
            detail="Qdrant is not configured — set QDRANT_URL in .env",
        )
    return QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key)


def ensure_collection(client) -> str:
    """
    Create the configured Qdrant collection if it does not already exist.

    Returns the collection name.
    """
    from qdrant_client.http import models as qmodels

    name = settings.qdrant_collection

    if not client.collection_exists(name):
        client.create_collection(
            collection_name=name,
            vectors_config=qmodels.VectorParams(
                size=VECTOR_SIZE,
                distance=qmodels.Distance.COSINE,
            ),
        )
        logger.info(f"Created Qdrant collection: {name}")
    return name


def _extract_text(filename: str, data: bytes) -> str:
    """Extract plain text from a file's bytes based on its extension."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    if ext == "pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise HTTPException(
                status_code=500,
                detail="PDF support requires the 'pypdf' package",
            )
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n\n".join(pages)

    if ext in TEXT_EXTENSIONS:
        return data.decode("utf-8", errors="replace")

    # Unknown extension — try to decode as text, otherwise reject
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type: .{ext or '(none)'} (use PDF, TXT, MD, CSV, JSON)",
        )


def ingest_file(filename: str, data: bytes) -> dict:
    """
    Chunk + embed + upsert an uploaded file into Qdrant.

    Returns a summary dict: {filename, chunks, collection}.
    """
    from langchain_text_splitters import RecursiveCharacterTextSplitter
    from qdrant_client.http import models as qmodels

    text = _extract_text(filename, data)
    if not text.strip():
        raise HTTPException(status_code=400, detail="No text could be extracted from this file")

    # Split into overlapping chunks (better retrieval context)
    splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=200)
    chunks = splitter.split_text(text)
    if not chunks:
        raise HTTPException(status_code=400, detail="File produced no text chunks")

    logger.info(f"Embedding {len(chunks)} chunk(s) from {filename!r}...")
    vectors = _get_embeddings().embed_documents(chunks)

    client = _get_client()
    collection = ensure_collection(client)

    # Use deterministic point IDs (uuid5 from filename + chunk index) so that
    # re-uploading the same file overwrites its existing chunks instead of
    # duplicating them. (Avoids needing a payload index for delete-by-filter.)
    points = [
        qmodels.PointStruct(
            id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{filename}:{i}")),
            vector=vectors[i],
            payload={
                "chunk_text": chunks[i],
                "source": filename,
                "chunk_index": i,
            },
        )
        for i in range(len(chunks))
    ]

    client.upsert(collection_name=collection, points=points)
    logger.info(f"Saved {len(chunks)} chunk(s) from {filename!r} → collection {collection!r}")

    return {
        "filename": filename,
        "chunks": len(chunks),
        "collection": collection,
    }


def list_documents() -> list:
    """
    Return a summary of the documents currently stored in Qdrant.

    Each entry: {source, chunks}.
    """
    from qdrant_client import QdrantClient

    if not settings.qdrant_url:
        return []

    client = QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key)
    name = settings.qdrant_collection

    if not client.collection_exists(name):
        return []

    # Count chunks grouped by source using a scroll over all points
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
        for p in points:
            src = (p.payload or {}).get("source", "unknown")
            counts[src] = counts.get(src, 0) + 1
        if next_offset is None:
            break
        offset = next_offset

    return [
        {"source": src, "chunks": n}
        for src, n in sorted(counts.items())
    ]
