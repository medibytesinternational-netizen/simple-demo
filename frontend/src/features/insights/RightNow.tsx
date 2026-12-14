import type { UseQueryResult } from "@tanstack/react-query";
import { RecordDrawer } from "./RecordDrawer";
import { HealthHeadline, SectionState, StatusTile } from "./parts";
import { useInsightParams } from "./state";
import type { Overview } from "./types";

/** Dashboard "Right now": the workflow-health headline and seven tiles, each opening its records. */
export function RightNow({ overview }: { overview: UseQueryResult<Overview> }) {
  const p = useInsightParams();
  const data = overview.data;
  const tiles = data?.tiles || [];
  const open = tiles.some((tile) => tile.key === p.panel) ? p.panel : "";
  return (
    <section className="his-box ins-section" aria-labelledby="ins-right-now">
      <h2 className="his-box-title" id="ins-right-now">Right now · Hospital workflow health</h2>
      <SectionState loading={overview.isLoading} error={overview.error} onRetry={() => void overview.refetch()}>
        {data ? (
          <>
            <HealthHeadline health={data.health} tiles={tiles} asOfTime={data.as_of} />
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
