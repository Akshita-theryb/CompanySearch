"""Company search agent: questionnaire -> Ollama agent with tools -> master Excel file."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor

import requests

from src.config import Config
from src.CompanySearchAgent.agent_prompt import SYSTEM_PROMPT, build_task
from src.CompanySearchAgent.excel_store import MasterExcel, MasterFileLocked
from src.CompanySearchAgent.questionnaire import SearchRequest, ask_search_request
from src.CompanySearchAgent.Tools.save_companies import SAVE_COMPANIES_TOOL, Evidence, save_companies
from src.CompanySearchAgent.normalize import normalize_domain
from src.CompanySearchAgent.Tools.scrape_website import SCRAPE_WEBSITE_TOOL, format_site, scrape_site
from src.CompanySearchAgent.Tools.web_search import WEB_SEARCH_TOOL, web_search
from src.logger import get_logger

logger = get_logger(__name__)

TOOL_SCHEMAS = [WEB_SEARCH_TOOL, SCRAPE_WEBSITE_TOOL, SAVE_COMPANIES_TOOL]
MAX_NUDGES = 3  # times we push the model to continue when it stops below target
MAX_PARALLEL_SCRAPES = 5


def chat(messages: list, tools: list) -> dict:
    logger.debug("Calling Ollama with %d messages", len(messages))
    resp = requests.post(
        f"{Config.OLLAMA_URL}/api/chat",
        json={
            "model": Config.OLLAMA_MODEL,
            "messages": messages,
            "tools": tools,
            "stream": False,
            # Keep the model in memory between rounds (Ollama unloads it after 5 idle minutes by default,
            # and a long save or slow website could otherwise force a reload).
            "keep_alive": "30m",
            "options": {"num_ctx": Config.NUM_CTX, "num_predict": Config.NUM_PREDICT},
        },
        timeout=900,
    )
    resp.raise_for_status()
    data = resp.json()
    ns = 1e9  # Ollama reports durations in nanoseconds
    logger.info(
        "Ollama: %s prompt tokens (%s cached) read in %.1fs, %s tokens written in %.1fs",
        data.get("prompt_eval_count"), data.get("prompt_eval_cached_count", 0),
        (data.get("prompt_eval_duration") or 0) / ns, data.get("eval_count"), (data.get("eval_duration") or 0) / ns,
    )
    return data["message"]


def _call_args(call: dict) -> dict | None:
    """A tool call's arguments as a dict (Ollama sometimes sends them as a JSON string)."""
    args = call["function"].get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except json.JSONDecodeError:
            return None
    return args if isinstance(args, dict) else None


class SearchSession:
    """One client search: runs the agent until the target number of new companies is saved."""

    def __init__(self, request: SearchRequest, store: MasterExcel):
        self.request = request
        self.store = store
        self.evidence = Evidence()
        self.sites: dict[str, dict] = {}  # domain -> scraped website data (scrape each site once)
        self.searches: set[tuple] = set()  # searches already run (never pay twice for the same one)
        self.seen_results: set = set()     # search results already shown to the model
        # Websites of companies that were in the master file before this search started.
        self.known_domains = {d for d in (normalize_domain(c["Website"]) for c in store.companies) if d}
        self.new_companies = 0
        self.tools = {
            "web_search": self._web_search,
            "scrape_website": self._scrape_website,
            "save_companies": self._save_companies,
        }

    # Tool wrappers: record every result as evidence for verification.
    def _web_search(self, query: str = "", max_results: int | None = None, topic: str = "general",
                    country: str = "", **_) -> str:
        key = (" ".join(query.lower().split()), topic, (country or "").lower(), max_results)
        if key in self.searches:
            return ("You already ran this exact search; its results are above. Use a different query, "
                    "area, topic or country, or more results to get the next pages.")
        self.searches.add(key)
        out = web_search(query, max_results, topic, country, seen=self.seen_results)
        self.evidence.add(out)
        return out

    def _store_site(self, url: str, site: dict):
        self.evidence.add(format_site(site, full=True))  # full text, so every detail can be verified
        self.sites[normalize_domain(url)] = site
        if site.get("domain"):
            self.sites[site["domain"]] = site  # redirects, e.g. example.in -> example.com

    def get_site(self, url: str) -> dict | None:
        """Scraped data for a website, from cache or by scraping it now."""
        domain = normalize_domain(url)
        if not domain:
            return None
        if domain not in self.sites:
            self._store_site(url, scrape_site(url))
        return self.sites[domain]

    def prefetch_sites(self, calls: list[dict]):
        """Scrape every website the model asked for in this round at the same time, instead of
        one after another (5 sites: about 12s instead of 45s)."""
        urls = []
        for call in calls:
            args = _call_args(call) if call["function"]["name"] == "scrape_website" else None
            domain = normalize_domain((args or {}).get("url", ""))
            if domain and domain not in self.sites and domain not in self.known_domains \
                    and domain not in {normalize_domain(u) for u in urls}:
                urls.append(args["url"])
        if len(urls) < 2:
            return
        logger.info("Scraping %d websites in parallel", len(urls))
        with ThreadPoolExecutor(max_workers=min(len(urls), MAX_PARALLEL_SCRAPES)) as pool:
            for url, site in zip(urls, pool.map(scrape_site, urls)):
                self._store_site(url, site)

    def _scrape_website(self, url: str = "", **_) -> str:
        domain = normalize_domain(url)
        if not domain:
            return "Error: give a website URL or domain, e.g. https://www.example.com"
        if domain in self.known_domains:
            return f"Skipped: {domain} is already in the master file. Look for a different company."
        return format_site(self.get_site(url))

    def _save_companies(self, companies=None, **_) -> str:
        if isinstance(companies, str):
            try:
                companies = json.loads(companies)
            except json.JSONDecodeError:
                return "Error: 'companies' is not valid JSON."
        msg, added = save_companies(companies or [], self.store, self.request, self.evidence, self.get_site)
        self.new_companies += added
        progress = f"Progress: {self.new_companies}/{self.request.target} new companies."
        print(f"  [saved] {progress}")
        return f"{msg}\n{progress}"

    def _run_tool(self, call: dict) -> tuple[str, str]:
        name = call["function"]["name"]
        args = _call_args(call)
        if args is None:
            return name, f"Error: arguments for {name} are not valid JSON."
        logger.info("Tool call: %s(%s)", name, json.dumps(args, ensure_ascii=False)[:300])

        func = self.tools.get(name)
        if not func:
            logger.warning("Model asked for unknown tool %r", name)
            return name, f"Error: unknown tool '{name}'. Available: {', '.join(self.tools)}"
        try:
            return name, func(**args)
        except Exception as e:  # noqa: BLE001 - report tool errors back to the model
            logger.exception("Tool %s failed", name)
            return name, f"Error: {name} failed: {e}"

    def run(self) -> str:
        target = self.request.target
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_task(self.request, self.store.existing_names(self.request.industry_type))},
        ]
        nudges = 0

        for round_no in range(1, Config.MAX_TOOL_ROUNDS + 1):
            msg = chat(messages, TOOL_SCHEMAS)
            messages.append(msg)
            calls = msg.get("tool_calls") or []

            if not calls:
                if self.new_companies >= target or nudges >= MAX_NUDGES:
                    logger.info("Agent finished after %d round(s)", round_no)
                    return msg.get("content", "")
                nudges += 1
                logger.info("Model stopped at %d/%d, nudging (%d/%d)", self.new_companies, target, nudges, MAX_NUDGES)
                messages.append({"role": "user", "content": (
                    f"Progress is {self.new_companies}/{target} new companies. Keep going: try different "
                    "search queries, nearby industrial areas, directory sites and related products. "
                    "If you are certain no more matching companies can be found, reply with a short summary."
                )})
                continue

            self.prefetch_sites(calls)
            for call in calls:
                name, result = self._run_tool(call)
                messages.append({"role": "tool", "tool_name": name, "content": result})

            if self.new_companies >= target:
                logger.info("Target reached: %d/%d", self.new_companies, target)
                return f"Target reached: {self.new_companies} new companies saved."

        logger.warning("Hit MAX_TOOL_ROUNDS (%d)", Config.MAX_TOOL_ROUNDS)
        return f"Stopped after {Config.MAX_TOOL_ROUNDS} rounds with {self.new_companies}/{target} new companies."


def _flush(store: MasterExcel):
    """Make sure everything is written, even if the user had the file open in Excel."""
    while store.unsaved:
        try:
            store.save()
        except MasterFileLocked:
            input(f"\n'{store.path.name}' is open in Excel. Close it and press Enter to save...")


def main():
    if not Config.OLLAMA_MODEL:
        logger.critical("OLLAMA_MODEL is not set in .env")
        sys.exit("OLLAMA_MODEL is not set in .env")

    logger.info("Agent started: model=%s url=%s", Config.OLLAMA_MODEL, Config.OLLAMA_URL)
    print(f"Company Search Agent  |  model: {Config.OLLAMA_MODEL}")
    print(f"Master file: {Config.MASTER_FILE}")

    store = MasterExcel(Config.MASTER_FILE)
    while True:
        try:
            request = ask_search_request()
        except (EOFError, KeyboardInterrupt):
            break
        if request is None:
            break

        logger.info("Search request: %s", request)
        session = SearchSession(request, store)
        print("\nSearching... (this can take several minutes)\n")
        try:
            summary = session.run()
        except requests.RequestException as e:
            logger.exception("Error talking to Ollama")
            summary = f"Error talking to Ollama: {e}"
        except KeyboardInterrupt:
            summary = "Stopped by user."
        _flush(store)

        print(f"\n{summary}")
        print(f"New companies this search: {session.new_companies}/{request.target}")
        print(f"Master file now has {len(store.companies)} companies, {store.contact_count()} contacts: {store.path}")

        try:
            again = input("\nRun another search? (y/n) > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            break
        if again not in ("y", "yes"):
            break
    _flush(store)


if __name__ == "__main__":
    main()
