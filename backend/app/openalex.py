"""
openalex.py — Scholarly research via the OpenAlex API.

OpenAlex (https://openalex.org) is a free, open catalog of scholarly works —
papers, authors, institutions, etc. It requires no API key.

This module searches OpenAlex for academic papers relevant to a research query
and returns them in a compact format for the report synthesizer.
"""

import json
import urllib.parse
import urllib.request

OPENALEX_BASE = "https://api.openalex.org/works"


def search_openalex(query: str, limit: int = 8) -> list:
    """
    Search OpenAlex for scholarly works matching `query`.

    Returns a list of dicts:
        {title, authors, year, cited_by, url}
    """
    if not query.strip():
        return []

    params = urllib.parse.urlencode({
        "search": query,
        "per-page": limit,
        "sort": "relevance_score:desc",
    })
    url = f"{OPENALEX_BASE}?{params}"

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "agentic-researcher/1.0 (mailto:research@example.com)"},
    )

    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    papers = []
    for work in data.get("results", []):
        authors = [
            a["author"]["display_name"]
            for a in work.get("authorships", [])
        ][:3]
        papers.append({
            "title": work.get("title") or "Untitled",
            "authors": authors,
            "year": work.get("publication_year"),
            "cited_by": work.get("cited_by_count", 0),
            "url": work.get("doi") or work.get("id") or "",
        })

    return papers
