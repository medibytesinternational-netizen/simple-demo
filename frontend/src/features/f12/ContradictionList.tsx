import { EvidenceChip } from "../../components/Evidence";
import { Banner, ListRow, Pill } from "../../components/ui";
import { conflictKindLabel, type F12Contradiction } from "./types";

/** Record conflicts found before review, each with the sources and what each source says. */
export function ContradictionList({ items }: { items: F12Contradiction[] }) {
  if (!items.length) {
    return <Banner tone="success">No conflicts found between the records. The insurer (TPA) review is not held up by conflicts.</Banner>;
  }
  return (
    <div className="contradictions">
      <div className="rows">
        {items.map((item) => (
          <ListRow
            key={item.id}
            icon="alert"
            tone="critical"
            title={item.title}
            chips={<Pill tone="critical">{conflictKindLabel(item.kind)}</Pill>}
            body={item.explanation}
            expand={
              item.evidence?.length ? (
                <div className="contradiction-sources">
                  <span className="small muted">What each record says:</span>
                  {item.evidence.map((source) => (
                    <div className="contradiction-source" key={source.event_id}>
                      <EvidenceChip eventIds={[source.event_id]} label={source.title} />
                      {source.quote ? <q className="small muted">{source.quote}</q> : null}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="contradiction-sources">
                  <EvidenceChip eventIds={item.evidence_event_ids} />
                </div>
              )
            }
          />
        ))}
      </div>
      <Banner tone="warning">
        The insurer (TPA) review is on hold until a person checks each conflict above and corrects or confirms the record.
      </Banner>
    </div>
  );
}
