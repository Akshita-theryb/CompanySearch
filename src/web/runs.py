"""Background search runs for the web UI: one run at a time, every step recorded as an event.

- Each run's events are appended to logs/runs/<run_id>.jsonl, so history survives restarts.
- Live viewers subscribe to a Broker; events are pushed to them from the run thread.
- A flusher thread keeps retrying the master file save while it is locked (open in Excel).
"""

import asyncio
import json
import threading
import uuid
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Callable

import requests

from src.CompanySearchAgent.agent import EMPTY_TOTALS, SearchSession
from src.CompanySearchAgent.excel_store import MasterExcel, MasterFileLocked
from src.CompanySearchAgent.questionnaire import SearchRequest
from src.config import Config
from src.logger import get_logger

logger = get_logger(__name__)

PREVIEW_CHARS = 400        # tool result text sent in the live stream; the rest is loaded on demand
LOCKED_RETRY_S = 10        # how often to retry saving while the master file is open in Excel
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
FINAL_STATUSES = ("finished", "failed", "stopped")


def now_ts() -> str:
    return datetime.now().strftime(TS_FORMAT)


def public_event(event: dict) -> dict:
    """Event as sent to browsers: big tool results are cut to a preview (full text: /full endpoint)."""
    if "result" not in event:
        return event
    out = {k: v for k, v in event.items() if k != "result"}
    out["preview"] = event["result"][:PREVIEW_CHARS]
    return out


# ---------------------------------------------------------------- live fan-out
class Broker:
    """Thread-safe publish -> asyncio subscribers (one queue per open browser stream)."""

    def __init__(self):
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self._lock = threading.Lock()

    def subscribe(self) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue]:
        sub = (asyncio.get_running_loop(), asyncio.Queue())
        with self._lock:
            self._subs.add(sub)
        return sub

    def unsubscribe(self, sub):
        with self._lock:
            self._subs.discard(sub)

    def publish(self, item: dict):
        with self._lock:
            subs = list(self._subs)
        for loop, queue in subs:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:  # loop closed (server shutting down)
                self.unsubscribe((loop, queue))


# ---------------------------------------------------------------- run state
def summarize(run_id: str, events: list[dict]) -> dict:
    """Run state built from its events (the same function for live runs and for history)."""
    state = {
        "run_id": run_id, "status": "queued", "brief": {}, "target": 0, "new_companies": 0,
        "round": 0, "max_rounds": Config.MAX_TOOL_ROUNDS, "cycle": 0, "max_cycles": Config.MAX_CYCLES, "started": None, "ended": None,
        "elapsed_s": 0, "summary": "", "error": None, "totals": dict(EMPTY_TOTALS),
        "last_seq": 0, "excel_locked": False, "stop_requested": False,
    }
    for e in events:
        t = e["type"]
        state["last_seq"] = e["seq"]
        if t == "run_queued":
            state["brief"] = e["brief"]
            state["target"] = e["brief"].get("target", 0)
            state["queued_at"] = e["ts"]
        elif t == "run_started":
            state["status"] = "running"
            state["started"] = e["ts"]
            state["max_rounds"] = e.get("max_rounds", state["max_rounds"])
            state["max_cycles"] = e.get("max_cycles", 1)  # runs from before cycles existed had one
        elif t == "cycle_started":
            state["cycle"] = e["cycle"]
            state["max_cycles"] = e.get("max_cycles", state["max_cycles"])
        elif t == "llm_round":
            state["round"] = e["round"]
        elif t == "save":
            state["new_companies"] = e["progress"][0]
        elif t == "totals":
            state["totals"] = {k: e.get(k, v) for k, v in EMPTY_TOTALS.items()}
        elif t == "excel_locked":
            state["excel_locked"] = True
        elif t == "excel_saved":
            state["excel_locked"] = False
        elif t == "stop_requested":
            state["stop_requested"] = True
        elif t == "run_finished":
            state.update(status=e["status"], ended=e["ts"], summary=e.get("summary", ""), error=e.get("error"),
                         new_companies=e.get("new_companies", state["new_companies"]))
            if e.get("totals"):
                state["totals"] = e["totals"]
    if state["started"]:
        end = datetime.strptime(state["ended"], TS_FORMAT) if state["ended"] else datetime.now()
        state["elapsed_s"] = int((end - datetime.strptime(state["started"], TS_FORMAT)).total_seconds())
    return state


class RunLog:
    """Events of one run: kept in memory while live, always appended to a JSONL file."""

    def __init__(self, path: Path, events: list[dict] | None = None):
        self.path = path
        self.run_id = path.stem
        self.events: list[dict] = events or []
        self._lock = threading.Lock()

    @classmethod
    def load(cls, path: Path) -> "RunLog":
        events = []
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        events.append(json.loads(line))
                    except json.JSONDecodeError:  # half-written last line after a crash
                        logger.warning("Skipping a broken line in %s", path.name)
        return cls(path, events)

    def append(self, type_: str, **data) -> dict:
        with self._lock:
            event = {"seq": len(self.events) + 1, "ts": now_ts(), "run_id": self.run_id, "type": type_, **data}
            self.events.append(event)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
            return event

    def after(self, seq: int) -> list[dict]:
        with self._lock:
            return self.events[seq:]  # seq n is at index n-1

    def get(self, seq: int) -> dict | None:
        with self._lock:
            return self.events[seq - 1] if 0 < seq <= len(self.events) else None

    def state(self) -> dict:
        with self._lock:
            events = list(self.events)
        return summarize(self.run_id, events)


class RunActive(Exception):
    """A run is already in progress (only one run at a time may write the master file)."""

    def __init__(self, run_id: str):
        super().__init__(f"Run {run_id} is already in progress")
        self.run_id = run_id


# ---------------------------------------------------------------- manager
class RunManager:
    def __init__(self, store: MasterExcel, runs_dir: Path,
                 session_factory: Callable[..., SearchSession] = SearchSession,
                 locked_retry_s: float = LOCKED_RETRY_S):
        self.store = store
        self.runs_dir = Path(runs_dir)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.session_factory = session_factory
        self.locked_retry_s = locked_retry_s
        self.broker = Broker()        # everything for the global stream (run states, excel changes)
        self.run_brokers: dict[str, Broker] = {}
        self._lock = threading.Lock()
        self._active: tuple[RunLog, threading.Event] | None = None
        self._live: dict[str, RunLog] = {}       # runs started by this process
        self._history: dict[str, dict] = {}     # run_id -> state, for runs from earlier processes
        self.excel_locked = False
        self._waiting_log: RunLog | None = None  # run whose rows are waiting for a locked file
        self._closing = threading.Event()
        self._load_history()
        self._flusher = threading.Thread(target=self._flush_loop, name="excel-flusher", daemon=True)
        self._flusher.start()

    # ---- history
    def _load_history(self):
        for path in sorted(self.runs_dir.glob("*.jsonl")):
            log = RunLog.load(path)
            state = log.state()
            if state["status"] not in FINAL_STATUSES:
                # The server stopped while this run was going: record that it did not finish.
                log.append("run_finished", status="failed", summary="The server stopped during this run.",
                           error="server stopped", new_companies=state["new_companies"], totals=state["totals"])
                state = log.state()
            self._history[log.run_id] = state

    def list_runs(self) -> list[dict]:
        states = dict(self._history)
        for run_id, log in list(self._live.items()):
            states[run_id] = log.state()
        return sorted(states.values(), key=lambda s: s.get("queued_at") or s.get("started") or "", reverse=True)

    def log(self, run_id: str) -> RunLog | None:
        if run_id in self._live:
            return self._live[run_id]
        path = self.runs_dir / f"{run_id}.jsonl"
        if "/" in run_id or "\\" in run_id or not path.exists():
            return None
        return RunLog.load(path)

    def delete_runs(self, run_ids: list[str]) -> tuple[list[str], list[str]]:
        """Remove runs from the history (their log files). The companies they saved stay in the master file.
        The running search cannot be deleted. Returns (deleted, skipped)."""
        deleted, skipped = [], []
        with self._lock:
            active = self._active[0].run_id if self._active else None
            for run_id in dict.fromkeys(run_ids):
                path = self.runs_dir / f"{run_id}.jsonl"
                if (run_id == active or not run_id or "/" in run_id or "\\" in run_id or ".." in run_id
                        or not path.exists()):
                    skipped.append(run_id)
                    continue
                path.unlink()
                self._history.pop(run_id, None)
                self._live.pop(run_id, None)
                self.run_brokers.pop(run_id, None)
                deleted.append(run_id)
        if deleted:
            logger.info("Deleted %d run(s) from history: %s", len(deleted), ", ".join(deleted))
            self.broker.publish({"type": "runs_deleted", "run_ids": deleted})
        return deleted, skipped

    def active_run_id(self) -> str | None:
        with self._lock:
            return self._active[0].run_id if self._active else None

    # ---- events
    def _emit(self, log: RunLog, type_: str, **data):
        event = log.append(type_, **data)
        broker = self.run_brokers.get(log.run_id)
        if broker:
            broker.publish(event)
        self.broker.publish({"type": "run_state", "state": log.state()})
        if type_ in ("save", "excel_saved", "excel_locked"):
            if type_ == "excel_locked":
                self.excel_locked = True
                self._waiting_log = log
            elif type_ == "excel_saved":
                self.excel_locked = False
                waiting, self._waiting_log = self._waiting_log, None
                if waiting is not None and waiting is not log and waiting.state()["excel_locked"]:
                    self._emit(waiting, "excel_saved", **data)  # an earlier run's rows were written too
            self.publish_excel()

    def excel_state(self) -> dict:
        return {"type": "excel", "version": self.store.version, "locked": self.excel_locked,
                "unsaved": self.store.unsaved, "companies": len(self.store.companies),
                "contacts": self.store.contact_count(), "path": str(self.store.path.name)}

    def publish_excel(self):
        self.broker.publish(self.excel_state())

    # ---- start / stop
    def start(self, request: SearchRequest) -> str:
        with self._lock:
            if self._active:
                raise RunActive(self._active[0].run_id)
            run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
            log = RunLog(self.runs_dir / f"{run_id}.jsonl")
            stop = threading.Event()
            self._active = (log, stop)
            self._live[run_id] = log
            self.run_brokers[run_id] = Broker()
        self._emit(log, "run_queued", brief=asdict(request))
        threading.Thread(target=self._run, args=(log, request, stop), name=f"run-{run_id}", daemon=True).start()
        return run_id

    def stop(self, run_id: str) -> bool:
        with self._lock:
            if not self._active or self._active[0].run_id != run_id:
                return False
            log, stop = self._active
        if not stop.is_set():
            stop.set()
            self._emit(log, "stop_requested")
        return True

    def _run(self, log: RunLog, request: SearchRequest, stop: threading.Event):
        status, summary, error, session = "failed", "", None, None
        try:
            if self.store.reload_if_changed():
                logger.info("Master file changed on disk; reloaded before the run")
                self.publish_excel()
            self._emit(log, "run_started", max_rounds=Config.MAX_TOOL_ROUNDS, max_cycles=Config.MAX_CYCLES, model=Config.OLLAMA_MODEL,
                       master_file=self.store.path.name)
            session = self.session_factory(request, self.store, emit=lambda t, **d: self._emit(log, t, **d),
                                           stop_event=stop)
            summary = session.run()
            status = "stopped" if session.stopped else "finished"
        except requests.RequestException as e:
            logger.exception("Error talking to Ollama")
            error = summary = f"Error talking to Ollama: {e}"
        except Exception as e:  # noqa: BLE001 - any crash ends the run as failed, the server keeps going
            logger.exception("Run %s failed", log.run_id)
            error = summary = f"{type(e).__name__}: {e}"
        finally:
            self._try_save(log)
            self._emit(log, "run_finished", status=status, summary=summary, error=error,
                       new_companies=session.new_companies if session else 0,
                       rounds=session.round if session else 0, cycles=getattr(session, "cycle", 0),
                       totals=dict(session.totals) if session else dict(EMPTY_TOTALS))
            with self._lock:
                self._active = None
            self._history[log.run_id] = log.state()

    # ---- saving the master file
    def _try_save(self, log: RunLog | None = None) -> bool:
        """Write the master file. The run whose rows are waiting (even if it has finished since)
        gets an excel_locked event once, and an excel_saved event when the retry succeeds."""
        if not self.store.unsaved:
            return True
        target = self._waiting_log or log
        try:
            self.store.save()
        except MasterFileLocked:
            self._waiting_log = target
            if target is not None and not target.state()["excel_locked"]:
                self._emit(target, "excel_locked", path=str(self.store.path), retry_in_s=self.locked_retry_s)
            else:
                self.excel_locked = True
                self.publish_excel()
            return False
        self._waiting_log = None
        if target is not None and target.state()["excel_locked"]:
            self._emit(target, "excel_saved", companies=len(self.store.companies), contacts=self.store.contact_count())
        else:
            self.excel_locked = False
            self.publish_excel()
        return True

    def _flush_loop(self):
        """While the master file is locked, retry saving every few seconds (never blocks a run)."""
        while not self._closing.wait(self.locked_retry_s):
            if self.store.unsaved and self.excel_locked:
                with self._lock:
                    log = self._active[0] if self._active else None
                self._try_save(log)

    def close(self):
        """Server shutdown: stop retrying and make a last attempt to write unsaved rows."""
        self._closing.set()
        if self.store.unsaved:
            try:
                self.store.save()
            except MasterFileLocked:
                logger.error("Master file is open in Excel; unsaved rows could not be written on shutdown")

    # ---- "rows from this run"
    def run_window(self, run_id: str) -> tuple[str, str] | None:
        """(start, end) as 'YYYY-mm-dd HH:MM:SS', comparable with the FetchedAt column."""
        log = self.log(run_id)
        if not log:
            return None
        state = log.state()
        if not state["started"]:
            return None
        start = state["started"].replace("T", " ")
        end = (state["ended"] or now_ts()).replace("T", " ")
        return start, end


def companies_in_window(companies: list[dict], start: str, end: str) -> list[dict]:
    """Companies with only the contact rows added or updated between start and end (FetchedAt)."""
    out = []
    for c in companies:
        contacts = [ct for ct in c["contacts"] if start <= (ct.get("FetchedAt") or "") <= end]
        if contacts:
            out.append({**{k: v for k, v in c.items() if k != "contacts"}, "contacts": contacts})
    return out
