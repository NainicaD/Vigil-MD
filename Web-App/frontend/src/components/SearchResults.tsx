import { Link } from "react-router-dom";
import { ENTITY_KINDS, type EntityKind, type PmaHit, type SearchHit } from "../api/types";
import { KIND_LABEL, formatNumber, formatReports, resultsHeading } from "../lib/format";
import { decisionLabel } from "../lib/premarket";
import { recallTagText } from "../lib/recallTag";
import { paths } from "../routes";

export const NO_RESULTS_MESSAGE = "Nothing found. Try the brand name, the company or the 3-letter product code.";
/** What each source label on a result means. */
export const SOURCES_LEGEND =
  "MAUDE: FDA adverse-event reports · Recalls: FDA device recalls · Enforcement: FDA enforcement reports";

/** Results grouped by kind (devices, companies, product codes), each in the API's order, then
 * the FDA premarket approvals (PMA) that match. */
export function SearchResults({ hits, pma = [], onOpen }: { hits: SearchHit[]; pma?: PmaHit[]; onOpen?: () => void }) {
  if (hits.length === 0 && pma.length === 0) {
    return (
      <p className="notice" role="status">
        {NO_RESULTS_MESSAGE}
      </p>
    );
  }
  const groups = ENTITY_KINDS.map((kind) => ({ kind, hits: hits.filter((h) => h.kind === kind) })).filter(
    (g) => g.hits.length > 0,
  );
  // Hits of a kind this version doesn't know still show, at the end.
  const other = hits.filter((h) => !ENTITY_KINDS.includes(h.kind));

  return (
    <div className="results">
      {groups.map((g) => (
        <section key={g.kind} aria-labelledby={`results-${g.kind}`}>
          <h2 id={`results-${g.kind}`} className="results-heading">
            {resultsHeading(g.kind, g.hits.length)}
          </h2>
          <ul className="hit-list">
            {g.hits.map((h) => (
              <HitItem key={h.id} hit={h} onOpen={onOpen} />
            ))}
          </ul>
        </section>
      ))}
      {other.length > 0 && (
        <ul className="hit-list">
          {other.map((h) => (
            <HitItem key={h.id} hit={h} onOpen={onOpen} />
          ))}
        </ul>
      )}
      {pma.length > 0 && (
        <section aria-labelledby="results-pma">
          <h2 id="results-pma" className="results-heading">
            {pma.length === 1 ? "1 premarket approval (PMA) found" : `Top ${pma.length} premarket approvals (PMA) found`}
          </h2>
          <ul className="hit-list">
            {pma.map((p) => (
              <PmaItem key={p.pma_number} pma={p} onOpen={onOpen} />
            ))}
          </ul>
        </section>
      )}
      {hits.length > 0 && <p className="hint sources-legend">{SOURCES_LEGEND}</p>}
    </div>
  );
}

function PmaItem({ pma: p, onOpen }: { pma: PmaHit; onOpen?: () => void }) {
  const facts = [
    p.applicant,
    // the decision, as on the PMA page: a withdrawn PMA is not "approved"
    [decisionLabel(p.decision_code), p.decision_date?.slice(0, 10)].filter(Boolean).join(" ") || null,
    `${formatNumber(p.supplements)} ${p.supplements === 1 ? "supplement" : "supplements"}`,
  ].filter(Boolean);
  return (
    <li>
      <Link className="hit" to={paths.pma(p.pma_number)} onClick={onOpen}>
        <span className="tag">PMA {p.pma_number}</span>
        <span className="hit-title">{p.device_name || p.pma_number}</span>
        <span className="hit-subtitle">{facts.join(" · ")}</span>
      </Link>
    </li>
  );
}

function HitItem({ hit, onOpen }: { hit: SearchHit; onOpen?: () => void }) {
  const reports = formatReports(hit.reports);
  const kind = KIND_LABEL[hit.kind as EntityKind] ?? hit.kind;
  const hasSources = typeof hit.recalls === "number" || typeof hit.enforcement === "number";
  return (
    <li>
      <Link className="hit" to={paths.device(hit.kind, hit.entity_id)} onClick={onOpen}>
        <span className="tag">{kind}</span>
        <span className="hit-title">{hit.title}</span>
        {hit.subtitle && <span className="hit-subtitle">{hit.subtitle}</span>}
        <RecallTag hit={hit} />
        {(reports || hasSources) && (
          <span className="hit-reports hit-sources">
            {reports && <Source name="MAUDE" value={reports} />}
            {hasSources && <Source name="Recalls" value={formatNumber(hit.recalls ?? 0)} />}
            {hasSources && <Source name="Enforcement" value={formatNumber(hit.enforcement ?? 0)} />}
          </span>
        )}
      </Link>
    </li>
  );
}

function RecallTag({ hit }: { hit: SearchHit }) {
  const text = recallTagText(hit);
  if (!text) return null;
  return <span className={hit.open_recalls ? "recall-tag recall-tag-open" : "recall-tag"}>{text}</span>;
}

/** One source's count on a result, labelled with the source ("MAUDE 1,234 reports"). */
function Source({ name, value }: { name: string; value: string }) {
  return (
    <span className="source">
      <span className="source-name">{name}</span> {value}
    </span>
  );
}
