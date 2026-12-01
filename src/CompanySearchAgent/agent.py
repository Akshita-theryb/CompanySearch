"""Company search agent: questionnaire -> Ollama agent with tools -> master Excel file."""

import json
import sys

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


def chat(messages: list, tools: list) -> dict:
    logger.debug("Calling Ollama with %d messages", len(messages))
    resp = requests.post(
        f"{Config.OLLAMA_URL}/api/chat",
        json={
            "model": Config.OLLAMA_MODEL,
            "messages": messages,
            "tools": tools,
            "stream": False,
            "options": {"num_ctx": Config.NUM_CTX, "num_predict": Config.NUM_PREDICT},
        },
        timeout=900,
    )
    resp.raise_for_status()
    return resp.json()["message"]


class SearchSession:
    """One client search: runs the agent until the target number of new companies is saved."""

    def __init__(self, request: SearchRequest, store: MasterExcel):
        self.request = request
        self.store = store
        self.evidence = Evidence()
        self.sites: dict[str, dict] = {}  # domain -> scraped website data (scrape each site once)
        self.new_companies = 0
        self.tools = {
            "web_search": self._web_search,
            "scrape_website": self._scrape_website,
            "save_companies": self._save_companies,
        }

    # Tool wrappers: record every result as evidence for verification.
    def _web_search(self, query: str = "", max_results: int = 5, topic: str = "general", **_) -> str:
        out = web_search(query, max_results, topic)
        self.evidence.add(out)
        return out

    def get_site(self, url: str) -> dict | None:
        """Scraped data for a website, from cache or by scraping it now."""
        domain = normalize_domain(url)
        if not domain:
            return None
        if domain not in self.sites:
            site = scrape_site(url)
            self.evidence.add(format_site(site))
            self.sites[domain] = site
            if site.get("domain"):
                self.sites[site["domain"]] = site  # redirects, e.g. example.in -> example.com
        return self.sites[domain]

    def _scrape_website(self, url: str = "", **_) -> str:
        if not normalize_domain(url):
            return "Error: give a website URL or domain, e.g. https://www.example.com"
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
        args = call["function"].get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except json.JSONDecodeError:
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
