// Builds a run's state from its events. Mirrors summarize() in src/web/runs.py,
// so a page that only has the event stream shows the same numbers as the server.
import type { RunEvent, RunState, Totals } from "./api";

export const EMPTY_TOTALS: Totals = {
  serper_credits: 0,
  tavily_search_calls: 0,
  tavily_extract_calls: 0,
  sites_scraped: 0,
  sites_tavily_fallback: 0,
  prompt_tokens: 0,
  cached_tokens: 0,
  written_tokens: 0,
  ollama_read_s: 0,
  ollama_write_s: 0,
};

export function emptyState(run_id: string): RunState {
  return {
    run_id,
    status: "queued",
    brief: {},
    target: 0,
    new_companies: 0,
    round: 0,
    max_rounds: 0,
    cycle: 0,
    max_cycles: 1,
    started: null,
    ended: null,
    elapsed_s: 0,
    summary: "",
    error: null,
    totals: { ...EMPTY_TOTALS },
    last_seq: 0,
    excel_locked: false,
    stop_requested: false,
  };
}

export function applyEvent(s: RunState, e: RunEvent): RunState {
  const n: RunState = { ...s, last_seq: e.seq };
  switch (e.type) {
    case "run_queued":
      n.brief = e.brief as RunState["brief"];
      n.target = Number(n.brief.target) || 0;
      n.queued_at = e.ts;
      break;
    case "run_started":
      n.status = "running";
      n.started = e.ts;
      n.max_rounds = (e.max_rounds as number) ?? n.max_rounds;
      n.max_cycles = (e.max_cycles as number) ?? 1;
      break;
    case "cycle_started":
      n.cycle = e.cycle as number;
      n.max_cycles = (e.max_cycles as number) ?? n.max_cycles;
      break;
    case "llm_round":
      n.round = e.round as number;
      break;
    case "save":
      n.new_companies = (e.progress as number[])[0];
      break;
    case "totals": {
      const t = { ...EMPTY_TOTALS };
      for (const k of Object.keys(t) as (keyof Totals)[]) t[k] = (e[k] as number) ?? 0;
      n.totals = t;
      break;
    }
    case "excel_locked":
      n.excel_locked = true;
      break;
    case "excel_saved":
      n.excel_locked = false;
      break;
    case "stop_requested":
      n.stop_requested = true;
      break;
    case "run_finished":
      n.status = e.status as RunState["status"];
      n.ended = e.ts;
      n.summary = (e.summary as string) ?? "";
      n.error = (e.error as string) ?? null;
      n.new_companies = (e.new_companies as number) ?? n.new_companies;
      if (e.totals) n.totals = e.totals as Totals;
      break;
  }
  return n;
}
