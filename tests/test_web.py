"""Tests for the web run tracking: event hook, persistence, download, one-run-at-a-time, locked file.

No network: Ollama and the tools are replaced by fakes.
Run from the project root:  python -m pytest -q
"""

import io
import threading
import time

import openpyxl
import pytest
from fastapi.testclient import TestClient

import api
from src import usage
from src.CompanySearchAgent import agent
from src.CompanySearchAgent.excel_store import COLUMNS, MasterExcel, MasterFileLocked
from src.CompanySearchAgent.questionnaire import SearchRequest
from src.web.runs import RunLog, RunManager

FORM = {"industry_type": "Steel/TMT", "products": "TMT bars", "country": "India", "city": "Jaipur", "target": "2"}


def make_request(target=2) -> SearchRequest:
    return SearchRequest("Steel/TMT", "TMT bars", "India", "", "Jaipur", "", target, "", "", "")


def stats(**kw):
    return {"prompt_tokens": 100, "cached_tokens": 40, "read_s": 0.5, "written_tokens": 20, "write_s": 1.0, **kw}


def call(name, **args):
    return {"function": {"name": name, "arguments": args}}


COMPANY_A = {"company_name": "Alpha Steels", "location": "VKI Area, Jaipur", "remark": "TMT bars",
             "general_phone_numbers": ["0141 2330001"], "general_emails": ["info@alpha.in"],
             "contacts": [{"first_name": "Ravi", "last_name": "Sharma", "designation": "Director",
                           "phone_numbers": ["9829012345"]},
                          {"first_name": "Ghost", "last_name": "Person", "phone_numbers": ["9000000000"]}]}
COMPANY_B = {"company_name": "Beta Metals", "general_phone_numbers": ["0141 2440002"],
             "contacts": [{"first_name": "Sunil", "last_name": "Jain", "phone_numbers": ["9414055555"]}]}
SEARCH_TEXT = ("[1] Alpha Steels\nPhone: 0141 2330001, info@alpha.in, Ravi Sharma 9829012345\n"
               "[2] Beta Metals 0141 2440002 Sunil Jain 9414055555")


@pytest.fixture
def fake_agent(monkeypatch):
    """Scripted model: search, save two companies (one person rejected), then finish."""
    replies = iter([
        ({"content": "", "thinking": "search first", "tool_calls": [call("web_search", query="TMT Jaipur")]}, stats()),
        ({"content": "", "tool_calls": [call("save_companies", companies=[COMPANY_A, COMPANY_B])]}, stats()),
        ({"content": "Done."}, stats()),
    ])
    monkeypatch.setattr(agent, "chat", lambda messages, tools: next(replies))

    def fake_search(query, max_results=None, topic="general", country="", seen=None):
        usage.record("serper_credits", 2)
        return SEARCH_TEXT
    monkeypatch.setattr(agent, "web_search", fake_search)
    monkeypatch.setattr(agent.Config, "MAX_TOOL_ROUNDS", 10)


@pytest.fixture
def store(tmp_path):
    return MasterExcel(tmp_path / "master.xlsx")


def wait_for(predicate, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("timed out")


# ------------------------------------------------------------------ event hook
def test_event_hook_records_every_step(fake_agent, store):
    events = []
    session = agent.SearchSession(make_request(2), store, emit=lambda t, **d: events.append((t, d)))
    summary = session.run()

    assert "Target reached" in summary
    types = [t for t, _ in events]
    assert types.count("llm_round") == 2
    assert types.index("tool_started") < types.index("tool_finished") < types.index("save")

    llm = dict(events)["llm_round"]
    assert llm["prompt_tokens"] == 100 and llm["cached_tokens"] == 40 and llm["round"] == 2

    first_tool = next(d for t, d in events if t == "tool_finished")
    assert first_tool["tool"] == "web_search" and first_tool["result"] == SEARCH_TEXT
    assert first_tool["call_id"] == "1.1.1" and first_tool["error"] is False

    save = next(d for t, d in events if t == "save")
    assert save["progress"] == [2, 2]
    assert len(save["companies_added"]) == 2
    assert any("dropped person 'Ghost Person'" in n or "dropped phone 9000000000" in n for n in save["notes"])
    assert "excel_saved" in types

    totals = [d for t, d in events if t == "totals"][-1]
    assert totals["serper_credits"] == 2
    assert totals["prompt_tokens"] == 200 and totals["written_tokens"] == 40


def test_without_hook_cli_path_still_works(fake_agent, store):
    assert "Target reached" in agent.SearchSession(make_request(2), store).run()
    assert len(store.companies) == 2 and store.path.exists()


def test_stop_ends_before_next_step(fake_agent, store):
    stop = threading.Event()
    events = []

    def emit(t, **d):
        events.append(t)
        if t == "tool_finished":
            stop.set()  # user presses Stop during the first tool call

    session = agent.SearchSession(make_request(2), store, emit=emit, stop_event=stop)
    summary = session.run()
    assert session.stopped and summary.startswith("Stopped by user")
    assert events.count("llm_round") == 1 and "save" not in events


# ------------------------------------------------------------------ cycles
def script_chat(monkeypatch, replies):
    """Fake model that answers from a list; records the messages of every call."""
    seen = []
    it = iter(replies)

    def fake_chat(messages, tools):
        seen.append([dict(m) for m in messages])
        return next(it), stats()
    monkeypatch.setattr(agent, "chat", fake_chat)
    return seen


SEARCH = {"content": "", "tool_calls": [call("web_search", query="TMT Jaipur")]}
SAVE_A = {"content": "", "tool_calls": [call("save_companies", companies=[COMPANY_A])]}
SAVE_B = {"content": "", "tool_calls": [call("save_companies", companies=[COMPANY_B])]}
DONE = {"content": "No more companies."}


def test_new_cycle_after_max_rounds(fake_agent, store, monkeypatch):
    monkeypatch.setattr(agent.Config, "MAX_TOOL_ROUNDS", 2)
    monkeypatch.setattr(agent.Config, "MAX_CYCLES", 3)
    seen = script_chat(monkeypatch, [SEARCH, SAVE_A, SAVE_B])  # cycle 1: rounds 1-2, cycle 2: round 1
    events = []
    session = agent.SearchSession(make_request(2), store, emit=lambda t, **d: events.append((t, d)))

    assert "Target reached" in session.run()
    assert session.cycle == 2 and session.new_companies == 2
    cycles = [d for t, d in events if t == "cycle_started"]
    assert [c["cycle"] for c in cycles] == [1, 2] and cycles[1]["progress"] == [1, 2]

    fresh = seen[2]  # first call of cycle 2: a new conversation, not the old one continued
    assert len(fresh) == 2 and fresh[0]["role"] == "system"
    brief = fresh[1]["content"]
    assert "attempt 2 of 3" in brief and "used all its rounds" in brief and "remaining 1" in brief
    assert "- TMT Jaipur" in brief and "Alpha Steels" in brief
    last_tool = [d for t, d in events if t == "tool_finished"][-1]
    assert last_tool["call_id"] == "2.1.1"


def test_new_cycle_after_model_gives_up(fake_agent, store, monkeypatch):
    monkeypatch.setattr(agent.Config, "MAX_CYCLES", 2)
    # cycle 1: search, save A, then stops and ignores all nudges; cycle 2: save B
    seen = script_chat(monkeypatch, [SEARCH, SAVE_A] + [DONE] * (agent.MAX_NUDGES + 1) + [SAVE_B])
    session = agent.SearchSession(make_request(2), store)

    assert "Target reached" in session.run()
    assert session.cycle == 2
    assert "could not find more" in seen[-1][1]["content"]


def test_no_new_cycle_when_a_cycle_finds_nothing(fake_agent, store, monkeypatch):
    monkeypatch.setattr(agent.Config, "MAX_TOOL_ROUNDS", 1)
    monkeypatch.setattr(agent.Config, "MAX_CYCLES", 3)
    seen = script_chat(monkeypatch, [SEARCH, SEARCH])
    session = agent.SearchSession(make_request(2), store)

    summary = session.run()
    assert "found no new companies" in summary
    assert len(seen) == 1 and session.cycle == 1


def test_stops_after_last_cycle(fake_agent, store, monkeypatch):
    monkeypatch.setattr(agent.Config, "MAX_TOOL_ROUNDS", 2)
    monkeypatch.setattr(agent.Config, "MAX_CYCLES", 1)
    script_chat(monkeypatch, [SEARCH, SAVE_A])
    summary = agent.SearchSession(make_request(2), store).run()
    assert "All 1 cycles used" in summary and "1/2" in summary


# ------------------------------------------------------------------ manager / persistence
class BlockingSession:
    """Fake session that emits a few events and waits until released (or stopped)."""
    release = threading.Event()

    def __init__(self, request, store, emit, stop_event):
        self.request, self.store, self.emit, self.stop_event = request, store, emit, stop_event
        self.new_companies, self.round, self.stopped, self.totals = 0, 0, False, {}

    def run(self):
        self.round = 1
        self.emit("llm_round", round=1, max_rounds=10, prompt_tokens=1, cached_tokens=0, read_s=0, written_tokens=1,
                  write_s=0, content="", thinking="", tool_calls=[])
        while not self.release.wait(0.02):
            if self.stop_event.is_set():
                self.stopped = True
                return "Stopped by user."
        return "done"


@pytest.fixture
def manager(store, tmp_path):
    BlockingSession.release = threading.Event()
    m = RunManager(store, tmp_path / "runs", session_factory=BlockingSession, locked_retry_s=0.05)
    yield m
    BlockingSession.release.set()
    m.close()


def test_one_run_at_a_time(manager):
    client = TestClient(api.create_app(manager))
    r1 = client.post("/api/runs", json=FORM)
    assert r1.status_code == 201
    run_id = r1.json()["run_id"]
    wait_for(lambda: manager.log(run_id).state()["status"] == "running")

    r2 = client.post("/api/runs", json=FORM)
    assert r2.status_code == 409 and r2.json()["active_run_id"] == run_id

    BlockingSession.release.set()
    wait_for(lambda: manager.active_run_id() is None)
    assert manager.log(run_id).state()["status"] == "finished"
    BlockingSession.release = threading.Event()
    r3 = client.post("/api/runs", json=FORM)
    assert r3.status_code == 201
    BlockingSession.release.set()


def test_validation_matches_questionnaire(manager):
    client = TestClient(api.create_app(manager))
    r = client.post("/api/runs", json={**FORM, "industry_type": " ", "target": "201"})
    assert r.status_code == 422
    assert set(r.json()["errors"]) == {"industry_type", "target"}


def test_stop_endpoint(manager):
    client = TestClient(api.create_app(manager))
    run_id = client.post("/api/runs", json=FORM).json()["run_id"]
    wait_for(lambda: manager.log(run_id).state()["status"] == "running")
    assert client.post(f"/api/runs/{run_id}/stop").status_code == 200
    wait_for(lambda: manager.active_run_id() is None)
    state = client.get(f"/api/runs/{run_id}").json()
    assert state["status"] == "stopped" and state["stop_requested"]


def test_history_survives_restart(manager, store, tmp_path):
    run_id = manager.start(make_request())
    BlockingSession.release.set()
    wait_for(lambda: manager.active_run_id() is None)

    # A run that was cut off by a crash: no run_finished line.
    crashed = RunLog(tmp_path / "runs" / "20200101-000000-dead.jsonl")
    crashed.append("run_queued", brief={"target": 3})
    crashed.append("run_started", max_rounds=10)

    restarted = RunManager(store, tmp_path / "runs")
    try:
        runs = {r["run_id"]: r for r in restarted.list_runs()}
        assert runs[run_id]["status"] == "finished" and runs[run_id]["brief"]["city"] == "Jaipur"
        assert runs["20200101-000000-dead"]["status"] == "failed"
        log = restarted.log(run_id)
        assert [e["type"] for e in log.events][:3] == ["run_queued", "run_started", "llm_round"]
        assert log.events[-1]["type"] == "run_finished"
        client = TestClient(api.create_app(restarted))
        assert client.get(f"/api/runs/{run_id}/events").json()["events"][-1]["type"] == "run_finished"
    finally:
        restarted.close()


def test_stream_replays_and_resumes(manager):
    run_id = manager.start(make_request())
    BlockingSession.release.set()
    wait_for(lambda: manager.active_run_id() is None)
    client = TestClient(api.create_app(manager))

    body = client.get(f"/api/runs/{run_id}/stream").text
    assert "id: 1\n" in body and "event: end" in body and '"run_finished"' in body

    resumed = client.get(f"/api/runs/{run_id}/stream", headers={"Last-Event-ID": "3"}).text
    assert "id: 3\n" not in resumed and "id: 4\n" in resumed


# ------------------------------------------------------------------ Excel download
def _layout(data: bytes):
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ws = wb.active
    header = [c.value for c in ws[1]]
    merged = sorted(str(r) for r in ws.merged_cells.ranges)
    values = [[c.value for c in row] for row in ws.iter_rows(min_row=2)]
    return ws.title, header, ws.max_row, merged, values, ws.freeze_panes, ws.auto_filter.ref


def test_download_matches_saved_file(fake_agent, store, tmp_path):
    agent.SearchSession(make_request(2), store).run()  # 2 companies, several contacts, saved to disk
    m = RunManager(store, tmp_path / "runs")
    try:
        client = TestClient(api.create_app(m))
        r = client.get("/api/excel/download")
        assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.openxml")
        downloaded = _layout(r.content)
        on_disk = _layout(store.path.read_bytes())
        assert downloaded == on_disk
        title, header, max_row, merged, *_ = downloaded
        assert title == "CompanyImportFormat" and header == COLUMNS
        assert max_row == 1 + store.contact_count()
        assert merged  # Alpha Steels has 2 contact rows -> merged company columns
        assert header[0] == "SrNo"
        serials = [v[0] for v in downloaded[4] if v[0] is not None]  # merged cells: value on first row only
        assert serials == list(range(1, len(store.companies) + 1))
        assert "A2:A3" in merged  # the serial is merged with the company block
    finally:
        m.close()


def test_download_works_while_file_locked_and_flusher_retries(fake_agent, store, tmp_path, monkeypatch):
    real_save = MasterExcel.save
    locked = {"on": True}

    def save(self):
        if locked["on"]:
            raise MasterFileLocked("open in Excel")
        real_save(self)
    monkeypatch.setattr(MasterExcel, "save", save)

    events = []
    m = RunManager(store, tmp_path / "runs", session_factory=agent.SearchSession, locked_retry_s=0.05)
    try:
        run_id = m.start(make_request(2))
        wait_for(lambda: m.active_run_id() is None)
        log = m.log(run_id)
        events = [e["type"] for e in log.events]
        assert "excel_locked" in events and log.state()["status"] == "finished"
        assert m.excel_locked and store.unsaved

        client = TestClient(api.create_app(m))
        r = client.get("/api/excel/download")
        assert _layout(r.content)[2] == 1 + store.contact_count()  # built from memory
        only_run = client.get(f"/api/excel/download?run_id={run_id}")
        assert _layout(only_run.content)[2] == 1 + store.contact_count()  # every row came from this run

        assert events.count("excel_locked") == 1  # reported once, not on every retry
        locked["on"] = False  # user closes Excel
        wait_for(lambda: not store.unsaved)
        assert not m.excel_locked and store.path.exists()
        wait_for(lambda: log.events[-1]["type"] == "excel_saved")  # recorded on the run that was waiting
        assert log.state()["excel_locked"] is False and log.state()["status"] == "finished"
    finally:
        m.close()


def test_download_only_this_run_excludes_older_rows(fake_agent, store, tmp_path):
    old = store.add_company({"CompanyName": "Old Co", "Website": "old.com"})
    store.add_contact(old, {"ContactNo": "0141 2000000", "FetchedAt": "2020-01-01 10:00:00"})
    m = RunManager(store, tmp_path / "runs", session_factory=agent.SearchSession)
    try:
        run_id = m.start(make_request(2))
        wait_for(lambda: m.active_run_id() is None)
        client = TestClient(api.create_app(m))
        all_rows = _layout(client.get("/api/excel/download").content)
        run_rows = _layout(client.get(f"/api/excel/download?run_id={run_id}").content)
        assert all_rows[2] == run_rows[2] + 1
        assert "Old Co" not in [v[1] for v in run_rows[4]]
    finally:
        m.close()


# ------------------------------------------------------------------ deleting history
def test_delete_selected_runs_keeps_companies(manager, store, tmp_path):
    client = TestClient(api.create_app(manager))
    finished = []
    for _ in range(2):
        BlockingSession.release = threading.Event()
        run_id = manager.start(make_request())
        BlockingSession.release.set()
        wait_for(lambda: manager.active_run_id() is None)
        finished.append(run_id)
        time.sleep(1.1)  # run ids are per second
    companies_before = len(store.companies)

    r = client.post("/api/runs/delete", json={"run_ids": [finished[0], "nope", "../x"]})
    assert r.status_code == 200
    assert r.json() == {"deleted": [finished[0]], "skipped": ["nope", "../x"]}

    ids = [run["run_id"] for run in client.get("/api/runs").json()["runs"]]
    assert finished[0] not in ids and finished[1] in ids
    assert not (tmp_path / "runs" / f"{finished[0]}.jsonl").exists()
    assert client.get(f"/api/runs/{finished[0]}").status_code == 404
    assert len(store.companies) == companies_before

    restarted = RunManager(store, tmp_path / "runs")
    try:
        assert [run["run_id"] for run in restarted.list_runs()] == [finished[1]]
    finally:
        restarted.close()


def test_running_search_cannot_be_deleted(manager):
    client = TestClient(api.create_app(manager))
    run_id = manager.start(make_request())
    wait_for(lambda: manager.log(run_id).state()["status"] == "running")

    r = client.post("/api/runs/delete", json={"run_ids": [run_id]})
    assert r.json() == {"deleted": [], "skipped": [run_id]}
    assert manager.log(run_id) is not None

    assert client.post("/api/runs/delete", json={"run_ids": []}).status_code == 422
