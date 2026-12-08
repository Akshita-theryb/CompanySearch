import { useEffect, useRef, useState } from "react";
import { getJSON, runWindow, type RowsResponse } from "./api";
import { Grid } from "./components/Grid";
import { History } from "./components/History";
import { RunView, StatusBadge } from "./components/RunView";
import { SearchForm } from "./components/SearchForm";
import { Settings } from "./components/Settings";
import { useGlobalStream, useRunEvents } from "./streams";

type Route = { page: "new" } | { page: "history" } | { page: "settings" } | { page: "run"; id: string };

function parseHash(): Route {
  const m = location.hash.match(/^#\/run\/([\w-]+)/);
  if (m) return { page: "run", id: m[1] };
  if (location.hash.startsWith("#/history")) return { page: "history" };
  if (location.hash.startsWith("#/settings")) return { page: "settings" };
  return { page: "new" };
}

function useRoute(): Route {
  const [route, setRoute] = useState(parseHash);
  useEffect(() => {
    const on = () => setRoute(parseHash());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}

/** Rows of the master file, re-fetched whenever the server says its version changed. */
function useRows(version: number | undefined) {
  const [data, setData] = useState<RowsResponse | null>(null);
  const loading = useRef(false);
  const again = useRef(false);
  useEffect(() => {
    if (version === undefined) return;
    const load = async () => {
      if (loading.current) {
        again.current = true; // a save happened while loading: fetch once more afterwards
        return;
      }
      loading.current = true;
      try {
        const d = await getJSON<RowsResponse>("/api/excel/rows");
        setData((prev) => (prev && prev.version > d.version ? prev : d));
      } finally {
        loading.current = false;
        if (again.current) {
          again.current = false;
          load();
        }
      }
    };
    load();
  }, [version]);
  return data;
}

export function App() {
  const route = useRoute();
  const { excel, active, conn: globalConn, finishedTick } = useGlobalStream();
  const rows = useRows(excel?.version);
  const activeRunning = active && (active.status === "running" || active.status === "queued") ? active : null;

  // The run whose rows are highlighted: the one being viewed, otherwise the active one.
  const viewedId = route.page === "run" ? route.id : activeRunning?.run_id ?? null;
  const run = useRunEvents(viewedId);

  return (
    <div className="app">
      <header>
        <h1>Company Search</h1>
        <nav>
          <a className={route.page === "new" ? "on" : ""} href="#/">
            New search
          </a>
          <a className={route.page === "history" ? "on" : ""} href="#/history">
            History
          </a>
          <a className={route.page === "settings" ? "on" : ""} href="#/settings">
            Settings
          </a>
          {activeRunning && (
            <a className="active-run" href={`#/run/${activeRunning.run_id}`}>
              <StatusBadge status={activeRunning.status} /> {activeRunning.new_companies}/{activeRunning.target} ·
              {activeRunning.max_cycles > 1 ? `cycle ${activeRunning.cycle} · ` : ""}round {activeRunning.round}
            </a>
          )}
        </nav>
        <span className="spacer" />
        {excel && (
          <span className="master">
            {excel.path}: <b>{excel.companies.toLocaleString()}</b> companies, <b>{excel.contacts.toLocaleString()}</b>{" "}
            contacts
            {excel.locked ? <span className="err"> · file open in Excel, retrying save…</span> : excel.unsaved ? " · saving…" : ""}
          </span>
        )}
        <a className="button" href="/api/excel/download">
          ⬇ Download Excel
        </a>
        {globalConn !== "live" && <span className="conn reconnecting">● {globalConn}</span>}
      </header>
      {excel?.locked && (
        <div className="banner">
          The master file <b>{excel.path}</b> is open in another program (Excel), so it can't be written. Close it:
          saving is retried automatically. Nothing is lost, and Download still works (it is built from memory).
        </div>
      )}
      <main>
        <section className="left">
          {route.page === "new" && <SearchForm active={activeRunning} onStarted={(id) => (location.hash = `#/run/${id}`)} />}
          {route.page === "history" && <History refreshKey={finishedTick} selected={null} />}
          {route.page === "settings" && <Settings active={activeRunning} />}
          {route.page === "run" && <RunView runId={route.id} events={run.events} state={run.state} conn={run.conn} fileLocked={!!excel?.locked} />}
        </section>
        <section className="right">
          <Grid data={rows} window={runWindow(run.state)} runLabel={viewedId} />
        </section>
      </main>
    </div>
  );
}
