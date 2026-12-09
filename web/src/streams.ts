// Live updates over Server-Sent Events. The browser's EventSource reconnects by itself and sends
// Last-Event-ID, and the server replays what was missed, so a dropped connection resumes cleanly.
import { useEffect, useRef, useState } from "react";
import type { ExcelState, RunEvent, RunState } from "./api";
import { applyEvent, emptyState } from "./runState";

export type Connection = "connecting" | "live" | "reconnecting" | "closed";

/** All events of one run: replay of the past, then live. */
export function useRunEvents(runId: string | null) {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [state, setState] = useState<RunState | null>(null);
  const [conn, setConn] = useState<Connection>("connecting");

  useEffect(() => {
    if (!runId) return;
    setEvents([]);
    setState(emptyState(runId));
    setConn("connecting");
    let lastSeq = 0;
    let buffer: RunEvent[] = [];
    let frame = 0;
    // Batch events per animation frame: a replay of thousands of events renders once, not thousands of times.
    const flush = () => {
      frame = 0;
      const batch = buffer;
      buffer = [];
      setEvents((prev) => prev.concat(batch));
      setState((prev) => batch.reduce(applyEvent, prev ?? emptyState(runId)));
    };
    const es = new EventSource(`/api/runs/${encodeURIComponent(runId)}/stream`);
    es.onopen = () => setConn("live");
    es.onerror = () => setConn(es.readyState === EventSource.CLOSED ? "closed" : "reconnecting");
    es.onmessage = (m) => {
      const e = JSON.parse(m.data) as RunEvent;
      if (e.seq <= lastSeq) return; // never apply an event twice
      lastSeq = e.seq;
      buffer.push(e);
      if (!frame) frame = requestAnimationFrame(flush);
    };
    es.addEventListener("end", () => {
      es.close();
      setConn("closed");
    });
    return () => {
      es.close();
      if (frame) cancelAnimationFrame(frame);
    };
  }, [runId]);

  return { events, state, conn };
}

/** Master file state and the active run's state, for every page. */
export function useGlobalStream() {
  const [excel, setExcel] = useState<ExcelState | null>(null);
  const [active, setActive] = useState<RunState | null>(null);
  const [conn, setConn] = useState<Connection>("connecting");
  const [finishedTick, setFinishedTick] = useState(0); // bumps when any run finishes (history refresh)
  const lastStatus = useRef<string>("");

  useEffect(() => {
    const es = new EventSource("/api/stream");
    es.onopen = () => setConn("live");
    es.onerror = () => setConn(es.readyState === EventSource.CLOSED ? "closed" : "reconnecting");
    es.onmessage = (m) => {
      const msg = JSON.parse(m.data);
      if (msg.type === "excel") setExcel(msg as ExcelState);
      else if (msg.type === "runs_deleted") setFinishedTick((t) => t + 1); // another page deleted runs: refresh history
      else if (msg.type === "run_state") {
        const s = msg.state as RunState;
        const key = `${s.run_id}:${s.status}`;
        if (key !== lastStatus.current) {
          lastStatus.current = key;
          setFinishedTick((t) => t + 1);
        }
        setActive(s);
      }
    };
    return () => es.close();
  }, []);

  return { excel, active, conn, finishedTick };
}
