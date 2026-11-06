"""
api.py — API endpoint implementations for the Agentic Research Assistant.

HOW THIS FILE FITS IN:
  This file contains the actual logic for each HTTP endpoint.
  routes.py just declares what URL each function handles.
  main.py is the thin entry point that wires everything together.

  This separates the "what URL" (routes.py) from the "what it does" (api.py).

ENDPOINTS IN THIS FILE:
  POST /research            — Stream research progress via Server-Sent Events (SSE)
  GET  /history             — List all past research reports
  GET  /history/{id}        — Get one full report
  GET  /history/{id}/pdf    — Download a report as PDF
  DELETE /history/{id}      — Delete a report
  GET  /health              — Quick health check

SSE REFRESHER:
  Server-Sent Events (SSE) is a simple HTTP protocol where the server
  keeps the connection open and streams lines of text as events happen.
  The browser receives them in real time — great for live progress updates.
  See main.py docstring for the full SSE format explanation.
"""

import asyncio
import json
import logging
import os
import queue
import threading
import time

from fastapi import File, HTTPException, UploadFile
from fastapi.responses import Response, StreamingResponse

from app.agent import ResearchState, build_agent, get_stream_queue
from app.cache import make_cache_key
from app.config import settings
from app.database import (
    delete_report,
    find_cached_report,
    get_report,
    list_reports,
    save_report,
)
from app.documents import ingest_file, list_documents as list_kb_documents
from app.models import (
    DeleteResponse,
    DocumentListResponse,
    DocumentUploadResponse,
    HistoryItem,
    HistoryListResponse,
    ResearchRequest,
)
from app.observability import get_observability_handler

logger = logging.getLogger(__name__)


# ── Shared application state ──────────────────────────────────────────────────
# This dict holds objects that are expensive to create (the compiled agent).
# Initialized once at startup in main.py's lifespan, then shared across all requests.
# Same pattern used across the app: shared state with embeddings + LLM.

app_state: dict = {}


# ── Node display names ────────────────────────────────────────────────────────
# Human-readable labels shown in the thinking panel as each node starts running.
# Keys must match the node names used in agent.py's workflow.add_node() calls.

NODE_DISPLAY = {
    "validate_topic":           "Validating research topic",
    "analyze_query":            "Analyzing research topic",
    "decide_search_strategy":   "Planning search strategy",
    "web_search":               "Searching the web",
    "scholarly_search":         "Searching academic literature",
    "kb_search":                "Searching knowledge base",
    "synthesize":               "Writing research report",
    "refine_report":            "Self-reflecting & refining report",
    "export_report":            "Saving report to laptop",
}


# ── SSE helper ────────────────────────────────────────────────────────────────

def sse_event(data: dict) -> str:
    """
    Format a Python dict as an SSE event string.

    SSE protocol:
      - Each event starts with "data: "
      - Each event ends with TWO newlines (\\n\\n)
      - The browser's ReadableStream reader splits on these \\n\\n boundaries

    Example output:
      'data: {"event": "thinking", "message": "Analyzing..."}\\n\\n'
    """
    return f"data: {json.dumps(data)}\n\n"


# ── Research endpoint (main SSE stream) ───────────────────────────────────────

async def research(request: ResearchRequest):
    """
    Stream a research report using Server-Sent Events.

    The client sends: {"topic": "AI in healthcare", "use_web_search": true}
    The server keeps the connection open and streams events as the agent works:

      {"event": "start",      "message": "Starting research on: ..."}
      {"event": "node_start", "node": "validate_topic", "display": "Validating..."}
      {"event": "thinking",   "node": "validate_topic", "message": "✓ Valid topic..."}
      {"event": "node_start", "node": "web_search", "display": "Searching the web"}
      {"event": "thinking",   "node": "web_search", "message": "🔍 Query 1/3: ..."}
      ...
      {"event": "complete",   "report": "# ...", "sources": [...], "report_id": "a1b2c3d4"}
      {"event": "summary",    "stats": {...}}
      data: [DONE]

    The frontend reads these events as they arrive and updates the UI in real time.
    """
    if "agent" not in app_state:
        raise HTTPException(status_code=503, detail="Agent not ready — server is still starting up")

    agent = app_state["agent"]

    # ── Cache lookup (skip the whole workflow if we already have a fresh report) ──
    cache_key = make_cache_key(request.topic, request.use_web_search)

    if settings.cache_enabled and not request.force_refresh:
        cached = find_cached_report(cache_key, settings.report_cache_ttl_hours)
        if cached:
            logger.info(f"Cache hit for topic={request.topic!r} key={cache_key[:10]}...")

            async def cached_generator():
                yield sse_event({
                    "event": "start",
                    "message": f"Serving cached research on: {request.topic}",
                })
                yield sse_event({
                    "event": "cache_hit",
                    "message": "Report served from cache — no new research run.",
                    "report_id": cached["id"],
                })
                yield sse_event({
                    "event": "complete",
                    "report": cached["report_md"],
                    "sources": cached["sources"],
                    "sub_questions": cached["sub_questions"],
                    "report_id": cached["id"],
                })
                yield sse_event({
                    "event": "summary",
                    "stats": {
                        "topic": request.topic,
                        "sub_questions": cached["sub_questions"],
                        "urls_searched": cached["url_count"],
                        "kb_searched": False,
                        "strategy": "web_only",
                        "cached": True,
                    },
                })
                yield "data: [DONE]\n\n"

            return StreamingResponse(
                cached_generator(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

    # Build the initial state for this research session
    # Every field must be present (TypedDict requires this)
    initial_state = ResearchState(
        topic=request.topic,
        override_web_search=request.use_web_search,
        is_valid=False,          # Will be set by validate_topic node
        validation_reason="",
        sub_questions=[],
        search_strategy="",
        web_results=[],
        scholarly_results=[],
        vector_results=[],
        report="",
        sources=[],
        thinking_steps=[],
    )

    async def event_generator():
        """
        Async generator that yields SSE events as the agent runs.

        The graph runs in a background thread (agent.stream is synchronous and
        blocks), while this async generator drains a shared thread-safe queue
        containing:
          ("token", text)              — a report text chunk (live streaming)
          ("node", node_name, output)  — a node finished (its state delta)
          ("done", None, None)         — the graph finished
          ("error", None, message)     — the graph raised an exception

        This lets us stream the generated report text to the browser in real
        time (chunk by chunk) while still showing per-node progress.

        WHY NOT astream_events?
          astream_events(version="v2") forces the LLM into token-streaming mode
          internally, which triggers a pydantic-core bug with structured output
          (by_alias=None cannot be converted to PyBool). We avoid it by using
          agent.stream() + a manual report-token queue.
        """
        stream_queue = get_stream_queue()

        # Clear any stale tokens left over from a previous aborted run.
        while not stream_queue.empty():
            try:
                stream_queue.get_nowait()
            except queue.Empty:
                break

        handler = get_observability_handler()
        handler.reset()
        run_start = time.time()

        # These will be populated as we process node outputs
        final_report = ""
        final_sources = []
        final_sub_questions = []
        final_strategy = "web_only"
        final_is_valid = True
        final_validation_reason = ""
        final_vector_results = []
        final_metrics = {}

        # ── Run the graph in a background thread ──────────────────────────────
        def run_graph():
            try:
                for chunk in agent.stream(
                    initial_state, stream_mode="updates", config={"callbacks": [handler]}
                ):
                    for node_name, output in chunk.items():
                        if node_name in NODE_DISPLAY:
                            stream_queue.put(("node", node_name, output))
                stream_queue.put(("done", None, None))
            except Exception as e:  # pragma: no cover - error path
                stream_queue.put(("error", None, str(e)))

        threading.Thread(target=run_graph, daemon=True).start()

        try:
            # Tell the frontend we're starting
            yield sse_event({"event": "start", "message": f"Starting research on: {request.topic}"})

            prev_ts = run_start

            # ── Drain the queue until the graph signals it is done ────────────
            while True:
                item = await asyncio.to_thread(stream_queue.get)
                kind = item[0]

                if kind == "done":
                    break

                if kind == "error":
                    raise RuntimeError(item[2] or "Agent error")

                if kind == "token":
                    # Live report text chunk → stream to the report panel
                    yield sse_event({"event": "report_chunk", "text": item[1]})
                    continue

                # ── kind == "node" ─────────────────────────────────────────────
                node_name, output = item[1], item[2]

                # Record approximate per-node latency (time since the last node)
                now = time.time()
                handler.record_node_latency(node_name, (now - prev_ts) * 1000)
                prev_ts = now

                # Per-node observability: latency + tokens for this node
                node_latency = handler.node_timings.get(node_name)
                node_tokens = sum(
                    c["total_tokens"] for c in handler.calls if c["node"] == node_name
                )

                # ── Announce the node ─────────────────────────────────────────
                yield sse_event({
                    "event": "node_start",
                    "node": node_name,
                    "display": NODE_DISPLAY[node_name],
                    "message": f"{NODE_DISPLAY[node_name]}...",
                    "latency_ms": node_latency,
                    "tokens": node_tokens,
                })
                await asyncio.sleep(0.05)

                # ── Stream thinking steps one by one ──────────────────────────
                steps = output.get("thinking_steps", [])
                for step in steps:
                    yield sse_event({
                        "event": "thinking",
                        "node": node_name,
                        "message": step,
                    })
                    await asyncio.sleep(0.08)

                # ── Capture outputs for DB storage + summary event ────────────
                if node_name == "synthesize":
                    final_sources = output.get("sources", [])

                if node_name == "refine_report":
                    final_report = output.get("report", "")

                if node_name == "analyze_query":
                    final_sub_questions = output.get("sub_questions", [])
                    final_strategy = output.get("search_strategy", "web_only")

                if node_name == "validate_topic":
                    final_is_valid = output.get("is_valid", True)
                    final_validation_reason = output.get("validation_reason", "")

                if node_name == "kb_search":
                    final_vector_results = output.get("vector_results", [])

            # ── After graph finishes ──────────────────────────────────────────

            if not final_is_valid:
                # Topic was rejected by validate_topic node
                yield sse_event({
                    "event": "error",
                    "message": f"Invalid research topic: {final_validation_reason}",
                })

            elif final_report:
                # ── Observability: log summary + store metrics ────────────────
                handler.log_summary()
                final_metrics = handler.totals()
                final_metrics["total_time_ms"] = round((time.time() - run_start) * 1000)

                # Success — save the report to SQLite and send the complete event
                report_id = save_report(
                    topic=request.topic,
                    report_md=final_report,
                    sources=final_sources,
                    sub_questions=final_sub_questions,
                    cache_key=cache_key,
                    metrics=final_metrics,
                )
                logger.info(f"Report saved with id={report_id} cache_key={cache_key[:10]}...")

                # ── Complete event: the full report ───────────────────────────
                yield sse_event({
                    "event": "complete",
                    "report": final_report,
                    "sources": final_sources,
                    "sub_questions": final_sub_questions,
                    "report_id": report_id,   # Frontend uses this for PDF download
                })

                # ── Summary event: audit trail of what the agent did ──────────
                yield sse_event({
                    "event": "summary",
                    "stats": {
                        "topic": request.topic,
                        "sub_questions": final_sub_questions,
                        "urls_searched": len(final_sources),
                        "kb_searched": bool(final_vector_results),
                        "strategy": final_strategy,
                        "metrics": final_metrics,
                    },
                })

            else:
                # Something went wrong but no exception was raised
                yield sse_event({
                    "event": "error",
                    "message": "Report generation failed — agent produced no output",
                })

        except Exception as e:
            logger.error(f"Agent error: {e}", exc_info=True)
            yield sse_event({"event": "error", "message": str(e)})

        finally:
            # [DONE] sentinel tells the frontend the stream is finished
            yield "data: [DONE]\n\n"

    # Return a StreamingResponse with text/event-stream content type.
    # FastAPI will call event_generator() and stream each yielded string
    # to the client as it is produced.
    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",       # Don't cache streaming responses
            "Connection": "keep-alive",
            # Disable nginx response buffering — without this, nginx holds the
            # entire stream until the connection closes, breaking SSE completely.
            "X-Accel-Buffering": "no",
        },
    )


# ── History endpoints ─────────────────────────────────────────────────────────

def get_history():
    """
    Return a list of all past research reports, newest first.

    Returns only summary information (id, topic, url_count, created_at).
    Use GET /history/{id} to get the full report text.
    """
    reports = list_reports()  # From database.py
    return HistoryListResponse(
        reports=[HistoryItem(**r) for r in reports],
        total=len(reports),
    )


def get_history_report(report_id: str):
    """
    Return the full details of one past research report.

    Called when the user clicks "View" on a history item in the frontend.
    Returns: {id, topic, report_md, sources, sub_questions, url_count, created_at}
    """
    report = get_report(report_id)   # From database.py
    if report is None:
        raise HTTPException(status_code=404, detail=f"Report '{report_id}' not found")
    return report


def download_pdf(report_id: str):
    """
    Generate and return a PDF version of a past research report.

    HOW IT WORKS:
      1. Fetch the report from SQLite
      2. Convert markdown → PDF bytes using reportlab (pdf_generator.py)
      3. Return as a file download (application/pdf)

    The browser receives this as a file download prompt, just like downloading
    any file from a website.

    Content-Disposition: attachment tells the browser to save the file
    instead of trying to display it inline.
    """
    report = get_report(report_id)
    if report is None:
        raise HTTPException(status_code=404, detail=f"Report '{report_id}' not found")

    # Import here to keep startup fast if reportlab is not installed
    from app.pdf_generator import generate_pdf

    try:
        pdf_bytes = generate_pdf(
            topic=report["topic"],
            report_md=report["report_md"],
            sources=report["sources"],
        )
    except Exception as e:
        logger.error(f"PDF generation error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"PDF generation failed: {e}")

    # Sanitize the topic for use in the filename (remove characters invalid in filenames)
    safe_topic = "".join(c if c.isalnum() or c in " _-" else "_" for c in report["topic"])
    safe_topic = safe_topic[:40].strip()  # Max 40 chars to keep filename readable
    filename = f"research_{safe_topic}_{report_id}.pdf"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            # "attachment" = save as file download (not open in browser tab)
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


def delete_history_report(report_id: str):
    """
    Delete a past research report from history.

    Returns 404 if the report_id does not exist.
    Returns {"status": "deleted", "id": "..."} on success.
    """
    deleted = delete_report(report_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Report '{report_id}' not found")
    return DeleteResponse(status="deleted", id=report_id)


def health():
    """
    Quick status check. Useful for verifying the server is running before
    testing the frontend.
    """
    return {
        "status": "ok",
        "agent_ready": "agent" in app_state,
        "qdrant_configured": bool(settings.qdrant_url),
    }


# ── Document upload / knowledge base endpoints ────────────────────────────────

async def upload_document(file: UploadFile = File(...)):
    """
    Upload a document (PDF / TXT / MD / CSV / JSON) and store it in Qdrant.

    Steps:
      1. Read the uploaded bytes
      2. Extract text (PDF via pypdf, others decoded as UTF-8)
      3. Split into chunks
      4. Embed each chunk with the local sentence-transformer model
      5. Upsert vectors into the configured Qdrant collection

    Returns: {filename, chunks, collection}
    """
    data = await file.read()
    filename = file.filename or "upload.txt"

    # Run the CPU-bound ingestion in a thread so we don't block the event loop
    result = await asyncio.get_running_loop().run_in_executor(
        None, ingest_file, filename, data
    )
    return DocumentUploadResponse(**result)


def get_documents():
    """
    List the documents currently stored in the Qdrant knowledge base.
    """
    docs = list_kb_documents()
    return DocumentListResponse(
        documents=[{"source": d["source"], "chunks": d["chunks"]} for d in docs],
        collection=settings.qdrant_collection,
    )
