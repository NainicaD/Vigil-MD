import { Link } from "react-router-dom";
import type { EntityKind, Premarket, PremarketRow } from "../../api/types";
import { formatNumber } from "../../lib/format";
import {
  PREMARKET_KIND_LABEL,
  PREMARKET_KIND_MEANING,
  decisionLabel,
  fdaUrl,
} from "../../lib/premarket";
import { paths } from "../../routes";

const NONE: Record<EntityKind, string> = {
  device: "This device's GUDID records name no premarket submission.",
  product_code: "No PMA has this product code.",
  manufacturer: "No PMA applicant name matches this company.",
};

/**
 * A page's premarket submissions as the API sends them (PMAs first). PMAs link to their page
 * on this site; every kind FDA has a page for links to the FDA database too. The API's note
 * says what the rows rest on and that an approval is not a safety rating; it is always shown.
 */
export function PremarketList({ premarket, kind }: { premarket: Premarket; kind: EntityKind }) {
  const shown = premarket.shown ?? [];
  const total = premarket.total ?? shown.length;
  return (
    <section className="card" aria-labelledby="premarket-heading">
      <h2 id="premarket-heading">Premarket approval and clearance</h2>
      {total === 0 ? (
        <p className="muted">{NONE[kind] ?? NONE.device}</p>
      ) : (
        <>
          <p>
            {kind === "device"
              ? `${formatNumber(total)} premarket ${total === 1 ? "submission" : "submissions"}`
              : `${formatNumber(total)} ${total === 1 ? "PMA" : "PMAs"}`}
            {shown.length < total ? `. Showing ${formatNumber(shown.length)}.` : "."}
          </p>
          <ol className="recalls premarket">
            {shown.map((r, i) => (
              <PremarketItem key={`${r.kind}-${r.submission_number}-${i}`} row={r} />
            ))}
          </ol>
        </>
      )}
      {premarket.note && <p className="hint">{premarket.note}</p>}
    </section>
  );
}

function PremarketItem({ row: r }: { row: PremarketRow }) {
  const label = PREMARKET_KIND_LABEL[r.kind] ?? r.kind;
  const fda = fdaUrl(r.kind, r.submission_number);
  const isPma = r.kind === "pma";
  const known = isPma && r.in_fda_data !== false;
  return (
    <li className="recall">
      <p className="premarket-title">
        <span className="tag">{label}</span>{" "}
        {known ? (
          <Link to={paths.pma(r.submission_number)}>{r.submission_number}</Link>
        ) : (
          <span>{r.submission_number}</span>
        )}
        {known && r.device_name && <span className="premarket-name"> {r.device_name}</span>}
      </p>
      {isPma && known ? (
        <dl className="recall-facts">
          <div>
            <dt>Decision</dt>
            <dd>{decisionLabel(r.decision_code) || "Not given"}</dd>
          </div>
          <div>
            <dt>Date</dt>
            <dd>{r.decision_date ? r.decision_date.slice(0, 10) : "Not given"}</dd>
          </div>
          <div>
            <dt>Supplements</dt>
            <dd>{formatNumber(r.supplements ?? 0)}</dd>
          </div>
        </dl>
      ) : (
        <p className="muted">
          {isPma ? "Not in the FDA PMA data we hold." : PREMARKET_KIND_MEANING[r.kind] ?? "Submission"}
        </p>
      )}
      {known && r.applicant && (
        <p className="recall-reason">
          <span className="label-inline">Applicant: </span>
          {r.applicant}
        </p>
      )}
      {(r.cited_supplements?.length ?? 0) > 0 && (
        <p className="recall-reason">
          <span className="label-inline">Supplements its GUDID records name: </span>
          {r.cited_supplements!.join(", ")}
        </p>
      )}
      {fda && (
        <p className="recall-reason">
          <a href={fda} target="_blank" rel="noopener noreferrer">
            FDA record of {r.submission_number}
          </a>
        </p>
      )}
    </li>
  );
}
