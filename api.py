"""Web app: run company searches from the browser and watch them live.

Run from the project root:   python api.py
Then open http://127.0.0.1:8000  (API docs: /docs, tool debug endpoints: /debug/...)
HOST and PORT in .env set the address; HOST=0.0.0.0 lets other computers on the network open it.

The frontend (web/) is built automatically with npm when web/dist is missing or out of date.
"""

import asyncio
import json
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.config import ROOT_DIR, Config
from src.CompanySearchAgent.excel_store import COLUMNS, GROUP_COLS, WIDTHS, MasterExcel, workbook_bytes
from src.CompanySearchAgent.questionnaire import MAX_TARGET, QUESTIONS, validate
from src.CompanySearchAgent.Tools.scrape_website import format_site, scrape_site
from src.CompanySearchAgent.Tools.web_search import tavily_extract, web_search
from src.logger import get_logger
from src import settings
from src.web.runs import FINAL_STATUSES, RunActive, RunManager, companies_in_window, public_event

logger = get_logger(__name__)

WEB_DIR = ROOT_DIR / "web"
DIST_DIR = WEB_DIR / "dist"
RUNS_DIR = ROOT_DIR / "logs" / "runs"
KEEPALIVE_S = 15
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def create_app(manager: RunManager | None = None) -> FastAPI:
    """manager: pass one in tests; by default the real master file and logs/runs are used."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.manager is None:
            app.state.manager = RunManager(MasterExcel(Config.MASTER_FILE), RUNS_DIR)
        yield
        app.state.manager.close()

    app = FastAPI(title="Company Search", lifespan=lifespan)
    app.state.manager = manager
    app.include_router(debug_router, prefix="/debug", tags=["debug"])
    app.include_router(api_router, prefix="/api", tags=["runs"])
    if DIST_DIR.exists():
        app.mount("/assets", StaticFiles(directory=DIST_DIR / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            return FileResponse(DIST_DIR / "index.html")
    return app


def mgr(request: Request) -> RunManager:
    return request.app.state.manager


# ====================================================================== runs API
api_router = APIRouter()


@api_router.get("/form")
def form():
    """The questionnaire, so the form shows the same questions, examples and rules as the terminal."""
    return {
        "questions": [{"name": n, "question": q, "examples": ex, "required": req} for n, q, ex, req in QUESTIONS],
        "max_target": MAX_TARGET,
        "max_rounds": Config.MAX_TOOL_ROUNDS,
        "max_cycles": Config.MAX_CYCLES,
        "model": Config.OLLAMA_MODEL,
    }


@api_router.get("/settings")
def get_settings():
    """API settings for the Settings screen. Keys are masked (only whether set + last 4 characters)."""
    return settings.get_settings()


@api_router.put("/settings")
def save_settings(changes: dict, request: Request):
    """Save changed settings to .env and apply them. An empty API key keeps the current one.
    422 with {errors}; 409 while a search runs (it must not switch keys or limits halfway)."""
    if mgr(request).active_run_id():
        return JSONResponse({"detail": "A search is running. Save the settings after it finishes or is stopped."},
                            status_code=409)
    errors = settings.save_settings(changes)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    return settings.get_settings()


class OllamaCheck(BaseModel):
    url: str = ""


@api_router.post("/settings/ollama-models")
def ollama_models(body: OllamaCheck):
    """Test an Ollama URL (the one typed on the screen, or the saved one) and list its models."""
    return settings.ollama_models(body.url or None)


@api_router.post("/runs", status_code=201)
def start_run(answers: dict, request: Request):
    """Start a search. 422 with {errors} if the form is invalid, 409 if a run is already going."""
    req, errors = validate(answers)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    if not Config.OLLAMA_MODEL:
        return JSONResponse({"errors": {"_": "OLLAMA_MODEL is not set in .env"}}, status_code=422)
    try:
        run_id = mgr(request).start(req)
    except RunActive as e:
        return JSONResponse({"detail": "Only one search can run at a time. Wait for it to finish or stop it.",
                             "active_run_id": e.run_id}, status_code=409)
    return {"run_id": run_id}


@api_router.get("/runs")
def list_runs(request: Request):
    return {"runs": mgr(request).list_runs(), "active_run_id": mgr(request).active_run_id()}


class DeleteRuns(BaseModel):
    run_ids: list[str] = Field(min_length=1, max_length=1000)


@api_router.post("/runs/delete")
def delete_runs(body: DeleteRuns, request: Request):
    """Remove runs from the history. Companies they saved stay in the master file; the running search is skipped."""
    deleted, skipped = mgr(request).delete_runs(body.run_ids)
    return {"deleted": deleted, "skipped": skipped}


def _log_or_404(request: Request, run_id: str):
    log = mgr(request).log(run_id)
    if log is None:
        raise HTTPException(404, "Run not found")
    return log


@api_router.get("/runs/{run_id}")
def get_run(run_id: str, request: Request):
    return _log_or_404(request, run_id).state()


@api_router.get("/runs/{run_id}/events")
def get_events(run_id: str, request: Request, after: int = 0):
    return {"events": [public_event(e) for e in _log_or_404(request, run_id).after(after)]}


@api_router.get("/runs/{run_id}/events/{seq}/full")
def get_full_event(run_id: str, seq: int, request: Request):
    event = _log_or_404(request, run_id).get(seq)
    if event is None:
        raise HTTPException(404, "Event not found")
    return event


@api_router.post("/runs/{run_id}/stop")
def stop_run(run_id: str, request: Request):
    if not mgr(request).stop(run_id):
        raise HTTPException(409, "This run is not running")
    return {"ok": True}


def _sse(data: dict, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}data: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


@api_router.get("/runs/{run_id}/stream")
async def stream_run(run_id: str, request: Request, after: int = 0):
    """Server-Sent Events: every event after `after` (or the Last-Event-ID header on reconnect),
    then live events. Ends with an `end` message once the run has finished."""
    manager = mgr(request)
    log = _log_or_404(request, run_id)
    last = request.headers.get("last-event-id")
    after = int(last) if last and last.isdigit() else after
    broker = manager.run_brokers.get(run_id)

    async def gen():
        sub = broker.subscribe() if broker else None  # subscribe before replay so nothing is missed
        sent = after
        try:
            yield "retry: 2000\n\n"
            for e in log.after(after):
                yield _sse(public_event(e), e["seq"])
                sent = e["seq"]
            while sub is not None and log.state()["status"] not in FINAL_STATUSES:
                try:
                    e = await asyncio.wait_for(sub[1].get(), KEEPALIVE_S)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        return
                    yield ": keepalive\n\n"
                    continue
                if e["seq"] <= sent:
                    continue
                yield _sse(public_event(e), e["seq"])
                sent = e["seq"]
            for e in log.after(sent):  # anything published between the last get() and finishing
                yield _sse(public_event(e), e["seq"])
            yield "event: end\ndata: {}\n\n"
        finally:
            if sub is not None:
                broker.unsubscribe(sub)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@api_router.get("/stream")
async def stream_global(request: Request):
    """Server-Sent Events for every page: master file changes ({type: excel}) and run states ({type: run_state}).
    Sends the current state first, so a new or reconnected page is up to date at once."""
    manager = mgr(request)

    async def gen():
        sub = manager.broker.subscribe()
        try:
            yield "retry: 2000\n\n"
            yield _sse(manager.excel_state())
            active = manager.active_run_id()
            if active:
                yield _sse({"type": "run_state", "state": manager.log(active).state()})
            while True:
                try:
                    item = await asyncio.wait_for(sub[1].get(), KEEPALIVE_S)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        return
                    yield ": keepalive\n\n"
                    continue
                yield _sse(item)
        finally:
            manager.broker.unsubscribe(sub)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@api_router.get("/excel/rows")
def excel_rows(request: Request):
    """Every row of the master file, as in Excel (one row per contact). _company groups a company's rows."""
    manager = mgr(request)
    version, rows = manager.store.rows()
    return {"version": version, "columns": COLUMNS, "company_columns": GROUP_COLS, "widths": WIDTHS, "rows": rows,
            **{k: v for k, v in manager.excel_state().items() if k not in ("type", "version")}}


@api_router.get("/excel/download")
def excel_download(request: Request, run_id: str | None = None):
    """The master file as .xlsx, built from memory (works while the file is open in Excel).
    With run_id: only the rows added or updated by that run."""
    manager = mgr(request)
    companies = manager.store.snapshot()
    name = Path(manager.store.path).stem
    if run_id:
        window = manager.run_window(run_id)
        if window is None:
            raise HTTPException(404, "Run not found or not started")
        companies = companies_in_window(companies, *window)
        name = f"{name}_run_{run_id}"
    else:
        name = f"{name}_{datetime.now():%Y%m%d-%H%M%S}"
    return Response(workbook_bytes(companies), media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'})


# ====================================================================== tool debug API
debug_router = APIRouter()


class ScrapeRequest(BaseModel):
    url: str = Field(..., examples=["https://www.arpitmetalindustries.com"])
    include_page_text: bool = Field(True, description="Include the full text of each page that was opened")


class SearchRequest(BaseModel):
    query: str = Field(..., examples=["metal casting manufacturer Jhotwara Industrial Area Jaipur"])
    max_results: int = Field(10, ge=1, le=50, description="serper: 10 results per page, 1 credit per page")
    topic: str = Field("general", description="serper: general | places | news   tavily: general | news | finance")
    country: str = Field("", description="Two-letter country code, e.g. in, de, us. Empty = worldwide (serper only)")


class ExtractRequest(BaseModel):
    urls: list[str] = Field(..., examples=[["https://www.thehindmetals.com"]])


@debug_router.post("/scrape")
def scrape(req: ScrapeRequest):
    """Scrape a website the same way the agent does.

    - data: everything collected (phones, emails, addresses, contact links, each page)
    - model_text: the exact text the Ollama model receives from scrape_website
    """
    site = scrape_site(req.url)
    model_text = format_site(site)
    pages = []
    for p in site["pages"]:
        page = {k: v for k, v in p.items() if k not in ("links", "lines")}
        page["links_found"] = [link for _, link in sorted(p["links"])]
        if not req.include_page_text:
            page["text"] = page["text"][:300]
        pages.append(page)
    site["pages"] = pages
    site["contact_links"] = [{"label": l, "kind": k, "value": v} for l, k, v in site.get("contact_links", [])]
    return {"data": site, "model_text": model_text}


@debug_router.post("/search")
def search(req: SearchRequest):
    """Run a search with the provider set in .env (SEARCH_PROVIDER); returns the exact text the model receives."""
    return {"model_text": web_search(req.query, req.max_results, req.topic, req.country)}


@debug_router.post("/extract")
def extract(req: ExtractRequest):
    """Fetch pages through Tavily Extract (the scraper's fallback for blocked/JavaScript sites)."""
    return {"pages": [{"url": u, "text": t} for u, t in tavily_extract(req.urls)]}


# ====================================================================== startup
def _frontend_stale() -> bool:
    if not (DIST_DIR / "index.html").exists():
        return True
    built = (DIST_DIR / "index.html").stat().st_mtime
    sources = [p for p in (WEB_DIR / "src").rglob("*") if p.is_file()]
    sources += [WEB_DIR / f for f in ("index.html", "package.json", "vite.config.ts") if (WEB_DIR / f).exists()]
    return any(p.stat().st_mtime > built for p in sources)


def build_frontend():
    """npm install (first time) + npm run build, only when the frontend changed."""
    if not _frontend_stale():
        return
    npm = "npm.cmd" if sys.platform == "win32" else "npm"
    print("Building the frontend (web/)...")
    if not (WEB_DIR / "node_modules").exists():
        subprocess.run([npm, "install"], cwd=WEB_DIR, check=True)
    subprocess.run([npm, "run", "build"], cwd=WEB_DIR, check=True)


app = None  # created in __main__ (after the frontend build) or by uvicorn via create_app()

if __name__ == "__main__":
    import uvicorn

    import socket

    build_frontend()
    if Config.HOST in ("0.0.0.0", "::"):
        print(f"Open http://{socket.gethostname()}:{Config.PORT} from any computer on the network "
              f"(http://127.0.0.1:{Config.PORT} on this one)")
    else:
        print(f"Open http://{Config.HOST}:{Config.PORT}")
    uvicorn.run(create_app(), host=Config.HOST, port=Config.PORT)
else:
    app = create_app()
