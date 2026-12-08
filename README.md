# CompanySearch

An Ollama agent that finds companies (web search, website scraping, verification) and keeps them in one
master Excel file (`MASTER_FILE`, default `output/companies_master.xlsx`).

## Setup

```
pip install -r requirements.txt
copy .env.sample .env      # then fill in Ollama, Serper/Tavily keys
```

The keys and limits can also be changed later on the web app's **Settings** screen.

The web app also needs Node.js (for the one-time frontend build).

## Web app (recommended)

```
python api.py
```

Open http://127.0.0.1:8000. The first start runs `npm install` and `npm run build` in `web/`, and later
starts rebuild only when the frontend source has changed.

- **New search**: the same questions and rules as the terminal questionnaire. Only one search runs at a time;
  starting a second one is refused (HTTP 409) until the first finishes or is stopped.
- **Run view**: status, progress, cycle and round, elapsed time, running totals (Serper credits, Tavily calls, websites
  scraped and Tavily fallbacks, Ollama tokens and time) and a live timeline of every Ollama round, tool call
  (expand to see the full text the model received) and save (including every rejection note).
  **Stop** ends the run after the current step and keeps everything already saved.
- **Master file grid**: updates live while the agent saves. Rows from the viewed run are highlighted. Sort,
  filter per column, search all columns, and group a company's contacts as one block.
- **Download Excel**: the whole master file, or only the rows from one run. It is built from memory, so it works
  even while the file is open in Excel.
- **History**: every run with its brief, outcome, totals and full timeline. It is stored in
  `logs/runs/<run_id>.jsonl` (one JSON event per line), so it survives restarts.
- **Settings**: Ollama URL and model, context sizes, search provider (Serper or Tavily), API keys, default
  country, rounds per cycle and cycles per search. Saving writes only the changed lines of `.env` (comments
  are kept) and applies from the next search, without a restart. API keys are never shown in full: leave a
  key empty to keep it. **Test connection** checks the Ollama URL and lists its models. Saving is refused
  while a search is running. `LOG_LEVEL` and `MASTER_FILE` are not on this screen and need a restart.

If the master file is open in Excel when the agent saves, the page shows a banner and the server retries
every 10 seconds. The rows stay in memory until then.

Other endpoints: API docs at `/docs`, and the tool debug endpoints (`/debug/search`, `/debug/scrape`,
`/debug/extract`).

Frontend development: run `python api.py` and `cd web && npm run dev`, then open http://localhost:5173
(API calls are proxied to port 8000).

The server listens on `127.0.0.1` only, so the app can be opened only on the machine that runs it. There is
no login: anyone who can open the page can start searches and change the Settings.

## How a search runs: rounds and cycles

- A **round** is one Ollama call. In each round the model can ask for several tools at once: `web_search`,
  `scrape_website`, `save_companies`.
- A **cycle** is one conversation with the model, up to `MAX_TOOL_ROUNDS` rounds (default 100). If the model
  stops early it is pushed to continue up to 3 times; these pushes count as rounds.
- If a cycle ends below the target (all rounds used, or the model gives up), a **new cycle** starts with a fresh
  conversation, up to `MAX_CYCLES` (default 3). It is told the searches already run and the companies already
  saved, so it doesn't repeat them. Search results and scraped websites are reused, so nothing is paid twice.
- The search ends when the target is reached, Stop is pressed, a cycle adds no new company, or the last cycle
  ends. At most `MAX_TOOL_ROUNDS` x `MAX_CYCLES` Ollama calls per search (300 with the defaults).

## Duplicates

Every save is checked against the whole master file:

| Situation | Result |
|---|---|
| Both have a website, same site | Same company, whatever the names |
| Both have a website, different sites | Different companies, even with the same name |
| One or both without a website, shared phone number or email | Same company |
| One or both without a website, same name in the same city | Same company |
| One or both without a website, same name in a different city | Different companies |

- Same site means the same main domain: `www.abc.co.in`, `shop.abc.co.in` and `abc.co.in/contact` are one site.
  On free website builders (`*.business.site`, `*.wixsite.com`...) each subdomain is a separate site.
- Names are compared ignoring Pvt / Ltd / (P) / M/s / &, with Shree = Shri = Sri, Inds = Industries and
  singular = plural.
- Cities: "VKI Area, Jaipur" and "Sitapura, Jaipur" are the same city; a shared state or country alone is not.
- A duplicate adds only its new contacts and missing details to the existing company and does not count toward
  the target. The run timeline says why it matched, e.g. "already in master file (same phone number)".
- The agent also skips scraping websites that are already in the master file.

Known limits: one company with two unrelated websites is saved twice, and group companies sharing one
website are merged.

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
