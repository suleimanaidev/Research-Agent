"""
observability.py — Backend observability for the Agentic Research Assistant.

Tracks token usage, latency, and cost for every LLM call and every agent node.
This data is LOGGED to the backend console and stored in SQLite — it is
intentionally NOT rendered in the frontend UI (end users never see it).

The handler is a LangChain callback: it hooks into `on_llm_start` / `on_llm_end`
so it captures every LLM call the agent makes, regardless of whether the output
is a Pydantic object (structured output) or a plain string (StrOutputParser).

USAGE (from api.py):
    handler = get_observability_handler()
    handler.reset()
    ... run the graph with config={"callbacks": [handler]} ...
    summary = handler.summary()   # aggregate totals for logging + storage
"""

import logging
import time

from langchain_core.callbacks import BaseCallbackHandler

logger = logging.getLogger(__name__)


# Approximate USD price per 1M tokens for each provider. Only the selected
# provider's prices are used when computing cost. Update these as pricing changes.
PROVIDER_PRICING = {
    "deepseek": {"input": 0.27, "output": 1.10},
    "openai":   {"input": 0.15, "output": 0.60},   # gpt-4o-mini (approx)
    "groq":     {"input": 0.05, "output": 0.08},   # qwen3-27b (approx)
    "gemini":   {"input": 0.10, "output": 0.40},   # flash (approx)
}


class ObservabilityHandler(BaseCallbackHandler):
    """
    Captures per-LLM-call token usage + latency, and per-node latency.

    Attributes:
        calls        — list of dicts, one per LLM call:
                        {node, latency_ms, input_tokens, output_tokens, total_tokens}
        node_timings — dict mapping node name → latency_ms (all nodes, incl. non-LLM)
    """

    def __init__(self, provider: str = "deepseek"):
        self.provider = provider.strip().lower()
        self.current_node = "unknown"
        self.calls: list = []
        self.node_timings: dict = {}
        self._start_times: dict = {}

    # ── Node context ─────────────────────────────────────────────────────────
    def set_node(self, node: str) -> None:
        """Label subsequent LLM calls with the current agent node."""
        self.current_node = node

    def record_node_latency(self, node: str, latency_ms: float) -> None:
        """Record wall-clock time for a node (including non-LLM nodes)."""
        self.node_timings[node] = round(latency_ms)

    def reset(self) -> None:
        """Clear all recorded data. Call before each research run."""
        self.calls = []
        self.node_timings = {}
        self.current_node = "unknown"
        self._start_times = {}

    # ── LangChain callback hooks ─────────────────────────────────────────────
    def on_llm_start(self, serialized, prompts, *, run_id, **kwargs):
        self._start_times[run_id] = time.time()

    def on_llm_end(self, response, *, run_id, **kwargs):
        start = self._start_times.pop(run_id, None)
        latency_ms = round((time.time() - start) * 1000) if start else 0
        tokens = self._extract_token_usage(response)
        self.calls.append({
            "node": self.current_node,
            "latency_ms": latency_ms,
            **tokens,
        })

    def _extract_token_usage(self, response) -> dict:
        """Best-effort extraction of token counts from an LLMResult."""
        prompt = completion = total = 0
        try:
            llm_output = getattr(response, "llm_output", None) or {}
            usage = llm_output.get("token_usage") or {}
            prompt = usage.get("prompt_tokens", 0)
            completion = usage.get("completion_tokens", 0)
            total = usage.get("total_tokens", 0)

            if not total:
                # Fall back to usage_metadata on the generated message
                gens = getattr(response, "generations", None)
                if gens and gens[0]:
                    msg = getattr(gens[0][0], "message", None)
                    um = getattr(msg, "usage_metadata", None) or {}
                    prompt = um.get("input_tokens", prompt)
                    completion = um.get("output_tokens", completion)
                    total = um.get("total_tokens", prompt + completion)
        except Exception as e:  # observability must never break the pipeline
            logger.debug(f"Token extraction failed: {e}")

        return {
            "input_tokens": int(prompt or 0),
            "output_tokens": int(completion or 0),
            "total_tokens": int(total or (prompt + completion)),
        }

    # ── Aggregation ──────────────────────────────────────────────────────────
    def totals(self) -> dict:
        """Aggregate all recorded data into a single summary dict."""
        input_tokens = sum(c["input_tokens"] for c in self.calls)
        output_tokens = sum(c["output_tokens"] for c in self.calls)
        total_tokens = sum(c["total_tokens"] for c in self.calls)
        llm_latency_ms = sum(c["latency_ms"] for c in self.calls)
        total_node_latency_ms = sum(self.node_timings.values())
        cost_usd = self._cost(input_tokens, output_tokens)
        return {
            "llm_calls": len(self.calls),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
            "llm_latency_ms": llm_latency_ms,
            "node_latency_ms": total_node_latency_ms,
            "cost_usd": round(cost_usd, 6),
        }

    def _cost(self, input_tokens: int, output_tokens: int) -> float:
        price = PROVIDER_PRICING.get(self.provider, {"input": 0.0, "output": 0.0})
        return (
            (input_tokens / 1_000_000) * price["input"]
            + (output_tokens / 1_000_000) * price["output"]
        )

    # ── Logging helper ───────────────────────────────────────────────────────
    def log_summary(self) -> None:
        """Write a human-readable observability summary to the backend log."""
        t = self.totals()
        logger.info(
            "Observability — LLM calls=%d tokens=%d (in=%d / out=%d) "
            "llm_latency=%dms node_latency=%dms cost=$%.6f",
            t["llm_calls"], t["total_tokens"], t["input_tokens"],
            t["output_tokens"], t["llm_latency_ms"], t["node_latency_ms"],
            t["cost_usd"],
        )
        for c in self.calls:
            logger.info(
                "  · %-20s %6dms  in=%-5d out=%-5d total=%-5d",
                c["node"], c["latency_ms"], c["input_tokens"],
                c["output_tokens"], c["total_tokens"],
            )
        for node, ms in self.node_timings.items():
            logger.info("  · node %-20s %6dms", node, ms)


# ── Module-level singleton ────────────────────────────────────────────────────
# A single handler is shared across the app. It is reset at the start of each
# research request (in api.py) so metrics never leak between runs. Sharing one
# handler is fine for this single-user, local app.

_observability_handler: ObservabilityHandler | None = None


def get_observability_handler() -> ObservabilityHandler:
    """Return the shared observability handler, creating it on first use."""
    global _observability_handler
    if _observability_handler is None:
        from app.config import settings  # imported lazily to avoid circular import
        _observability_handler = ObservabilityHandler(provider=settings.provider)
    return _observability_handler
