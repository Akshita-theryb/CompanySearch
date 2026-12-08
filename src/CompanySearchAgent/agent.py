"""Company search agent: questionnaire -> Ollama agent with tools -> master Excel file."""

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

import requests

from src.config import Config
from src.CompanySearchAgent.agent_prompt import SYSTEM_PROMPT, build_task
from src.CompanySearchAgent.excel_store import MasterExcel, MasterFileLocked
from src.CompanySearchAgent.questionnaire import SearchRequest, ask_search_request
from src.CompanySearchAgent.Tools.save_companies import SAVE_COMPANIES_TOOL, Evidence, save_companies
from src.CompanySearchAgent.normalize import normalize_domain, site_key
from src.CompanySearchAgent.Tools.scrape_website import SCRAPE_WEBSITE_TOOL, format_site, scrape_site
from src.CompanySearchAgent.Tools.web_search import web_search, web_search_tool
from src.logger import get_logger
from src import usage

logger = get_logger(__name__)

def tool_schemas() -> list[dict]:
    """Built per run: web_search's schema depends on the provider chosen in Settings."""
    return [web_search_tool(), SCRAPE_WEBSITE_TOOL, SAVE_COMPANIES_TOOL]


MAX_NUDGES = 3  # times we push the model to continue when it stops below target
MAX_PARALLEL_SCRAPES = 5


def chat(messages: list, tools: list) -> tuple[dict, dict]:
    """One model reply. Returns (message, stats) - stats are Ollama's token counts and timings."""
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
    stats = {
        "prompt_tokens": data.get("prompt_eval_count") or 0,
        "cached_tokens": data.get("prompt_eval_cached_count") or 0,
        "read_s": round((data.get("prompt_eval_duration") or 0) / ns, 2),
        "written_tokens": data.get("eval_count") or 0,
        "write_s": round((data.get("eval_duration") or 0) / ns, 2),
    }
    logger.info(
        "Ollama: %s prompt tokens (%s cached) read in %.1fs, %s tokens written in %.1fs",
        data.get("prompt_eval_count"), data.get("prompt_eval_cached_count", 0),
        stats["read_s"], data.get("eval_count"), stats["write_s"],
    )
    return data["message"], stats


def _call_args(call: dict) -> dict | None:
    """A tool call's arguments as a dict (Ollama sometimes sends them as a JSON string)."""
    args = call["function"].get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except json.JSONDecodeError:
            return None
    return args if isinstance(args, dict) else None


TEXT_PREVIEW = 2000  # characters of the model's content/thinking kept in an llm_round event

# Running totals tracked for every run (see the "totals" event).
EMPTY_TOTALS = {
    "serper_credits": 0, "tavily_search_calls": 0, "tavily_extract_calls": 0,
    "sites_scraped": 0, "sites_tavily_fallback": 0,
    "prompt_tokens": 0, "cached_tokens": 0, "written_tokens": 0, "ollama_read_s": 0.0, "ollama_write_s": 0.0,
}


class SearchSession:
    """One client search: runs the agent until the target number of new companies is saved.

    emit(type, **data) is called at every step (Ollama round, tool start/finish, save...) so a UI
    can follow the run; stop_event ends the run cleanly after the current step.
    """

    def __init__(self, request: SearchRequest, store: MasterExcel,
                 emit: Callable[..., None] | None = None, stop_event: threading.Event | None = None):
        self.request = request
        self.store = store
        self._emit = emit
        self.stop_event = stop_event or threading.Event()
        self.stopped = False
        self.round = 0
        self.totals = dict(EMPTY_TOTALS)
        self._totals_lock = threading.Lock()
        self.evidence = Evidence()
        self.sites: dict[str, dict] = {}  # domain -> scraped website data (scrape each site once)
        self.searches: set[tuple] = set()  # searches already run (never pay twice for the same one)
        self.queries: list[str] = []       # the same searches in order, listed for the next cycle
        self.cycle = 0
        self._start_count = len(store.companies)  # companies after this index were saved by this search
        self.seen_results: set = set()     # search results already shown to the model
        # Websites of companies that were in the master file before this search started.
        self.known_domains = {d for d in (site_key(c["Website"]) for c in store.companies) if d}
        self.new_companies = 0
        self.tool_schemas = tool_schemas()  # fixed for the whole run, even if Settings change meanwhile
        self.tools = {
            "web_search": self._web_search,
            "scrape_website": self._scrape_website,
            "save_companies": self._save_companies,
        }

    def emit(self, type_: str, **data):
        if self._emit is None:
            return
        try:
            self._emit(type_, **data)
        except Exception:  # noqa: BLE001 - tracking must never break the search
            logger.exception("Event hook failed for %s", type_)

    def _add_totals(self, kind: str, amount: float = 1):
        with self._totals_lock:
            if kind in self.totals:
                self.totals[kind] = round(self.totals[kind] + amount, 2)

    def _emit_totals(self):
        with self._totals_lock:
            totals = dict(self.totals)
        self.emit("totals", **totals)

    # Tool wrappers: record every result as evidence for verification.
    def _web_search(self, query: str = "", max_results: int | None = None, topic: str = "general",
                    country: str = "", **_) -> str:
        key = (" ".join(query.lower().split()), topic, (country or "").lower(), max_results)
        if key in self.searches:
            return ("You already ran this exact search; its results are above. Use a different query, "
                    "area, topic or country, or more results to get the next pages.")
        self.searches.add(key)
        where = ", ".join(p for p in (topic if topic != "general" else "", (country or "").lower()) if p)
        self.queries.append(f"{query} ({where})" if where else query)
        out = web_search(query, max_results, topic, country, seen=self.seen_results)
        self.evidence.add(out)
        return out

    def _store_site(self, url: str, site: dict):
        self._add_totals("sites_scraped")
        if site.get("tavily_fallback"):
            self._add_totals("sites_tavily_fallback")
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
            if domain and domain not in self.sites and site_key(domain) not in self.known_domains \
                    and domain not in {normalize_domain(u) for u in urls}:
                urls.append(args["url"])
        if len(urls) < 2:
            return
        logger.info("Scraping %d websites in parallel", len(urls))
        self.emit("scrape_prefetch", round=self.round, urls=urls)
        with ThreadPoolExecutor(max_workers=min(len(urls), MAX_PARALLEL_SCRAPES)) as pool:
            for url, site in zip(urls, pool.map(scrape_site, urls)):
                self._store_site(url, site)

    def _scrape_website(self, url: str = "", **_) -> str:
        domain = normalize_domain(url)
        if not domain:
            return "Error: give a website URL or domain, e.g. https://www.example.com"
        if site_key(domain) in self.known_domains:
            return f"Skipped: {domain} is already in the master file. Look for a different company."
        return format_site(self.get_site(url))

    def _save_companies(self, companies=None, **_) -> str:
        if isinstance(companies, str):
            try:
                companies = json.loads(companies)
            except json.JSONDecodeError:
                return "Error: 'companies' is not valid JSON."
        report: dict = {}
        with self.store.lock:  # nobody reads half-saved companies
            msg, added = save_companies(companies or [], self.store, self.request, self.evidence, self.get_site,
                                        report=report)
        self.new_companies += added
        progress = f"Progress: {self.new_companies}/{self.request.target} new companies."
        print(f"  [saved] {progress}")
        if report:
            self.emit("save", **report, progress=[self.new_companies, self.request.target])
            if report.get("file_written"):
                self.emit("excel_saved", companies=len(self.store.companies), contacts=self.store.contact_count())
            elif report.get("file_locked"):
                self.emit("excel_locked", path=str(self.store.path))
        return f"{msg}\n{progress}"

    def _run_tool(self, call: dict, call_id: str = "") -> tuple[str, str]:
        name = call["function"]["name"]
        args = _call_args(call)
        self.emit("tool_started", round=self.round, call_id=call_id, tool=name,
                  args=args if args is not None else call["function"].get("arguments"))
        started = time.monotonic()
        name, result = self._run_tool_inner(name, args)
        self.emit("tool_finished", round=self.round, call_id=call_id, tool=name,
                  duration_s=round(time.monotonic() - started, 2), chars=len(result),
                  error=result.startswith("Error"), result=result)
        return name, result

    def _run_tool_inner(self, name: str, args: dict | None) -> tuple[str, str]:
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
        """Run cycles until the target is reached, the user stops, a cycle adds nothing, or MAX_CYCLES."""
        target = self.request.target
        max_cycles = Config.MAX_CYCLES
        unsubscribe = usage.listen(self._add_totals)
        try:
            resume = None
            for cycle in range(1, max_cycles + 1):
                self.cycle = cycle
                before = self.new_companies
                self.emit("cycle_started", cycle=cycle, max_cycles=max_cycles,
                          progress=[self.new_companies, target], reason=resume and resume["reason"])
                outcome, summary = self._loop(self._cycle_messages(resume), target)
                if outcome in ("target", "stopped"):
                    return summary
                # outcome is "max_rounds" or "gave_up": below target.
                if self.new_companies == before:
                    logger.info("Cycle %d added no companies; not starting another", cycle)
                    return f"{summary} Cycle {cycle} found no new companies, so no further cycle was started."
                if cycle == max_cycles:
                    return f"{summary} All {max_cycles} cycles used."
                reason = ("used all its rounds" if outcome == "max_rounds"
                          else "stopped because the model could not find more")
                logger.info("Cycle %d %s at %d/%d; starting cycle %d", cycle, reason, self.new_companies,
                            target, cycle + 1)
                resume = {"cycle": cycle + 1, "max_cycles": max_cycles, "reason": reason,
                          "done": self.new_companies, "queries": list(self.queries)}
            raise AssertionError("unreachable: the last cycle always returns")
        finally:
            unsubscribe()
            self._emit_totals()

    def _cycle_messages(self, resume: dict | None) -> list[dict]:
        """A fresh conversation for a cycle. Later cycles also skip everything saved so far."""
        existing = self.store.existing_names(self.request.industry_type)
        if resume:
            self.known_domains |= {d for d in (site_key(c["Website"]) for c in self.store.companies) if d}
            saved_now = [c["CompanyName"] for c in self.store.companies[self._start_count:]]
            existing = list(dict.fromkeys(saved_now + existing))  # this search's companies first, no repeats
        return [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_task(self.request, existing, resume)},
        ]

    def _stop_now(self) -> tuple[str, str] | None:
        if not self.stop_event.is_set():
            return None
        self.stopped = True
        logger.info("Stopped by user at %d/%d", self.new_companies, self.request.target)
        return "stopped", f"Stopped by user with {self.new_companies}/{self.request.target} new companies saved."

    def _loop(self, messages: list, target: int) -> tuple[str, str]:
        """One cycle. Returns (outcome, summary); outcome is target, stopped, gave_up or max_rounds."""
        nudges = 0
        for round_no in range(1, Config.MAX_TOOL_ROUNDS + 1):
            if (stopped := self._stop_now()):
                return stopped
            self.round = round_no
            msg, stats = chat(messages, self.tool_schemas)
            messages.append(msg)
            calls = msg.get("tool_calls") or []
            for key, total in (("prompt_tokens", "prompt_tokens"), ("cached_tokens", "cached_tokens"),
                               ("written_tokens", "written_tokens"), ("read_s", "ollama_read_s"),
                               ("write_s", "ollama_write_s")):
                self._add_totals(total, stats[key])
            self.emit("llm_round", round=round_no, max_rounds=Config.MAX_TOOL_ROUNDS, cycle=self.cycle, **stats,
                      content=(msg.get("content") or "")[:TEXT_PREVIEW],
                      thinking=(msg.get("thinking") or "")[:TEXT_PREVIEW],
                      tool_calls=[c["function"]["name"] for c in calls])
            self._emit_totals()

            if not calls:
                if self.new_companies >= target:
                    logger.info("Agent finished after %d round(s)", round_no)
                    return "target", msg.get("content", "")
                if nudges >= MAX_NUDGES:
                    logger.info("Model gave up at %d/%d after %d round(s)", self.new_companies, target, round_no)
                    return "gave_up", (msg.get("content") or "").strip() or (
                        f"Model stopped with {self.new_companies}/{target} new companies.")
                nudges += 1
                logger.info("Model stopped at %d/%d, nudging (%d/%d)", self.new_companies, target, nudges, MAX_NUDGES)
                self.emit("nudge", n=nudges, max=MAX_NUDGES, progress=[self.new_companies, target])
                messages.append({"role": "user", "content": (
                    f"Progress is {self.new_companies}/{target} new companies. Keep going: try different "
                    "search queries, nearby industrial areas, directory sites and related products. "
                    "If you are certain no more matching companies can be found, reply with a short summary."
                )})
                continue

            if (stopped := self._stop_now()):
                return stopped
            self.prefetch_sites(calls)
            for i, call in enumerate(calls, 1):
                if (stopped := self._stop_now()):
                    return stopped
                name, result = self._run_tool(call, f"{self.cycle}.{round_no}.{i}")
                messages.append({"role": "tool", "tool_name": name, "content": result})
            self._emit_totals()

            if self.new_companies >= target:
                logger.info("Target reached: %d/%d", self.new_companies, target)
                return "target", f"Target reached: {self.new_companies} new companies saved."

        logger.warning("Hit MAX_TOOL_ROUNDS (%d) in cycle %d", Config.MAX_TOOL_ROUNDS, self.cycle)
        return "max_rounds", (f"Cycle {self.cycle} used all {Config.MAX_TOOL_ROUNDS} rounds with "
                              f"{self.new_companies}/{target} new companies.")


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
