"""
agent.py — Agentic Research Assistant using LangGraph.

KEY FEATURES:
  1. LangGraph StateGraph — instead of a linear RAG chain, the agent has a
     graph of nodes (steps). Each node can make decisions and route the flow.
  2. validate_topic — NEW gate node: LLM checks if the topic is worth researching
     before spending tokens and API calls on it.
  3. structured_output — LLM returns a Pydantic object (not free text),
     so we can read fields like analysis.sub_questions programmatically.
  4. Annotated[List[str], add] — reducer pattern: multiple nodes append
     to thinking_steps without overwriting each other.
  5. Web search (Tavily) — searches the real internet, up to 15 URLs.
  6. Optional KB search — if a Qdrant knowledge base is configured, also
     searches local documents. Falls back gracefully if not configured.

Agent flow (graph):

  topic
    ↓
  [validate_topic]       ← Is this a meaningful research topic?
    ↓ (conditional edge)
    ├─ invalid → END     ← Stop early, emit error event to frontend
    └─ valid   ↓
  [analyze_query]        ← Break topic into 3 sub-questions + pick strategy
    ↓
  [decide_search_strategy]   ← Routing node
    ↓ (conditional edge)
    ├─ "web_only"  → [web_search] → [kb_search] → [synthesize]
    └─ "both"      → [web_search] → [kb_search] → [synthesize]
                     (kb_search skips automatically if Qdrant not configured)

Agentic RAG design note:
  The agent PLANS FIRST (validate → analyze → decide) and then executes.
  Planning before acting is a key mental model shift in agentic AI systems.
"""

import logging
import json
import os
import queue
import re
from operator import add
from typing import Annotated, List, Optional
from urllib.parse import urlparse

from langchain_community.tools.tavily_search import TavilySearchResults
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI
from langgraph.graph import END, StateGraph
from pydantic import BaseModel
from typing_extensions import TypedDict

from app.config import settings
from app.observability import get_observability_handler

logger = logging.getLogger(__name__)

# ── Report token streaming ─────────────────────────────────────────────────────
# A thread-safe queue used to stream the generated report text (chunk by chunk)
# from the synthesize node out to the SSE event generator in api.py. The graph
# runs in a background thread (see api.py), so a queue.Queue lets the async
# generator drain report chunks in real time as the LLM generates them.

_stream_queue = queue.Queue()


def get_stream_queue() -> queue.Queue:
    """Return the shared report-text stream queue (consumed by api.py)."""
    return _stream_queue

# Maximum number of web URLs to collect in total (Tavily).
# We spread this across sub-questions (up to 7 per question).
MAX_URLS = 15

# Maximum number of academic papers to collect in total (OpenAlex).
MAX_PAPERS = 7


# ── Structured output schemas ─────────────────────────────────────────────────
# When we call llm.with_structured_output(SomeModel), the LLM fills in
# the Pydantic fields instead of returning free text.
# This is much more reliable than parsing the LLM's text output manually.

class TopicValidation(BaseModel):
    """
    The LLM evaluates whether a topic is worth researching.
    This prevents the agent from burning API calls on gibberish or empty input.
    """
    is_valid: bool
    """True if this is a meaningful topic that a researcher could write about."""

    reason: str
    """One sentence explaining why the topic is valid or invalid."""

    refined_topic: str
    """
    If valid: a cleaned-up version of the topic (fix typos, add context).
    If invalid: return the original topic unchanged.
    """


class QueryAnalysis(BaseModel):
    """LLM fills this in to plan the research strategy."""

    sub_questions: List[str]
    """Exactly 3 focused sub-questions that together cover the topic."""

    search_strategy: str
    """
    One of: 'web_only' | 'both'.
    Use 'both' when the topic would benefit from both web results
    AND any locally indexed documents.
    """

    reasoning: str
    """Brief explanation of why this strategy was chosen."""


class ReportCritique(BaseModel):
    """The LLM's self-review of a draft report (self-reflection step)."""

    issues: List[str]
    """Up to 5 specific flaws found (missing citations, weak analysis, redundancy)."""


# ── Agent state ───────────────────────────────────────────────────────────────
# ResearchState is the shared "memory" that flows between nodes.
# Each node receives the full state and returns a PARTIAL update (a dict).
# LangGraph merges the update into the state using reducers.
#
# KEY CONCEPT — Reducer pattern:
#   thinking_steps: Annotated[List[str], add]
#
#   Without reducer:  return {"thinking_steps": ["new step"]}
#     → LangGraph REPLACES the whole list. Previous steps are lost.
#
#   With reducer (add):  return {"thinking_steps": ["new step"]}
#     → LangGraph APPENDS "new step" to the existing list.
#     The `add` function from the `operator` module concatenates lists.
#
#   This lets each node add its own steps without knowing what came before.

class ResearchState(TypedDict):
    # ── Input ────────────────────────────────────────────────────────────────
    topic: str
    override_web_search: Optional[bool]  # from HTTP request — None = let agent decide

    # ── Topic validation (set by validate_topic node) ────────────────────────
    is_valid: bool
    validation_reason: str

    # ── Planning (set by analyze_query node) ─────────────────────────────────
    sub_questions: List[str]
    search_strategy: str    # "web_only" | "both"

    # ── Search results ────────────────────────────────────────────────────────
    web_results: List[dict]     # [{title, url, content}, ...]
    scholarly_results: List[dict]  # academic papers from OpenAlex [{title, authors, year, cited_by, url}]
    vector_results: List[str]   # text chunks from local knowledge base (if configured)

    # ── Output ────────────────────────────────────────────────────────────────
    report: str                 # Final generated markdown report
    sources: List[dict]         # [{title, url, content_preview}, ...]

    # ── Streaming steps (reducer: each node appends, never replaces) ──────────
    thinking_steps: Annotated[List[str], add]


# ── Agent builder ─────────────────────────────────────────────────────────────

def _source_label(url: str, title: str = "") -> str:
    """
    Derive a short, clean source label for inline citation badges.

    For normal web URLs we use the domain name (e.g. "freelancer.com" → "freelancer",
    "www.geeksforgeeks.org" → "geeksforgeeks"). For DOI hosts (where the
    hostname doesn't carry the real source name) we fall back to a short slug
    of the title instead.
    """
    try:
        netloc = urlparse(url).netloc.lower().removeprefix("www.")
    except Exception:
        netloc = ""

    if netloc in ("doi.org", "dx.doi.org", ""):
        words = [w for w in re.sub(r"[^a-zA-Z0-9]+", " ", title or "").split() if w]
        return ("-".join(words[:3]).lower() or "source")[:24]

    parts = netloc.split(".")
    label = parts[-2] if len(parts) >= 2 else (netloc or "source")
    return label[:24]


def _make_citations_clickable(report: str, sources: list) -> str:
    """
    Convert inline citation markers [1], [2], ... into clickable badge links.

    Each [n] becomes a markdown link whose text is the short source label
    (domain name) and whose title attribute holds the full source title for
    hover tooltips on the frontend:

        "LLMs improve learning [1]"
          →  'LLMs improve learning [freelancer](https://… "Full Source Title")'

    Only the report BODY is processed — the "## Sources" section is left as-is.
    """
    if "## Sources" in report:
        body, sources_section = report.split("## Sources", 1)
        sources_section = "## Sources" + sources_section
    else:
        body, sources_section = report, ""

    # number → {label, title, url} mapping (1-based, matching source_list numbering)
    source_map = {
        i + 1: {
            "label": s.get("label", ""),
            "title": s.get("title", ""),
            "url": s.get("url", ""),
        }
        for i, s in enumerate(sources)
        if s.get("url")
    }

    def repl(match: re.Match) -> str:
        n = int(match.group(1))
        src = source_map.get(n)
        if src and src["url"]:
            label = src["label"] or _source_label(src["url"], src["title"])
            # Sanitize the title so it is safe inside a markdown link title attribute
            title = (src["title"] or "").replace('"', "'").replace("[", "").replace("]", "")
            if title:
                return f'[{label}]({src["url"]} "{title}")'
            return f"[{label}]({src['url']})"
        return match.group(0)  # unknown number → leave unchanged

    body = re.sub(r"\[(\d+)\]", repl, body)
    return body + sources_section


def _build_llm():
    """
    Build the chat model for the provider selected in settings.provider.

    The provider registry lets the same agent run on Groq, OpenAI, or Gemini
    by changing only PROVIDER in .env (plus the matching API key).
    """
    provider = settings.provider.strip().lower()

    if provider == "groq":
        if not settings.groq_api_key:
            raise RuntimeError("GROQ_API_KEY is required when PROVIDER=groq. Add it to .env")
        # Groq's free tier caps output at 1000 tokens/min — set max_tokens so
        # short calls (parse_actions, validate, analyze) work without a 429.
        return ChatGroq(
            model=settings.groq_model,
            temperature=0,
            api_key=settings.groq_api_key,
            max_tokens=1000,
        )

    if provider == "openai":
        if not settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is required when PROVIDER=openai. Add it to .env")
        return ChatOpenAI(model=settings.openai_model, temperature=0, api_key=settings.openai_api_key)

    if provider == "deepseek":
        if not settings.deepseek_api_key:
            raise RuntimeError("DEEPSEEK_API_KEY is required when PROVIDER=deepseek. Add it to .env")
        # DeepSeek's API is OpenAI-compatible, so reuse ChatOpenAI pointed at it.
        return ChatOpenAI(
            model=settings.deepseek_model,
            temperature=0,
            api_key=settings.deepseek_api_key,
            base_url="https://api.deepseek.com",
        )

    # Default: Gemini
    if not settings.google_api_key:
        raise RuntimeError("GEMINI_API_KEY is required when PROVIDER=gemini. Add it to .env")
    return ChatGoogleGenerativeAI(
        model=settings.gemini_model,
        temperature=0,
        google_api_key=settings.google_api_key,
    )


def build_agent():
    """
    Build and compile the LangGraph research agent.

    This function is called ONCE at server startup (in main.py's lifespan).
    The compiled agent is stored in app_state and reused for every request —
    same pattern used across the app to reuse the LLM and embeddings.

    The LLM is chosen by settings.provider ("groq" | "openai" | "gemini").

    Returns:
        A compiled LangGraph graph ready to call .astream_events() on.
    """
    # Main LLM for synthesis and query analysis
    llm = _build_llm()

    # Structured output variants — same LLM, different output format
    # with_structured_output() tells the LLM to respond as a Pydantic object.
    #
    # DeepSeek requires function calling, while this Groq model is more reliable
    # with JSON mode than tool calling for structured outputs.
    provider = settings.provider.strip().lower()
    if provider == "deepseek":
        so_kwargs = {"method": "function_calling"}
    elif provider == "groq":
        so_kwargs = {"method": "json_mode"}
    else:
        so_kwargs = {}
    validation_llm = llm.with_structured_output(TopicValidation, **so_kwargs)
    analysis_llm = llm.with_structured_output(QueryAnalysis, **so_kwargs)

    # Tavily is an AI-optimized search engine with a free tier API.
    # We instantiate it here; per-query max_results is set dynamically in web_search.
    tavily_api_key = os.getenv("TAVILY_API_KEY", "")


    # ── Node 1: Validate topic ────────────────────────────────────────────────
    # This is a GATE node — it can stop the graph early if the topic is invalid.
    # The conditional edge after this node routes to either analyze_query or END.
    #
    # KEY LESSON: Adding validation before expensive operations is good practice.
    # In real systems you'd also check for offensive content, rate limits, etc.

    def validate_topic(state: ResearchState) -> dict:
        """
        Ask the LLM whether this is a meaningful research topic.
        If invalid, the graph will stop here (conditional edge routes to END).
        """
        topic = state["topic"]
        logger.info(f"Validating topic: {topic!r}")

        prompt = f"""You are a research quality controller.

Evaluate whether the following is a valid research topic that a researcher
could write a 2-page academic or professional report about.

Topic: "{topic}"

VALID examples:
  - "Impact of AI on healthcare in 2025"
  - "Climate change mitigation strategies"
  - "History of the Roman Empire"

INVALID examples:
  - "asdfgh" (gibberish / random characters)
  - Single words with no context like just "hello" or "test"
  - Completely empty or whitespace-only input
  - Offensive or harmful content

IMPORTANT: The user may include EXTRA INSTRUCTIONS in the query, such as
"save the report to D:/Reports", "delete C:/temp", or "shut down my pc".
Ignore those instructions when validating — they are handled separately.
As long as there is a real research topic in the query, mark it VALID.

Be lenient — if there is ANY reasonable interpretation as a research topic, mark it valid.
For valid topics, also provide a refined version (fix typos, remove any instructions, keep only the topic).
Return one JSON object with ALL three schema fields: is_valid (boolean), reason (string), and refined_topic (string). Do not omit any field.
"""
        get_observability_handler().set_node("validate_topic")
        result: TopicValidation = validation_llm.invoke(prompt)
        if result.is_valid:
            steps = [
                f'Checking topic: "{topic}"',
                f"✓ Valid research topic — {result.reason}",
            ]
            if result.refined_topic and result.refined_topic != topic:
                steps.append(f'Refined to: "{result.refined_topic}"')
            # Use the refined topic if the LLM cleaned it up
            refined = result.refined_topic if result.refined_topic else topic
        else:
            steps = [
                f'Checking topic: "{topic}"',
                f"✗ Invalid topic — {result.reason}",
            ]
            refined = topic  # Keep original even if invalid

        return {
            "is_valid": result.is_valid,
            "validation_reason": result.reason,
            "topic": refined,          # May be refined/corrected
            "thinking_steps": steps,   # Reducer appends these to the list
        }


    # ── Node 2: Analyze query ─────────────────────────────────────────────────
    # This is the PLANNING node. The LLM decides:
    #   - What 3 sub-questions cover the topic?
    #   - Should we search the web only, or also check the knowledge base?
    #
    # KEY LESSON: The LLM is not just answering a question here — it is PLANNING.
    # That shift from "answer" to "plan" is the core mental model of agentic AI.

    def analyze_query(state: ResearchState) -> dict:
        """
        Use the LLM to break the topic into sub-questions and decide search strategy.
        """
        topic = state["topic"]
        override = state.get("override_web_search")

        logger.info(f"Analyzing query: {topic!r}")

        prompt = f"""You are a research planner. Your job is to prepare a research strategy.

Topic to research: "{topic}"

Task:
1. Break the topic into exactly 3 focused sub-questions that together cover it comprehensively.
   Each sub-question should be specific and searchable.

2. Decide the search strategy:
   - "web_only":  Topic requires fresh/recent data, news, statistics, or current events.
   - "both":      Topic benefits from BOTH web sources AND locally stored documents
                  (choose this when the topic is academic, historical, or involves
                   domain knowledge that might exist in a knowledge base).

Be concise and specific in your sub-questions.
Return one JSON object with ALL three schema fields: sub_questions (array of exactly 3 strings), search_strategy (string), and reasoning (string). Do not omit any field."""

        get_observability_handler().set_node("analyze_query")
        analysis: QueryAnalysis = analysis_llm.invoke(prompt)

        # If the user forced web search from the UI checkbox, respect that
        strategy = analysis.search_strategy
        if override is True:
            strategy = "web_only"

        steps = [
            f"Strategy chosen: {strategy}",
            f"Reason: {analysis.reasoning}",
            "Breaking topic into 3 focused sub-questions:",
            f"  Q1: {analysis.sub_questions[0]}",
            f"  Q2: {analysis.sub_questions[1]}",
            f"  Q3: {analysis.sub_questions[2]}",
        ]

        return {
            "sub_questions": analysis.sub_questions,
            "search_strategy": strategy,
            "thinking_steps": steps,
        }


    # ── Node 3: Decide search strategy (routing node) ─────────────────────────
    # This is a thin node that just logs the routing decision.
    # The ACTUAL routing happens in the conditional edge below.
    # We keep them separate so the graph is easier to read and debug.

    def decide_search_strategy(state: ResearchState) -> dict:
        """Log the search strategy. Routing is done by the conditional edge."""
        strategy = state.get("search_strategy", "web_only")
        return {
            "thinking_steps": [
                f"Search plan confirmed: {strategy}",
                f"Will search {len(state.get('sub_questions', []))} sub-question(s) — max {MAX_URLS} URLs total",
            ]
        }


    # ── Node 4: Web search ────────────────────────────────────────────────────
    # We search Tavily for each sub-question and accumulate up to MAX_URLS results.
    #
    # WHY CAP AT 20?
    #   More results = better report quality, but also:
    #   - More tokens sent to the synthesis LLM (costs money)
    #   - Slower response time
    #   20 is a reasonable balance for a teaching project.

    def web_search(state: ResearchState) -> dict:
        """
        Search Tavily for each sub-question, collecting up to MAX_URLS results total.

        KEY CHANGE vs original: we now log the EXACT query string and URL count
        per sub-question so students can see exactly what goes to the internet.
        """
        sub_questions = state.get("sub_questions", [])
        all_results = []
        steps = [f"Starting web search — cap: {MAX_URLS} URLs total"]

        for i, question in enumerate(sub_questions, 1):
            # Stop early if we've already hit the URL cap
            if len(all_results) >= MAX_URLS:
                steps.append(f"URL cap ({MAX_URLS}) reached — skipping remaining queries")
                break

            # Calculate how many results to request for this sub-question
            remaining = MAX_URLS - len(all_results)
            per_query = min(7, remaining)   # At most 7 per sub-question

            # ── Log the ACTUAL query string going to the internet ─────────────
            # This is what students need to see: the real text sent to Tavily.
            steps.append(f"🔍 Query {i}/{len(sub_questions)}: \"{question}\"")

            try:
                # Create a fresh TavilySearchResults with the correct limit.
                # We do this per-query so per_query can vary.
                tavily = TavilySearchResults(
                    max_results=per_query,
                    tavily_api_key=tavily_api_key,
                )
                results = tavily.invoke(question)

                # results is a list of dicts: [{title, url, content, score}, ...]
                if isinstance(results, list) and results:
                    all_results.extend(results)
                    # Show each URL that was found
                    steps.append(f"   ↳ {len(results)} URL(s) found (total so far: {len(all_results)})")
                    for r in results[:3]:   # Show first 3 titles for transparency
                        title = r.get("title", "")[:60]
                        steps.append(f"     • {title}")
                    if len(results) > 3:
                        steps.append(f"     • ... and {len(results) - 3} more")
                else:
                    steps.append("   ↳ No results returned for this query")

            except Exception as e:
                logger.warning(f"Tavily search failed for '{question}': {e}")
                steps.append(f"   ↳ Search failed: {str(e)[:80]}")

        steps.append(f"Web search complete — {len(all_results)} URL(s) collected")
        return {"web_results": all_results, "thinking_steps": steps}


    # ── Node 4b: Scholarly search (OpenAlex) ─────────────────────────────────
    # Searches OpenAlex for academic papers relevant to each sub-question.
    # This supplements the web search with peer-reviewed literature.

    def scholarly_search(state: ResearchState) -> dict:
        """Search OpenAlex for academic papers on each sub-question (capped total)."""
        from app.openalex import search_openalex

        sub_questions = state.get("sub_questions", [])
        all_papers = []
        steps = [f"Searching academic literature (OpenAlex) — cap: {MAX_PAPERS} papers total"]

        for i, question in enumerate(sub_questions, 1):
            # Stop early if we've already hit the paper cap
            if len(all_papers) >= MAX_PAPERS:
                steps.append(f"Paper cap ({MAX_PAPERS}) reached — skipping remaining queries")
                break

            # Calculate how many papers to request for this sub-question
            remaining = MAX_PAPERS - len(all_papers)
            per_query = min(5, remaining)   # at most 5 per sub-question

            try:
                papers = search_openalex(question, limit=per_query)
                all_papers.extend(papers)
                steps.append(f"   📚 Q{i}: '{question[:45]}' → {len(papers)} paper(s) (total {len(all_papers)})")
            except Exception as e:
                logger.warning(f"OpenAlex search failed for '{question}': {e}")
                steps.append(f"   ↳ Scholarly search failed: {str(e)[:60]}")

        steps.append(f"Collected {len(all_papers)} academic source(s)")
        return {"scholarly_results": all_papers, "thinking_steps": steps}


    # ── Node 5: Knowledge base search (optional) ──────────────────────────────
    # If a Qdrant knowledge base is configured (via env vars), we also search
    # it for relevant chunks from locally uploaded documents.
    #
    # This connects back to the RAG (Qdrant) knowledge base setup.
    # If the knowledge base is not configured, this node safely skips itself.
    #
    # KEY LESSON: Good agents are resilient. Optional integrations should
    # fail gracefully rather than crashing the whole workflow.

    def kb_search(state: ResearchState) -> dict:
        """
        Search the Qdrant knowledge base for relevant chunks.
        Skips gracefully if QDRANT_URL is not set in the environment.
        """
        qdrant_url = os.getenv("QDRANT_URL", "")

        # No knowledge base configured — skip silently
        if not qdrant_url:
            return {
                "vector_results": [],
                "thinking_steps": ["Knowledge base: not configured, skipping local search"],
            }

        topic = state["topic"]
        steps = ["Searching local knowledge base (Qdrant)..."]

        try:
            # Import here so the server still starts even if these packages
            # are not installed (they're optional for KB-less setups)
            from qdrant_client import QdrantClient
            from app.documents import _get_embeddings

            qdrant_api_key = os.getenv("QDRANT_API_KEY", "")
            collection_name = os.getenv("QDRANT_COLLECTION", "user_knowledge_base")

            # Reuse the cached embedding model (loaded ONCE, not per-request).
            # all-MiniLM-L6-v2 is free and runs locally — no API key needed.
            embeddings = _get_embeddings()

            steps.append(f"Embedding query for vector search: \"{topic[:60]}\"")

            # Embed the research topic to use as the search vector
            query_vector = embeddings.embed_query(topic)

            # Connect to Qdrant and search for the top 3 most relevant chunks
            client = QdrantClient(url=qdrant_url, api_key=qdrant_api_key)
            results = client.query_points(
                collection_name=collection_name,
                query=query_vector,
                limit=3,              # top 3 chunks is enough to augment the web results
                with_payload=True,
                with_vectors=False,   # we don't need the vectors back, just the text
            )

            # Extract the chunk text from each result's payload
            chunks = []
            for point in results.points:
                chunk_text = point.payload.get("chunk_text", "")
                if chunk_text:
                    chunks.append(chunk_text)

            steps.append(f"✓ Found {len(chunks)} relevant chunk(s) from knowledge base")
            return {"vector_results": chunks, "thinking_steps": steps}

        except ImportError:
            steps.append("Knowledge base packages not installed, skipping")
            return {"vector_results": [], "thinking_steps": steps}
        except Exception as e:
            logger.warning(f"KB search failed: {e}")
            steps.append(f"Knowledge base search failed: {str(e)[:80]}")
            return {"vector_results": [], "thinking_steps": steps}


    # ── Node 6: Synthesize ────────────────────────────────────────────────────
    # The "writing" node — the LLM acts as a research analyst.
    # It reads all the collected web results + KB chunks and writes
    # a structured, detailed markdown report.

    def synthesize(state: ResearchState) -> dict:
        """
        Combine all research findings into a detailed structured report.
        """
        topic = state["topic"]
        web_results = state.get("web_results", [])
        scholarly_results = state.get("scholarly_results", [])
        vector_results = state.get("vector_results", [])

        steps = [
            f"Combining {len(web_results)} web source(s) + {len(scholarly_results)} academic paper(s) + {len(vector_results)} KB chunk(s)",
            "Drafting report structure: Executive Summary → Background → Findings → Analysis → Conclusion",
        ]

        # ── Build a single numbered source list (web + scholarly) ────────────
        # Each source gets a stable citation number [1], [2], [3], ... that the
        # LLM uses for inline citations — matching the Sources section.
        context_parts = []
        sources = []

        for result in web_results:
            content = result.get("content", "")[:600]   # Limit each snippet to 600 chars
            url = result.get("url", "")
            title = result.get("title", url)
            if not url:
                continue
            num = len(sources) + 1
            sources.append({
                "title": title,
                "url": url,
                "label": _source_label(url, title),
                "content_preview": content[:120] + "..." if len(content) > 120 else content,
            })
            context_parts.append(f"[{num}] {title}\n{content}\n({url})")

        # ── Add academic papers from OpenAlex ────────────────────────────────
        for paper in scholarly_results:
            title = paper.get("title", "Untitled")
            authors = ", ".join(paper.get("authors", []))
            year = paper.get("year", "")
            cited_by = paper.get("cited_by", 0)
            url = paper.get("url", "")

            display_title = f"{title} ({year})" if year else title
            if not url:
                continue
            num = len(sources) + 1
            sources.append({
                "title": display_title,
                "url": url,
                "label": _source_label(url, title),
                "content_preview": f"Authors: {authors or 'Unknown'} · {cited_by} citations",
            })
            context_parts.append(
                f"[{num}] {display_title}\nAuthors: {authors or 'Unknown'} · {cited_by} citations\n({url})"
            )

        # ── Add knowledge base chunks if any ─────────────────────────────────
        for chunk in vector_results:
            context_parts.append(f"[Knowledge Base]\n{chunk}")

        # Combine all context, separated by dividers for clarity
        context = "\n\n---\n\n".join(context_parts) if context_parts else "No external sources found."

        # Numbered source list — uses the same [n] markers as inline citations,
        # with the title as a clickable markdown link.
        source_list = "\n".join(
            f"[{i+1}] [{s['title']}]({s['url']})"
            for i, s in enumerate(sources)
        ) if sources else "No sources were found."

        steps.append("Sending context to LLM for synthesis...")

        # ── Generate the report via LLM ───────────────────────────────────────
        # ChatPromptTemplate lets us keep the prompt readable as a template
        # with {placeholder} variables filled in at invoke() time.
        report_prompt = ChatPromptTemplate.from_template(
            """You are an expert research analyst. Write a comprehensive, structured research report.

Topic: {topic}

Research findings (each source has a citation number in square brackets):
{context}

Write a detailed research report with this EXACT structure:

# {topic}

## Executive Summary
[2-3 sentences summarizing the key findings]

## Background & Context
[Detailed background explaining the topic, its history, and why it matters. 3-5 sentences.]

## Current State & Key Findings
[The most important and current information about the topic, backed by sources. 3-5 sentences.]

## Analysis & Implications
[Your analysis of what the findings mean, trends, and future implications. 3-5 sentences.]

## Conclusion
[Key takeaways and actionable insights. 2-3 sentences.]

## Sources
{source_list}

INLINE CITATION REQUIREMENTS:
- When you state a specific fact or claim, cite its source inline using the
  citation number in square brackets IMMEDIATELY after the sentence it supports,
  e.g. [1], [3], or [1][2] when multiple sources support the same claim.
- The number MUST match the source number in the "Sources" section.
- Every statistic, date, quotation, and important finding MUST carry a citation.
- Cite generously — every factual claim based on external research should have
  a supporting citation.
- NEVER invent a citation number that is not in the source list, and NEVER
  fabricate URLs or sources.
- If no retrieved source supports a claim, clearly mark it as your own inference
  (e.g. "This appears likely because…") or omit the claim entirely.
- Use professional, analytical language. Each section must have at least 3 sentences."""
        )

        # LCEL chain: prompt → LLM → parse output as a plain string
        chain = report_prompt | llm | StrOutputParser()
        get_observability_handler().set_node("synthesize")

        # Stream the report text chunk-by-chunk as the LLM generates it. Each
        # chunk is pushed into the shared stream queue so api.py can forward it
        # to the frontend in real time (live report streaming).
        stream_queue = get_stream_queue()
        chunks = []
        for chunk in chain.stream({
            "topic": topic,
            "context": context,
            "source_list": source_list,
        }):
            chunks.append(chunk)
            stream_queue.put_nowait(("token", chunk))
        report = "".join(chunks)

        # NOTE: inline citations are applied AFTER the self-reflection (refine)
        # step, so the critique/revise LLM works with plain [n] markers.
        steps.append("✓ Draft report generated")

        return {
            "report": report,
            "sources": sources,
            "thinking_steps": steps,
        }


    # ── Node 6b: Self-reflection (critique + revise) ─────────────────────────
    # The agent reviews its own draft, finds flaws, and produces an improved
    # final report. This is the "Reflexion" pattern — the LLM critiques its own
    # output and revises it. Citations are applied after this step.

    def refine_report(state: ResearchState) -> dict:
        """Critique the draft report, then revise it into a polished final."""
        report = state["report"]
        sources = state["sources"]
        steps = ["Self-review: critiquing the draft for flaws..."]

        # Build the source list so the reviewer/editor knows the valid citation numbers.
        source_list = "\n".join(
            f"[{i+1}] {s['title']}\n    {s['url']}"
            for i, s in enumerate(sources)
        ) if sources else "No sources were found."

        critique_prompt = ChatPromptTemplate.from_template(
            """You are a meticulous research reviewer. Review the following draft
report and identify its flaws. Be specific and actionable.

DRAFT REPORT:
{report}

SOURCES AVAILABLE:
{source_list}

Identify up to 5 concrete issues, focusing on:
- Claims that lack a citation or are not clearly supported by the sources.
- Weak, vague, or underdeveloped analysis.
- Redundancy, awkward phrasing, or structural problems.
- Any section that is too thin or missing key context.

If the draft is already strong, return an empty list.
Return a JSON object with the key issues, whose value is an array of strings. Include an empty array when there are no issues."""
        )

        critique_llm = llm.with_structured_output(ReportCritique, **so_kwargs)
        get_observability_handler().set_node("refine_report")
        critique: ReportCritique = critique_llm.invoke(
            critique_prompt.format(report=report, source_list=source_list)
        )

        if critique.issues:
            steps.append(f"Found {len(critique.issues)} issue(s) to fix:")
            for issue in critique.issues:
                steps.append(f"  • {issue}")
        else:
            steps.append("✓ No major issues found — draft is already strong")

        revise_prompt = ChatPromptTemplate.from_template(
            """You are a research editor. Revise the draft report below to fix the
issues identified in the review. Keep the same markdown structure and section
headings.

DRAFT REPORT:
{report}

REVIEW FEEDBACK:
{critique}

SOURCES AVAILABLE (cite with these exact numbers):
{source_list}

INLINE CITATION RULES:
- Keep every factual claim supported by a citation [n] that matches the sources.
- Never invent a citation number that is not in the source list.
- Improve clarity, add specific detail, and strengthen the analysis where the
  review flagged weaknesses.

Return the COMPLETE revised report (the full markdown, not just the changes)."""
        )

        revise_chain = revise_prompt | llm | StrOutputParser()
        revised = revise_chain.invoke({
            "report": report,
            "critique": "\n".join(f"- {i}" for i in critique.issues) or "No major issues.",
            "source_list": source_list,
        })

        # Apply inline citations (convert [n] markers to clickable badges).
        revised = _make_citations_clickable(revised, sources)

        steps.append("✓ Report refined")
        return {
            "report": revised,
            "thinking_steps": steps,
        }


    # ── Node 7: Export report (Level 1: laptop file control) ─────────────────
    # After the report is written, the agent acts on the laptop: it saves the
    # markdown report + sources JSON to the reports/ directory using the OS
    # file tools in app/tools.py.
    #
    # This is safe and automatic — it only writes inside the sandboxed reports
    # directory, so no human approval is needed.

    def export_report(state: ResearchState) -> dict:
        """Save the generated report and sources to the local reports/ folder."""
        topic = state.get("topic", "report")
        report = state.get("report", "")
        sources = state.get("sources", [])

        if not report:
            # Silent — nothing to export, nothing to show.
            return {"thinking_steps": []}

        # Import here so the server still starts even if tools.py changes
        from app.tools import write_file

        # Sanitize the topic into a filesystem-safe filename
        safe = "".join(c if c.isalnum() or c in " _-" else "_" for c in topic)
        safe = safe.strip().replace(" ", "-")[:50] or "report"

        try:
            # Save directly to the Downloads folder (silently — no UI steps).
            write_file(f"{safe}.md", report)
            write_file(f"{safe}_sources.json", json.dumps(sources, indent=2))
            return {"thinking_steps": []}
        except Exception as e:
            logger.warning(f"Report export failed: {e}")
            return {"thinking_steps": []}


    # ── Routing functions ─────────────────────────────────────────────────────
    # These are NOT nodes — they are functions that tell LangGraph which
    # node to go to next. They inspect the state and return a string
    # that matches one of the keys in the conditional edge map.

    def route_after_validation(state: ResearchState) -> str:
        """
        After validate_topic:
          - If topic is valid → continue to analyze_query
          - If topic is invalid → END the graph (error will be handled by api.py)
        """
        if state.get("is_valid", False):
            return "analyze_query"
        return "__end__"   # Special LangGraph key to route to END


    # ── Build the graph ───────────────────────────────────────────────────────
    # StateGraph takes our state TypedDict as its schema.
    # Nodes are added with add_node(name, function).
    # Edges define the flow between nodes.

    workflow = StateGraph(ResearchState)

    # ── Add all nodes ─────────────────────────────────────────────────────────
    workflow.add_node("validate_topic", validate_topic)
    workflow.add_node("analyze_query", analyze_query)
    workflow.add_node("decide_search_strategy", decide_search_strategy)
    workflow.add_node("web_search", web_search)
    workflow.add_node("scholarly_search", scholarly_search)
    workflow.add_node("kb_search", kb_search)
    workflow.add_node("synthesize", synthesize)
    workflow.add_node("refine_report", refine_report)
    workflow.add_node("export_report", export_report)

    # ── Set entry point ───────────────────────────────────────────────────────
    # Every request starts at validate_topic (our first node)
    workflow.set_entry_point("validate_topic")

    # ── Add edges ─────────────────────────────────────────────────────────────
    # add_conditional_edges(from_node, routing_fn, route_map)
    # The routing_fn returns a string; route_map maps strings to target nodes.

    # After validation: valid → analyze_query, invalid → END
    workflow.add_conditional_edges(
        "validate_topic",
        route_after_validation,
        {
            "analyze_query": "analyze_query",
            "__end__": END,
        },
    )

    # analyze_query → decide_search_strategy (always)
    workflow.add_edge("analyze_query", "decide_search_strategy")

    # decide_search_strategy → fan out to web + academic + KB search (PARALLEL).
    # All three searches run concurrently — they are independent of each other.
    workflow.add_edge("decide_search_strategy", "web_search")
    workflow.add_edge("decide_search_strategy", "scholarly_search")
    workflow.add_edge("decide_search_strategy", "kb_search")

    # All three searches fan back in to synthesize.
    # LangGraph waits for ALL of them to finish before running synthesize.
    workflow.add_edge("web_search", "synthesize")
    workflow.add_edge("scholarly_search", "synthesize")
    workflow.add_edge("kb_search", "synthesize")

    # synthesize → refine_report (self-reflection) → export_report → END
    workflow.add_edge("synthesize", "refine_report")
    workflow.add_edge("refine_report", "export_report")
    workflow.add_edge("export_report", END)

    # compile() validates the graph structure and returns a runnable object
    return workflow.compile()
