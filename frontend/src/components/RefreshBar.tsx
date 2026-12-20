/** UX-31: when the list was last loaded (the real react-query time, never invented) and a manual refresh. */
export function RefreshBar({ updatedAt, fetching, onRefresh }: { updatedAt: number; fetching?: boolean; onRefresh: () => void }) {
  const time = updatedAt ? new Date(updatedAt).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false }) : "";
  return (
    <div className="refresh-bar" role="status">
      {time ? <span className="small muted">Updated {time}</span> : null}
      <button type="button" className="btn btn-sm btn-ghost" onClick={onRefresh} disabled={fetching}>{fetching ? "Refreshing..." : "Refresh"}</button>
    </div>
  );
}
