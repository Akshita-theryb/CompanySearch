import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { elapsed, fmtDuration, fmtNum, getJSON, postJSON, type RunEvent, type RunState } from "../api";
import type { Connection } from "../streams";

export function StatusBadge({ status }: { status: string }) {
  return <span className={`badge ${status}`}>{status}</span>;
}

function useNow(active: boolean) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [active]);
  return now;
}

export function Brief({ brief }: { brief: RunState["brief"] }) {
  const where = [brief.areas, brief.city, brief.state, brief.country || "Worldwide"].filter(Boolean).join(", ");
  return (
    <span>
      <b>{brief.industry_type}</b> · {brief.products} · {where}
      {brief.business_type ? ` · ${brief.business_type}` : ""}
    </span>
  );
}

export function TotalsTable({ s }: { s: RunState }) {
  const t = s.totals;
  const items: [string, string][] = [
    ["Serper credits", fmtNum(t.serper_credits)],
    ["Tavily searches", fmtNum(t.tavily_search_calls)],
    ["Tavily Extract calls", fmtNum(t.tavily_extract_calls)],
    ["Websites scraped", `${fmtNum(t.sites_scraped)} (${fmtNum(t.sites_tavily_fallback)} via Tavily)`],
    ["Prompt tokens", `${fmtNum(t.prompt_tokens)} (${fmtNum(t.cached_tokens)} cached)`],
    ["Written tokens", fmtNum(t.written_tokens)],
    ["Ollama time", `${fmtDuration(t.ollama_read_s + t.ollama_write_s)} (read ${fmtDuration(t.ollama_read_s)}, write ${fmtDuration(t.ollama_write_s)})`],
  ];
  return (
    <dl className="totals">
      {items.map(([k, v]) => (
        <div key={k}>
          <dt>{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

export function RunView({ runId, events, state, conn, fileLocked }: {
  runId: string;
  fileLocked: boolean; // from the global stream: is the master file still locked right now?
  events: RunEvent[];
  state: RunState | null;
  conn: Connection;
}) {
  const live = state?.status === "running" || state?.status === "queued";
  const now = useNow(live);
  const [stopping, setStopping] = useState(false);
  if (!state || !state.last_seq) return <p className="muted">Loading run {runId}…</p>;

  const pct = state.target ? Math.min(100, (100 * state.new_companies) / state.target) : 0;
  return (
    <div className="run-view">
      <div className="run-head">
        <h2>
          Run {runId} <StatusBadge status={state.status} />
        </h2>
        <span className={`conn ${conn}`} title="Live connection to the server">
          {conn === "live" ? "● live" : conn === "reconnecting" ? "● reconnecting…" : conn === "closed" ? "" : "● connecting"}
        </span>
      </div>
      <p className="brief">
        <Brief brief={state.brief} />
      </p>
      <div className="progress" title={`${state.new_companies} of ${state.target} new companies`}>
        <div className="bar" style={{ width: `${pct}%` }} />
        <span>
          {state.new_companies}/{state.target} new companies
        </span>
      </div>
      <div className="stats-row">
        {state.max_cycles > 1 && (
          <span>
            Cycle <b>{state.cycle}</b>/{state.max_cycles}
          </span>
        )}
        <span>
          Round <b>{state.round}</b>/{state.max_rounds}
        </span>
        <span>
          Elapsed <b>{fmtDuration(elapsed(state, now))}</b>
        </span>
        <span className="spacer" />
        <a className="button" href={`/api/excel/download?run_id=${encodeURIComponent(runId)}`}>
          ⬇ Rows from this run
        </a>
        {live && (
          <button
            className="danger"
            disabled={stopping || state.stop_requested}
            onClick={async () => {
              setStopping(true);
              await postJSON(`/api/runs/${encodeURIComponent(runId)}/stop`);
            }}
          >
            {state.stop_requested ? "Stopping after this step…" : "Stop"}
          </button>
        )}
      </div>
      {state.excel_locked && fileLocked && (
        <div className="notice error">
          The master Excel file is open in another program, so it can't be saved. Close it in Excel: saving is
          retried automatically and nothing is lost (rows are kept in memory and the download still works).
        </div>
      )}
      {state.summary && (
        <div className={`notice ${state.status === "failed" ? "error" : "ok"}`}>{state.summary}</div>
      )}
      <TotalsTable s={state} />
      <Timeline runId={runId} events={events} />
    </div>
  );
}

// ---------------------------------------------------------------- timeline
type Item =
  | { kind: "event"; e: RunEvent }
  | { kind: "tool"; start: RunEvent; end?: RunEvent };

function buildItems(events: RunEvent[]): Item[] {
  const items: Item[] = [];
  const tools = new Map<string, Item & { kind: "tool" }>();
  for (const e of events) {
    if (e.type === "totals") continue;
    if (e.type === "tool_started") {
      const it = { kind: "tool" as const, start: e };
      tools.set(e.call_id as string, it);
      items.push(it);
    } else if (e.type === "tool_finished") {
      const it = tools.get(e.call_id as string);
      if (it) it.end = e;
      else items.push({ kind: "tool", start: e, end: e });
    } else items.push({ kind: "event", e });
  }
  return items;
}

function Timeline({ runId, events }: { runId: string; events: RunEvent[] }) {
  const items = useMemo(() => buildItems(events), [events]);
  const box = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);

  useLayoutEffect(() => {
    const el = box.current;
    if (el && atBottom.current) el.scrollTop = el.scrollHeight; // follow new events unless scrolled up
  }, [items]);

  return (
    <div
      className="timeline"
      ref={box}
      onScroll={(ev) => {
        const el = ev.currentTarget;
        atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
      }}
    >
      {items.map((it) =>
        it.kind === "tool" ? (
          <ToolItem key={`t${it.start.seq}`} runId={runId} start={it.start} end={it.end} />
        ) : (
          <EventItem key={it.e.seq} e={it.e} />
        ),
      )}
    </div>
  );
}

const time = (ts: string) => ts.slice(11, 19);

function EventItem({ e }: { e: RunEvent }) {
  const head = (label: string, cls = "") => (
    <div className={`tl-head ${cls}`}>
      <span className="tl-time">{time(e.ts)}</span>
      <span className="tl-label">{label}</span>
    </div>
  );
  switch (e.type) {
    case "run_queued":
      return <div className="tl">{head("Queued")}</div>;
    case "run_started":
      return (
        <div className="tl">
          {head("Run started")}
          <div className="tl-body muted">
            model {String(e.model)} · up to {String(e.max_rounds)} rounds{" "}
            {e.max_cycles ? `× ${String(e.max_cycles)} cycles ` : ""}· {String(e.master_file)}
          </div>
        </div>
      );
    case "llm_round": {
      const calls = (e.tool_calls as string[]) ?? [];
      return (
        <div className="tl llm">
          {head(`${e.cycle && (e.cycle as number) > 1 ? `Cycle ${e.cycle} · ` : ""}Round ${e.round} · Ollama`)}
          <div className="tl-body">
            <span className="muted">
              read {fmtNum(e.prompt_tokens as number)} tokens ({fmtNum(e.cached_tokens as number)} cached) in{" "}
              {String(e.read_s)}s · wrote {fmtNum(e.written_tokens as number)} tokens in {String(e.write_s)}s
              {calls.length ? ` · calls ${calls.join(", ")}` : " · no tool calls"}
            </span>
            {e.thinking ? <Collapsible label="thinking" text={e.thinking as string} /> : null}
            {e.content ? <Collapsible label="reply" text={e.content as string} open /> : null}
          </div>
        </div>
      );
    }
    case "scrape_prefetch":
      return (
        <div className="tl">
          {head(`Scraping ${(e.urls as string[]).length} websites in parallel`)}
          <div className="tl-body muted small">{(e.urls as string[]).join("  ·  ")}</div>
        </div>
      );
    case "save": {
      const notes = (e.notes as string[]) ?? [];
      const added = (e.companies_added as string[]) ?? [];
      const [done, target] = e.progress as number[];
      return (
        <div className="tl save">
          {head(`Saved · ${done}/${target}`, "ok")}
          <div className="tl-body">
            <div>
              <b>{added.length}</b> new companies · <b>{String(e.contacts_added)}</b> contacts added ·{" "}
              <b>{String(e.contacts_updated)}</b> updated
              {e.file_locked ? <span className="err"> · Excel file locked, kept in memory</span> : null}
            </div>
            {added.length > 0 && <ul className="added">{added.map((a) => <li key={a}>{a}</li>)}</ul>}
            {notes.length > 0 && (
              <ul className="notes">
                {notes.map((n, i) => (
                  <li key={i} className={/dropped|not saved|skipped/.test(n) ? "rejected" : ""}>
                    {n}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      );
    }
    case "cycle_started": {
      if ((e.cycle as number) <= 1) return null;
      const [done, target] = e.progress as number[];
      return (
        <div className="tl">
          {head(`Cycle ${e.cycle}/${e.max_cycles} started · ${done}/${target}`, "warn")}
          <div className="tl-body muted">
            The previous cycle {String(e.reason)}. Fresh conversation; it is given the searches already run and
            the companies already saved.
          </div>
        </div>
      );
    }
    case "nudge":
      return (
        <div className="tl">
          {head(`Model stopped early, nudged to continue (${e.n}/${e.max})`, "warn")}
        </div>
      );
    case "excel_locked":
      return <div className="tl">{head("Excel file is open in another program; save will be retried", "err")}</div>;
    case "excel_saved":
      return (
        <div className="tl">
          {head(`Excel file written · ${e.companies} companies, ${e.contacts} contacts`, "ok")}
        </div>
      );
    case "stop_requested":
      return <div className="tl">{head("Stop requested: ending after the current step", "warn")}</div>;
    case "run_finished":
      return (
        <div className="tl">
          {head(`Run ${e.status}`, e.status === "failed" ? "err" : "ok")}
          <div className="tl-body">{String(e.summary || "")}</div>
        </div>
      );
    default:
      return <div className="tl">{head(e.type)}</div>;
  }
}

function argsText(tool: string, args: unknown): string {
  if (!args || typeof args !== "object") return String(args ?? "");
  const a = args as Record<string, unknown>;
  if (tool === "web_search")
    return [`"${a.query}"`, a.topic && a.topic !== "general" ? `topic ${a.topic}` : "", a.country ? `country ${a.country}` : "", a.max_results ? `max ${a.max_results}` : ""]
      .filter(Boolean)
      .join(" · ");
  if (tool === "scrape_website") return String(a.url ?? "");
  if (tool === "save_companies" && Array.isArray(a.companies))
    return a.companies.map((c: any) => c?.company_name).filter(Boolean).join(", ");
  return JSON.stringify(args);
}

function ToolItem({ runId, start, end }: { runId: string; start: RunEvent; end?: RunEvent }) {
  const [open, setOpen] = useState(false);
  const [full, setFull] = useState<string | null>(null);
  const [showArgs, setShowArgs] = useState(false);
  const tool = start.tool as string;

  async function toggle() {
    if (!end) return;
    if (!open && full === null) {
      const ev = await getJSON<RunEvent>(`/api/runs/${encodeURIComponent(runId)}/events/${end.seq}/full`);
      setFull((ev.result as string) ?? "");
    }
    setOpen(!open);
  }

  return (
    <div className={`tl tool ${end?.error ? "failed" : ""}`}>
      <div className="tl-head">
        <span className="tl-time">{time(start.ts)}</span>
        <span className="tl-label">
          <code>{tool}</code> <span className="args">{argsText(tool, start.args)}</span>
        </span>
        <span className="tl-meta">
          {end ? `${end.duration_s}s · ${fmtNum(end.chars as number)} chars` : <span className="spinner">running…</span>}
        </span>
      </div>
      <div className="tl-body">
        <button className="link" onClick={() => setShowArgs(!showArgs)}>
          {showArgs ? "hide" : "show"} arguments
        </button>
        {end && (
          <button className="link" onClick={toggle}>
            {open ? "collapse result" : "expand full result"}
          </button>
        )}
        {showArgs && <pre className="text">{JSON.stringify(start.args, null, 2)}</pre>}
        {end && !open && <pre className="text preview">{end.preview as string}</pre>}
        {open && <pre className="text">{full}</pre>}
      </div>
    </div>
  );
}

function Collapsible({ label, text, open = false }: { label: string; text: string; open?: boolean }) {
  const [isOpen, setOpen] = useState(open || text.length < 200);
  return (
    <div className="collapsible">
      <button className="link" onClick={() => setOpen(!isOpen)}>
        {isOpen ? "▾" : "▸"} {label}
      </button>
      {isOpen ? <pre className="text">{text}</pre> : <span className="muted small"> {text.slice(0, 120)}…</span>}
    </div>
  );
}
