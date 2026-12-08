// Types and small helpers for the backend API (see api.py).

export type Status = "queued" | "running" | "finished" | "failed" | "stopped";
export const FINAL: Status[] = ["finished", "failed", "stopped"];

export interface Totals {
  serper_credits: number;
  tavily_search_calls: number;
  tavily_extract_calls: number;
  sites_scraped: number;
  sites_tavily_fallback: number;
  prompt_tokens: number;
  cached_tokens: number;
  written_tokens: number;
  ollama_read_s: number;
  ollama_write_s: number;
}

export interface RunState {
  run_id: string;
  status: Status;
  brief: Record<string, string | number>;
  target: number;
  new_companies: number;
  round: number;
  max_rounds: number;
  cycle: number;
  max_cycles: number;
  started: string | null;
  ended: string | null;
  queued_at?: string;
  elapsed_s: number;
  summary: string;
  error: string | null;
  totals: Totals;
  last_seq: number;
  excel_locked: boolean;
  stop_requested: boolean;
}

/** One line of logs/runs/<run_id>.jsonl. Extra fields depend on `type`. */
export interface RunEvent {
  seq: number;
  ts: string;
  run_id: string;
  type: string;
  [key: string]: unknown;
}

export interface ExcelState {
  type: "excel";
  version: number;
  locked: boolean;
  unsaved: boolean;
  companies: number;
  contacts: number;
  path: string;
}

export type Row = Record<string, string> & { _company: number };

export interface RowsResponse extends Omit<ExcelState, "type"> {
  columns: string[];
  company_columns: string[];
  widths: Record<string, number>;
  rows: Row[];
}

export interface Question {
  name: string;
  question: string;
  examples: string[];
  required: boolean;
}

export interface FormInfo {
  questions: Question[];
  max_target: number;
  max_rounds: number;
  max_cycles: number;
  model: string | null;
}

export async function getJSON<T>(url: string): Promise<T> {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
  return r.json() as Promise<T>;
}

export function postJSON(url: string, body?: unknown) {
  return sendJSON("POST", url, body);
}

export async function sendJSON(method: string, url: string, body?: unknown): Promise<{ status: number; data: any }> {
  const r = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data: any = null;
  try {
    data = await r.json();
  } catch {
    /* empty body */
  }
  return { status: r.status, data };
}

// ---------------------------------------------------------------- settings
export interface SettingField {
  key: string;
  label: string;
  type: "text" | "secret" | "int" | "select";
  help: string;
  value?: string; // not for secrets: the browser only learns whether a key is set
  is_set?: boolean;
  hint?: string; // "••••abcd"
  default?: string;
  options?: string[];
  min?: number;
  max?: number;
}

export interface SettingsResponse {
  groups: { title: string; fields: SettingField[] }[];
  env_file: string;
}

// ---------------------------------------------------------------- formatting
export function fmtDuration(s: number): string {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return h ? `${h}h ${m}m` : m ? `${m}m ${sec.toString().padStart(2, "0")}s` : `${sec}s`;
}

export const fmtNum = (n: number) => Math.round(n).toLocaleString();

/** "2026-12-03T10:15:02" (local time, as the server writes it) -> Date */
export const parseTs = (ts: string) => new Date(ts);

/** Seconds since `started` (or until `ended`) - matches the server's elapsed_s. */
export function elapsed(state: RunState, now = Date.now()): number {
  if (!state.started) return 0;
  const end = state.ended ? parseTs(state.ended).getTime() : now;
  return (end - parseTs(state.started).getTime()) / 1000;
}

/** Same window the server uses for "rows from this run": FetchedAt between start and end. */
export function runWindow(state: RunState | null): [string, string] | null {
  if (!state?.started) return null;
  const end = state.ended ?? "9999-12-31T23:59:59";
  return [state.started.replace("T", " "), end.replace("T", " ")];
}
