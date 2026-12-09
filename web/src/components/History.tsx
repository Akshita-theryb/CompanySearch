import { useEffect, useState } from "react";
import { fmtDuration, fmtNum, getJSON, postJSON, type RunState } from "../api";
import { Brief, StatusBadge } from "./RunView";

export function History({ refreshKey, selected }: { refreshKey: number; selected: string | null }) {
  const [runs, setRuns] = useState<RunState[] | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  const load = () =>
    getJSON<{ runs: RunState[]; active_run_id: string | null }>("/api/runs").then((r) => {
      setRuns(r.runs);
      setActiveId(r.active_run_id);
      // Forget ticks for runs that are gone (deleted from another page).
      setChecked((prev) => new Set([...prev].filter((id) => r.runs.some((run) => run.run_id === id))));
    });

  useEffect(() => {
    load();
  }, [refreshKey]);

  if (!runs) return <p className="muted">Loading…</p>;
  if (!runs.length) return <p className="muted">No searches yet.</p>;

  const deletable = runs.filter((r) => r.run_id !== activeId).map((r) => r.run_id);
  const allChecked = deletable.length > 0 && deletable.every((id) => checked.has(id));

  const toggle = (id: string) =>
    setChecked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const toggleAll = () => setChecked(allChecked ? new Set() : new Set(deletable));

  const deleteSelected = async () => {
    const ids = [...checked];
    const n = ids.length;
    if (
      !confirm(
        `Delete ${n} search${n === 1 ? "" : "es"} from the history?\n\n` +
          "The companies they found stay in the master Excel file. This cannot be undone.",
      )
    )
      return;
    setBusy(true);
    setMessage("");
    try {
      const { status, data } = await postJSON("/api/runs/delete", { run_ids: ids });
      if (status !== 200) {
        setMessage("Could not delete. Try again.");
        return;
      }
      const skipped: string[] = data.skipped ?? [];
      setMessage(
        `Deleted ${data.deleted.length}.` +
          (skipped.length ? ` ${skipped.length} could not be deleted (running or already gone).` : ""),
      );
      setChecked(new Set());
      await load();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="history">
      <div className="history-head">
        <h2>Run history</h2>
        <button className="danger" disabled={!checked.size || busy} onClick={deleteSelected}>
          {busy ? "Deleting…" : `Delete selected${checked.size ? ` (${checked.size})` : ""}`}
        </button>
        {message && <span className="muted">{message}</span>}
      </div>
      <table>
        <thead>
          <tr>
            <th className="check">
              <input
                type="checkbox"
                title="Select all"
                checked={allChecked}
                disabled={!deletable.length}
                onChange={toggleAll}
              />
            </th>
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
          {runs.map((r) => {
            const running = r.run_id === activeId;
            return (
              <tr
                key={r.run_id}
                className={(r.run_id === selected ? "selected " : "") + (checked.has(r.run_id) ? "checked" : "")}
                onClick={() => (location.hash = `#/run/${r.run_id}`)}
              >
                <td className="check" onClick={(e) => e.stopPropagation()}>
                  <input
                    type="checkbox"
                    checked={checked.has(r.run_id)}
                    disabled={running}
                    title={running ? "This search is running: stop it before deleting" : "Select"}
                    onChange={() => toggle(r.run_id)}
                  />
                </td>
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
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
