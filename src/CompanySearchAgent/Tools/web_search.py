"""Web search tool, exposed in Ollama's tool-calling format.

The search service is chosen with SEARCH_PROVIDER in .env:
- "serper": Google results through Serper (https://serper.dev), including Google Maps
  business listings (topic "places").
- "tavily": Tavily search (https://tavily.com).

tavily_extract() is separate: the scraper uses it as a fallback for blocked or
JavaScript sites, whichever search provider is chosen.
"""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from src.config import Config
from src.logger import get_logger
from src.usage import record as record_usage

logger = get_logger(__name__)

SERPER_BASE_URL = "https://google.serper.dev"


def provider() -> str:
    """The search service in use. Read on every call, so a change on the Settings screen applies at once."""
    return Config.SEARCH_PROVIDER if Config.SEARCH_PROVIDER in ("serper", "tavily") else "tavily"

# Topics each provider supports. The first one is the default.
TOPICS = {
    "serper": ["general", "places", "news"],
    "tavily": ["general", "news", "finance"],
}
TOPIC_HELP = {
    "serper": (
        "'general' = Google web results. 'places' = Google Maps business listings: each "
        "result has the company name, full address, phone number and website, best for "
        "finding companies in a city or industrial area. 'news' = recent news. Default 'general'."
    ),
    "tavily": "Search category. Use 'news' for recent events. Default 'general'.",
}
# Serper returns one Google page (about 10 results) per credit, whatever 'num' is set to,
# so more results = more pages = 1 credit each.
SERPER_PAGE_SIZE = 10
SERPER_MAX_RESULTS = 50
MAX_RESULTS_HELP = {
    "serper": (
        f"How many results to return (1-{SERPER_MAX_RESULTS}). Default 10. Google gives about 10 results "
        "per page and each page costs 1 credit: 10 = 1 page, 20 = 2 pages, 50 = 5 pages. Use 20-50 "
        "for broad searches that list many companies."
    ),
    "tavily": "How many results to return (1-10). Default 5.",
}


def _tool_schema(provider: str) -> dict:
    """Schema the model sees. Ollama uses the OpenAI-style function format."""
    return {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the web for up-to-date information. Use it for facts about "
                "companies, people, news, or anything that may have changed recently. "
                "Returns a list of results with title, url and a text snippet."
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
                        "description": MAX_RESULTS_HELP[provider],
                    },
                    "topic": {
                        "type": "string",
                        "enum": TOPICS[provider],
                        "description": TOPIC_HELP[provider],
                    },
                    **({"country": {
                        "type": "string",
                        "description": (
                            "Two-letter country code to search Google in that country, e.g. 'in' India, "
                            "'de' Germany, 'us' United States, 'gb' United Kingdom, 'ae' UAE. Set it to "
                            "the country of the companies you are looking for. Leave empty for a global search."
                        ),
                    }} if provider == "serper" else {}),
                },
                "required": ["query"],
            },
        },
    }


def web_search_tool() -> dict:
    """The web_search schema for the provider in use now."""
    return _tool_schema(provider())


def _clean_link(url: str) -> str:
    """Drop Google tracking parameters (srsltid, utm_*...) so links are shorter and compare equal."""
    if not url or "?" not in url:
        return url or ""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k != "srsltid" and not k.startswith("utm_") and k not in ("gclid", "fbclid")]
    return urlunsplit(parts._replace(query=urlencode(query)))


def web_search(query: str, max_results: int | None = None, topic: str = "general", country: str = "",
               seen: set | None = None) -> str:
    """Run a search with the configured provider and return the results as plain text for the model.

    seen: keys of results already shown to the model in this session (Serper only). Those
    results are left out of the text and new keys are added, so the model never reads the
    same result twice."""
    prov = provider()
    limit = SERPER_MAX_RESULTS if prov == "serper" else 10
    default = SERPER_PAGE_SIZE if prov == "serper" else 5
    try:
        max_results = max(1, min(int(max_results), limit))
    except (TypeError, ValueError):
        max_results = default
    if topic not in TOPICS[prov]:
        topic = "general"
    country = (country or Config.SERPER_COUNTRY or "").strip().lower()
    if len(country) != 2 or not country.isalpha():
        country = ""  # global search

    logger.info("Searching (%s): %r (max_results=%s, topic=%s, country=%s)",
                prov, query, max_results, topic, country or "global")
    if prov == "serper":
        return _serper_search(query, max_results, topic, country, seen)
    return _tavily_search(query, max_results, topic)


def _serper_search(query: str, max_results: int, topic: str, country: str, seen: set | None = None) -> str:
    """Google results through Serper. topic: general -> /search, places -> /places, news -> /news.
    Fetches as many pages as needed for max_results (1 credit per page)."""
    api_key = Config.SERPER_API_KEY
    if not api_key:
        logger.error("SERPER_API_KEY is not set in .env")
        return "Error: SERPER_API_KEY is not set in .env"

    endpoint = {"general": "search", "places": "places", "news": "news"}[topic]
    result_key = {"general": "organic", "places": "places", "news": "news"}[topic]
    pages = -(-max_results // SERPER_PAGE_SIZE)  # round up
    results, this_search, kg, credits = [], set(), {}, 0
    for page in range(1, pages + 1):
        body = {"q": query, "page": page}
        if country:
            body["gl"] = country
        try:
            resp = requests.post(
                f"{SERPER_BASE_URL}/{endpoint}",
                headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
                json=body,
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
        except requests.RequestException as e:
            logger.error("Serper search failed for %r (page %d): %s", query, page, e)
            if not results:
                return f"Error: web search failed: {e}"
            break  # keep the pages we already have
        credits += data.get("credits", 1)
        record_usage("serper_credits", data.get("credits", 1))
        kg = kg or data.get("knowledgeGraph") or {}
        new = 0
        for r in data.get(result_key, []):
            if r.get("link"):
                r["link"] = _clean_link(r["link"])
            if "google.com/goto" in (r.get("website") or ""):
                r["website"] = ""  # Google redirect, not the real website
            key = r.get("link") or r.get("cid") or f"{r.get('title')}|{r.get('address')}"
            if key not in this_search:
                this_search.add(key)
                results.append(r)
                new += 1
        if new == 0:
            break  # Google has no more results for this query
    # Return every result we paid for, not just max_results, minus results already shown earlier.
    already = 0
    if seen is not None:
        fresh = []
        for r in results:
            key = r.get("link") or r.get("cid") or f"{r.get('title')}|{r.get('address')}"
            if key in seen:
                already += 1
            else:
                seen.add(key)
                fresh.append(r)
        results = fresh

    lines = []
    if topic == "places":
        for i, p in enumerate(results, 1):
            rating = f", rating {p['rating']} ({p.get('ratingCount', 0)} reviews)" if p.get("rating") else ""
            lines.append(
                f"[{i}] {p.get('title', '')}\n"
                f"Category: {p.get('category') or '-'}{rating}\n"
                f"Address: {p.get('address') or '-'}\n"
                f"Phone: {p.get('phoneNumber') or '-'}\n"
                f"Website: {p.get('website') or '- (not listed, search for the official site)'}\n"
            )
    else:
        if kg:
            attrs = "; ".join(f"{k}: {v}" for k, v in (kg.get("attributes") or {}).items())
            summary = " - ".join(x for x in (kg.get("title"), kg.get("type"), kg.get("description")) if x)
            lines.append(f"Google summary: {summary}" + (f"\n{attrs}" if attrs else "") +
                         (f"\nWebsite: {kg['website']}" if kg.get("website") else "") + "\n")
        for i, r in enumerate(results, 1):
            date = f" ({r['date']})" if r.get("date") else ""
            lines.append(f"[{i}] {r.get('title', '')}{date}\nURL: {r.get('link', '')}\n{r.get('snippet', '')}\n")

    if already:
        lines.append(f"({already} more results were left out because they were already shown in earlier searches.)")
    logger.info("Got %d new results for %r (%d already seen, credits used: %s)", len(results), query, already, credits)
    for r in results:
        logger.debug("  %s", r.get("link") or r.get("website") or r.get("title"))
    return "\n".join(lines) or "No results found."


def _tavily_search(query: str, max_results: int, topic: str) -> str:
    api_key = Config.TAVILY_API_KEY
    if not api_key:
        logger.error("TAVILY_API_KEY is not set in .env")
        return "Error: TAVILY_API_KEY is not set in .env"

    record_usage("tavily_search_calls")
    try:
        resp = requests.post(
            Config.TAVILY_URL,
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


def tavily_extract(urls: list[str]) -> list[tuple[str, str]]:
    """Fetch pages through Tavily's extract API (handles JavaScript sites and many blocked sites).
    Returns [(url, page_text)] for the pages that worked."""
    if not Config.TAVILY_API_KEY or not urls:
        return []
    extract_url = Config.TAVILY_URL.rsplit("/", 1)[0] + "/extract"
    logger.info("Tavily extract: %s", urls)
    record_usage("tavily_extract_calls")
    try:
        resp = requests.post(
            extract_url,
            headers={"Authorization": f"Bearer {Config.TAVILY_API_KEY}"},
            json={"urls": urls[:5], "extract_depth": "advanced"},
            timeout=90,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as e:
        logger.warning("Tavily extract failed: %s", e)
        return []
    return [(r.get("url", ""), r.get("raw_content") or "") for r in data.get("results", []) if r.get("raw_content")]


# Maps tool names the model may call to the Python functions that run them.
TOOLS = {"web_search": web_search}
