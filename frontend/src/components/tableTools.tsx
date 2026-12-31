import { useMemo, useState, type ReactNode } from "react";

/** One table standard (UX-13, 15, 16, 31): filter box, up to three column filters, sort, all on rows already loaded. */
type Value = string | number | null | undefined;
type FilterDef<T> = { key: string; label: string; get: (row: T) => string | null | undefined };
export type TableOptions<T> = {
  search: (row: T) => string;
  filters?: FilterDef<T>[]; // at most three
  sorts: Record<string, (row: T) => Value>;
  /** Default order (UX-15): rows that need the user first. Lower rank comes first; ties keep the server's order. */
  needsFirst?: (row: T) => number;
};

const compare = (a: Value, b: Value) => {
  if (a == null && b == null) return 0;
  if (a == null) return 1;
  if (b == null) return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: "base" });
};

export function useTable<T>(rows: T[] | undefined, options: TableOptions<T>, labels: Record<string, string> = {}) {
  const [query, setQuery] = useState("");
  const [values, setValues] = useState<Record<string, string>>({});
  const [sort, setSort] = useState<{ key: string; dir: "asc" | "desc" } | null>(null);
  const all = rows ?? [];
  const filters = (options.filters ?? []).slice(0, 3);

  const choices = useMemo(() => {
    const out: Record<string, string[]> = {};
    for (const f of filters) out[f.key] = [...new Set(all.map((r) => f.get(r)).filter((v): v is string => !!v))].sort(compare);
    return out;
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [all]);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    let out = all.filter((r) => (!q || options.search(r).toLowerCase().includes(q)) && filters.every((f) => !values[f.key] || f.get(r) === values[f.key]));
    if (sort && options.sorts[sort.key]) {
      const get = options.sorts[sort.key];
      out = [...out].sort((a, b) => (sort.dir === "asc" ? 1 : -1) * compare(get(a), get(b)));
    } else if (options.needsFirst) {
      const rank = options.needsFirst;
      out = [...out].sort((a, b) => rank(a) - rank(b)); // stable: ties keep the original order
    }
    return out;
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [all, query, values, sort]);

  const hasFilters = !!query.trim() || Object.values(values).some(Boolean);
  const order = sort ? `Sorted by ${labels[sort.key] || sort.key}, ${sort.dir === "asc" ? "lowest first" : "highest first"}`
    : options.needsFirst ? "Sorted: needs action first" : "";
  return {
    shown, total: all.length, query, setQuery, values, filters, choices, order, hasFilters, sort,
    setFilter: (key: string, value: string) => setValues((v) => ({ ...v, [key]: value })),
    toggleSort: (key: string) => setSort((s) => (s?.key === key ? (s.dir === "asc" ? { key, dir: "desc" } : null) : { key, dir: "asc" })),
    clear: () => { setQuery(""); setValues({}); },
  };
}
export type Table<T> = ReturnType<typeof useTable<T>>;

export function TableToolbar<T>({ table, label, refresh }: {
  table: Table<T>;
  label: string;
  /** UX-31: the real time the data was last loaded, and a manual refresh. */
  refresh?: { updatedAt: number; onRefresh: () => void; fetching?: boolean };
}) {
  const time = refresh?.updatedAt ? new Date(refresh.updatedAt).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false }) : "";
  return (
    <div className="tbl-toolbar" role="group" aria-label={`Filter ${label}`}>
      <input
        type="search" className="input tbl-filter" data-table-filter value={table.query}
        onChange={(e) => table.setQuery(e.target.value)} placeholder={`Filter ${label}`} aria-label={`Filter ${label} (press / to focus)`}
      />
      {table.filters.map((f) => (
        <select key={f.key} className="select tbl-select" value={table.values[f.key] || ""} aria-label={f.label} onChange={(e) => table.setFilter(f.key, e.target.value)}>
          <option value="">{f.label}: all</option>
          {(table.choices[f.key] || []).map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
      ))}
      {table.hasFilters ? <button type="button" className="btn btn-sm btn-ghost" onClick={table.clear}>Clear filters</button> : null}
      <span className="tbl-meta" role="status">
        {table.hasFilters ? `${table.shown.length} of ${table.total} shown` : `${table.total} ${table.total === 1 ? "row" : "rows"}`}
        {table.order ? <> {"·"} {table.order}</> : null}
        {time ? <> {"·"} Updated {time}</> : null}
      </span>
      {refresh ? <button type="button" className="btn btn-sm btn-ghost" onClick={refresh.onRefresh} disabled={refresh.fetching}>{refresh.fetching ? "Refreshing..." : "Refresh"}</button> : null}
    </div>
  );
}

/** A column header the user can click to sort by (UX-16). `numeric` right-aligns it. */
export function SortTh<T>({ table, col, numeric, children, className }: { table: Table<T>; col: string; numeric?: boolean; children: ReactNode; className?: string }) {
  const active = table.sort?.key === col ? table.sort.dir : null;
  return (
    <th className={`${numeric ? "num " : ""}${className || ""}`} aria-sort={active === "asc" ? "ascending" : active === "desc" ? "descending" : "none"}>
      <button type="button" className="sort-btn" onClick={() => table.toggleSort(col)}>
        {children}<span className="sort-arrow" aria-hidden="true">{active === "asc" ? " ▲" : active === "desc" ? " ▼" : ""}</span>
      </button>
    </th>
  );
}
