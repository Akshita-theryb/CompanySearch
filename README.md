# CompanySearch

An Ollama agent that finds companies (web search, website scraping, verification) and keeps them in one
master Excel file (`MASTER_FILE`, default `output/companies_master.xlsx`).

## Setup

```
pip install -r requirements.txt
copy .env.sample .env      # then fill in Ollama, Serper/Tavily keys
```

The web app also needs Node.js (for the one-time frontend build).

## Web app (recommended)

```
python api.py
```

Open http://127.0.0.1:8000. The first start runs `npm install` and `npm run build` in `web/`, and later
starts rebuild only when the frontend source has changed.

- **New search**: the same questions and rules as the terminal questionnaire. Only one search runs at a time;
  starting a second one is refused (HTTP 409) until the first finishes or is stopped.
- **Run view**: status, progress, round, elapsed time, running totals (Serper credits, Tavily calls, websites
  scraped and Tavily fallbacks, Ollama tokens and time) and a live timeline of every Ollama round, tool call
  (expand to see the full text the model received) and save (including every rejection note).
  **Stop** ends the run after the current step and keeps everything already saved.
- **Master file grid**: updates live while the agent saves. Rows from the viewed run are highlighted. Sort,
  filter per column, search all columns, and group a company's contacts as one block.
- **Download Excel**: the whole master file, or only the rows from one run. It is built from memory, so it works
  even while the file is open in Excel.
- **History**: every run with its brief, outcome, totals and full timeline. It is stored in
  `logs/runs/<run_id>.jsonl` (one JSON event per line), so it survives restarts.

If the master file is open in Excel when the agent saves, the page shows a banner and the server retries
every 10 seconds. The rows stay in memory until then.

Other endpoints: API docs at `/docs`, and the tool debug endpoints (`/debug/search`, `/debug/scrape`,
`/debug/extract`).

Frontend development: run `python api.py` and `cd web && npm run dev`, then open http://localhost:5173
(API calls are proxied to port 8000).

## Terminal

```
python main.py
```

The original questionnaire in the terminal works as before. Don't run it at the same time as the web app
on the same master file: each keeps its own copy in memory, and the last one to save wins.

## Tests

```
pip install -r requirements-dev.txt
python -m pytest -q
```
