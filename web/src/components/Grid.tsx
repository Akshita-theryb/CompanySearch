// The master Excel file as a grid: same columns as the file, one row per contact.
// Virtualized (only visible rows are in the DOM), so 5,000+ rows stay smooth.
import {
  getCoreRowModel,
  getFilteredRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type ColumnFiltersState,
  type SortingState,
} from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Row, RowsResponse } from "../api";

const ROW_H = 30;
const CHAR_PX = 7.2;

export function Grid({ data, window, runLabel }: {
  data: RowsResponse | null;
  window: [string, string] | null; // FetchedAt range of the run being viewed -> highlighted rows
  runLabel: string | null;
}) {
  const [sorting, setSorting] = useState<SortingState>([]);
  const [filters, setFilters] = useState<ColumnFiltersState>([]);
  const [search, setSearch] = useState("");
  const [grouped, setGrouped] = useState(true);
  const [onlyRun, setOnlyRun] = useState(false);

  const inRun = (r: Row) => !!window && r.FetchedAt >= window[0] && r.FetchedAt <= window[1];
  const rows = useMemo(() => {
    const all = data?.rows ?? [];
    return onlyRun && window ? all.filter(inRun) : all;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, onlyRun, window?.[0], window?.[1]]);

  const columns = useMemo<ColumnDef<Row>[]>(
    () =>
      (data?.columns ?? []).map((c) => ({
        id: c,
        accessorFn: (r: Row) => r[c] ?? "",
        header: c,
        size: Math.round((data?.widths[c] ?? 18) * CHAR_PX),
        filterFn: "includesString",
        sortingFn: "alphanumeric",
      })),
    [data?.columns, data?.widths],
  );

  const table = useReactTable({
    data: rows,
    columns,
    state: { sorting, columnFilters: filters, globalFilter: search },
    onSortingChange: setSorting,
    onColumnFiltersChange: setFilters,
    onGlobalFilterChange: setSearch,
    globalFilterFn: "includesString",
    getCoreRowModel: getCoreRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getRowId: (r, i) => `${r._company}:${i}`,
  });

  const shown = table.getRowModel().rows;
  const scroller = useRef<HTMLDivElement>(null);
  const virtual = useVirtualizer({
    count: shown.length,
    getScrollElement: () => scroller.current,
    estimateSize: () => ROW_H,
    overscan: 20,
  });

  const companyCols = new Set(data?.company_columns ?? []);
  const leafColumns = table.getVisibleLeafColumns();
  const template = leafColumns.map((c) => `${c.getSize()}px`).join(" ");
  const totalWidth = leafColumns.reduce((s, c) => s + c.getSize(), 0);
  const companies = useMemo(() => new Set(shown.map((r) => r.original._company)).size, [shown]);
  const newRows = useMemo(() => (window ? (data?.rows ?? []).filter(inRun).length : 0),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [data, window?.[0], window?.[1]]);

  // When the run saves new rows, bring the newest one into view (the agent appends at the end).
  const seenNew = useRef(newRows);
  useEffect(() => {
    if (newRows > seenNew.current) {
      let last = -1;
      shown.forEach((r, i) => {
        if (inRun(r.original)) last = i;
      });
      if (last >= 0) virtual.scrollToIndex(last, { align: "center" });
    }
    seenNew.current = newRows;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [newRows]);

  const jumpToNew = () => {
    const first = shown.findIndex((r) => inRun(r.original));
    if (first >= 0) virtual.scrollToIndex(first, { align: "start" });
  };

  if (!data) return <p className="muted pad">Loading master file…</p>;

  return (
    <div className="grid-wrap">
      <div className="grid-toolbar">
        <input
          className="search"
          placeholder="Search all columns…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <label>
          <input type="checkbox" checked={grouped} onChange={(e) => setGrouped(e.target.checked)} /> Group companies
        </label>
        {window && (
          <label title={runLabel ?? ""}>
            <input type="checkbox" checked={onlyRun} onChange={(e) => setOnlyRun(e.target.checked)} /> Only rows from
            this run <span className="new-chip">{newRows}</span>
          </label>
        )}
        {window && newRows > 0 && (
          <button className="link" onClick={jumpToNew}>
            jump to this run's rows
          </button>
        )}
        {(filters.length > 0 || sorting.length > 0 || search) && (
          <button
            className="link"
            onClick={() => {
              setFilters([]);
              setSorting([]);
              setSearch("");
            }}
          >
            clear sort &amp; filters
          </button>
        )}
        <span className="spacer" />
        <span className="muted small">
          {shown.length.toLocaleString()} of {data.rows.length.toLocaleString()} rows · {companies.toLocaleString()}{" "}
          companies
        </span>
      </div>
      <div className="grid" ref={scroller}>
        <div style={{ width: totalWidth }}>
          <div className="g-head" style={{ gridTemplateColumns: template }}>
            {leafColumns.map((col) => {
              const s = col.getIsSorted();
              return (
                <div key={col.id} className={`g-th ${companyCols.has(col.id) ? "company" : ""}`}>
                  <button className="g-sort" onClick={col.getToggleSortingHandler()} title="Sort">
                    {col.id} <span className="arrow">{s === "asc" ? "▲" : s === "desc" ? "▼" : ""}</span>
                  </button>
                  <input
                    className="g-filter"
                    placeholder="filter"
                    value={(col.getFilterValue() as string) ?? ""}
                    onChange={(e) => col.setFilterValue(e.target.value || undefined)}
                  />
                </div>
              );
            })}
          </div>
          <div style={{ height: virtual.getTotalSize(), position: "relative" }}>
            {virtual.getVirtualItems().map((vi) => {
              const row = shown[vi.index];
              const r = row.original;
              const prev = vi.index > 0 ? shown[vi.index - 1].original : null;
              const next = vi.index + 1 < shown.length ? shown[vi.index + 1].original : null;
              const continues = grouped && prev?._company === r._company; // same company as the row above
              const lastOfBlock = next?._company !== r._company;
              const cls = ["g-row", inRun(r) ? "new" : "", continues ? "cont" : "", lastOfBlock ? "block-end" : ""];
              return (
                <div
                  key={row.id}
                  className={cls.join(" ")}
                  style={{ gridTemplateColumns: template, transform: `translateY(${vi.start}px)`, height: ROW_H }}
                >
                  {leafColumns.map((col) => {
                    const v = r[col.id] ?? "";
                    const hide = continues && companyCols.has(col.id);
                    return (
                      <div key={col.id} className={`g-td ${companyCols.has(col.id) ? "company" : ""}`} title={hide ? "" : v}>
                        {hide ? "" : col.id === "Website" && /^https?:\/\//i.test(v) ? <a href={v} target="_blank" rel="noreferrer">{v}</a> : v}
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}
