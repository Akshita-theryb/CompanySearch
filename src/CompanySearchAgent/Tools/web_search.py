"""Tavily-backed web search tool, exposed in Ollama's tool-calling format."""

import requests

from src.config import Config
from src.logger import get_logger

logger = get_logger(__name__)

TAVILY_URL = "https://api.tavily.com/search"

# Schema the model sees. Ollama uses the OpenAI-style function format.
WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Search the web for up-to-date information. Use it for facts about "
            "companies, people, news, or anything that may have changed recently. "
            "Returns a short answer plus a list of sources with title, url and content."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The search query, written like a search engine query.",
                },
                "max_results": {
                    "type": "integer",
                    "description": "How many results to return (1-10). Default 5.",
                },
                "topic": {
                    "type": "string",
                    "enum": ["general", "news", "finance"],
                    "description": "Search category. Use 'news' for recent events. Default 'general'.",
                },
            },
            "required": ["query"],
        },
    },
}


def web_search(query: str, max_results: int = 5, topic: str = "general") -> str:
    """Run a Tavily search and return the results as plain text for the model."""
    api_key = Config.TAVILY_API_KEY
    if not api_key:
        logger.error("TAVILY_API_KEY is not set in .env")
        return "Error: TAVILY_API_KEY is not set in .env"

    try:
        max_results = max(1, min(int(max_results), 10))
    except (TypeError, ValueError):
        max_results = 5
    if topic not in ("general", "news", "finance"):
        topic = "general"

    logger.info("Searching: %r (max_results=%s, topic=%s)", query, max_results, topic)
    try:
        resp = requests.post(
            TAVILY_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "query": query,
                "max_results": max_results,
                "topic": topic,
                "search_depth": "advanced",
                "include_answer": True,
            },
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as e:
        logger.error("Web search failed for %r: %s", query, e)
        return f"Error: web search failed: {e}"

    results = data.get("results", [])
    logger.info("Got %d results for %r", len(results), query)
    for r in results:
        logger.debug("  %s", r.get("url"))

    lines = []
    if data.get("answer"):
        lines.append(f"Summary: {data['answer']}\n")
    for i, r in enumerate(results, 1):
        lines.append(f"[{i}] {r.get('title', '')}\nURL: {r.get('url', '')}\n{r.get('content', '')}\n")
    return "\n".join(lines) or "No results found."


# Maps tool names the model may call to the Python functions that run them.
TOOLS = {"web_search": web_search}
