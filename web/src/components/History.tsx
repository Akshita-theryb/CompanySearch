import { useEffect, useState } from "react";
import { fmtDuration, fmtNum, getJSON, type RunState } from "../api";
import { Brief, StatusBadge } from "./RunView";

export function History({ refreshKey, selected }: { refreshKey: number; selected: string | null }) {
  const [runs, setRuns] = useState<RunState[] | null>(null);

  useEffect(() => {
    getJSON<{ runs: RunState[] }>("/api/runs").then((r) => setRuns(r.runs));
  }, [refreshKey]);

  if (!runs) return <p className="muted">Loading…</p>;
  if (!runs.length) return <p className="muted">No searches yet.</p>;
  return (
    <div className="history">
      <h2>Run history</h2>
      <table>
        <thead>
          <tr>
            <th>Run</th>
            <th>Brief</th>
            <th>Outcome</th>
            <th>Saved</th>
            <th>Rounds</th>
            <th>Time</th>
            <th>Serper</th>
            <th>Sites</th>
            <th>Tokens</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => (
            <tr
              key={r.run_id}
              className={r.run_id === selected ? "selected" : ""}
              onClick={() => (location.hash = `#/run/${r.run_id}`)}
            >
              <td className="nowrap">
                <a href={`#/run/${r.run_id}`}>{(r.started ?? r.queued_at ?? "").replace("T", " ")}</a>
              </td>
              <td>
                <Brief brief={r.brief} />
              </td>
              <td title={r.summary}>
                <StatusBadge status={r.status} />
              </td>
              <td>
                {r.new_companies}/{r.target}
              </td>
              <td>{r.round}</td>
              <td className="nowrap">{fmtDuration(r.elapsed_s)}</td>
              <td>{fmtNum(r.totals.serper_credits)}</td>
              <td>
                {fmtNum(r.totals.sites_scraped)}
                {r.totals.sites_tavily_fallback ? ` (${r.totals.sites_tavily_fallback} Tavily)` : ""}
              </td>
              <td>{fmtNum(r.totals.prompt_tokens + r.totals.written_tokens)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
