import type { UseQueryResult } from "@tanstack/react-query";
import { RecordDrawer } from "./RecordDrawer";
import { HealthHeadline, SectionState, StatusTile } from "./parts";
import { useInsightParams } from "./state";
import type { Health, Overview, Tile } from "./types";

/** The headline counts for the tiles shown, when some tiles are left out. */
function recount(health: Health, tiles: Tile[]): Health {
  const statuses = tiles.map((t) => t.status).filter(Boolean);
  const n = (s: string) => statuses.filter((x) => x === s).length;
  return { ...health, indicators: statuses.length, measured: statuses.length - n("no_data"),
    green: n("green"), amber: n("amber"), red: n("red"), not_set: n("not_set"), no_data: n("no_data") };
}

/** Dashboard "Right now": the workflow-health headline and its tiles, each opening its records. ``hide`` leaves tiles out. */
export function RightNow({ overview, hide = [] }: { overview: UseQueryResult<Overview>; hide?: string[] }) {
  const p = useInsightParams();
  const data = overview.data;
  const tiles = (data?.tiles || []).filter((tile) => !hide.includes(tile.key));
  const open = tiles.some((tile) => tile.key === p.panel) ? p.panel : "";
  return (
    <section className="his-box ins-section" aria-labelledby="ins-right-now">
      <h2 className="his-box-title" id="ins-right-now">Right now · Hospital workflow health</h2>
      <SectionState loading={overview.isLoading} error={overview.error} onRetry={() => void overview.refetch()}>
        {data ? (
          <>
            <HealthHeadline health={hide.length ? recount(data.health, tiles) : data.health} tiles={tiles} asOfTime={data.as_of} />
            <div className="ins-tiles ins-now">
              {tiles.map((tile) => <StatusTile key={tile.key} tile={tile} onOpen={() => p.open(tile.key)} />)}
            </div>
          </>
        ) : null}
      </SectionState>
      {open ? (
        <RecordDrawer kind={open} period={p.period} wards={data?.filters.wards} onClose={p.close} demoBill={open === "revenue_at_risk"} />
      ) : null}
    </section>
  );
}
