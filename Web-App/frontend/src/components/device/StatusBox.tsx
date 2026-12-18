import type { EntityKind, EntityStatus, RecallStatus, ReportStatus } from "../../api/types";
import { formatNumber } from "../../lib/format";

/** FDA's recall database, for the exact products and lots of a recall. */
export const FDA_RECALLS_URL = "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfRES/res.cfm";

const QUESTION: Record<EntityKind, { recalls: string; reports: string; you: string }> = {
  device: {
    recalls: "Has this device been recalled?",
    reports: "Have people reported problems with it?",
    you: "If you use this device",
  },
  manufacturer: {
    recalls: "Have this company's devices been recalled?",
    reports: "Have people reported problems with its devices?",
    you: "If you use one of its devices",
  },
  product_code: {
    recalls: "Have devices of this type been recalled?",
    reports: "Have people reported problems with them?",
    you: "If you use a device of this type",
  },
};

/** FDA's own recall classes, in plain words (FDA's definitions, not our rating). */
const CLASS_WORDS: Record<string, string> = {
  "Class I": "Class I, its most serious level: using the product could cause serious health problems or death",
  "Class II": "Class II, its middle level: the product could cause temporary or treatable health problems",
  "Class III": "Class III, its lowest level: the product is unlikely to cause health problems",
};

const MONTH = new Intl.DateTimeFormat("en-US", { month: "long", year: "numeric", timeZone: "UTC" });

/** "March 2025" from "2025-03-14"; the text itself if it is not a date. */
function month(day: string): string {
  const d = new Date(`${day.slice(0, 10)}T00:00:00Z`);
  return Number.isNaN(d.getTime()) ? day : MONTH.format(d);
}

const year = (day: string | null) => (day ? day.slice(0, 4) : null);

function span(first: string | null, last: string | null): string {
  if (!first || !last || first === last) return first || last ? ` (${first ?? last})` : "";
  return ` (${first} to ${last})`;
}

const n = (count: number, one: string, many: string) => `${formatNumber(count)} ${count === 1 ? one : many}`;

/**
 * The page's answer for someone who knows nothing about recalls: "Has it been recalled?" and
 * "Have people reported problems?", in plain words, from all of the entry's records (filters
 * do not apply). FDA's own terms are one click away. Neutral style, no colours or icons that
 * could read as danger or safety, no rating of our own (handover §4).
 */
export function StatusBox({ status, kind }: { status: EntityStatus; kind: EntityKind }) {
  const q = QUESTION[kind] ?? QUESTION.device;
  const r = status.recalls;
  return (
    <section className="status-box" aria-labelledby="status-heading">
      <h2 id="status-heading" className="status-title">
        At a glance
      </h2>
      {r && (
        <div className="status-part">
          <h3>{q.recalls}</h3>
          <RecallAnswer r={r} />
        </div>
      )}
      <div className="status-part">
        <h3>{q.reports}</h3>
        <ReportAnswer s={status.reports} />
      </div>
      <div className="status-part status-you">
        <h3>What this means</h3>
        <ul>
          {r && r.total > 0 && (
            <li>
              A recall usually covers certain models or batches, not every unit.{" "}
              <a href="#recalls-heading">The recall list below</a> names the products.
            </li>
          )}
          {r && r.total === 0 && (
            <li>No recalls found means none in the FDA data we hold. It does not mean there are no problems.</li>
          )}
          {status.reports.total > 0 && <li>A report to FDA is not proof that the device caused the problem.</li>}
          <li>
            {q.you}, ask your doctor or the seller, or check{" "}
            <a href={FDA_RECALLS_URL} target="_blank" rel="noopener noreferrer">
              FDA&apos;s recall database
            </a>
            .
          </li>
        </ul>
      </div>
      <details className="status-details">
        <summary>FDA details and what the words mean</summary>
        <FdaDetails status={status} />
      </details>
    </section>
  );
}

function RecallAnswer({ r }: { r: RecallStatus }) {
  const past = r.completed + r.terminated;
  if (r.total === 0) return <p className="status-answer">No recalls found in the FDA data we hold.</p>;
  if (r.open > 0) {
    return (
      <>
        <p className="status-answer">
          Yes, and {r.open === 1 ? "1 recall is" : `${formatNumber(r.open)} recalls are`} still going on.
        </p>
        <p>
          {r.open === 1 ? "It started" : "The most recent started"}
          {r.open_latest ? ` in ${month(r.open_latest)}.` : " on a date FDA did not give."}
          {r.open_class && CLASS_WORDS[r.open_class]
            ? ` FDA put ${r.open === 1 ? "it" : "the most serious one"} in ${CLASS_WORDS[r.open_class]}.`
            : ""}
        </p>
        {past > 0 && (
          <p>
            {n(past, "earlier recall", "earlier recalls")}
            {span(year(r.past_first), year(r.past_latest))} {past === 1 ? "is" : "are"} finished.
          </p>
        )}
      </>
    );
  }
  return (
    <>
      <p className="status-answer">
        Yes, but {r.total === 1 ? "the recall is" : `all ${formatNumber(r.total)} recalls are`} finished.
      </p>
      <p>
        {pastWhen(r.total, year(r.past_first), year(r.past_latest))}
        {r.past_class && CLASS_WORDS[r.past_class]
          ? ` FDA put ${r.total === 1 ? "it" : "the most serious one"} in ${CLASS_WORDS[r.past_class]}.`
          : ""}
      </p>
    </>
  );
}

/** "It was in 2019." / "The first was in 2015, the latest in 2024." / "" without dates. */
function pastWhen(total: number, first: string | null, last: string | null): string {
  if (!first && !last) return "";
  if (total === 1 || !first || !last || first === last) return `${total === 1 ? "It was" : "They were"} in ${last ?? first}.`;
  return `The first was in ${first}, the latest in ${last}.`;
}

function ReportAnswer({ s }: { s: ReportStatus }) {
  if (s.total === 0) {
    return <p className="status-answer">No reports to FDA found (the reports we hold start in 2016).</p>;
  }
  const when =
    s.first_year && s.last_year
      ? s.first_year === s.last_year
        ? ` in ${s.first_year}`
        : ` from ${s.first_year} to ${s.last_year}`
      : "";
  const parts = [
    s.deaths > 0 ? `${n(s.deaths, "mentions", "mention")} a death` : null,
    s.injuries > 0 ? `${n(s.injuries, "mentions", "mention")} an injury` : null,
    s.malfunctions > 0 ? `${n(s.malfunctions, "describes", "describe")} the device not working as expected` : null,
  ].filter(Boolean) as string[];
  return (
    <>
      <p className="status-answer">
        Yes, {n(s.total, "report", "reports")} to FDA{when}.
      </p>
      {parts.length > 0 && <p>Of these, {joinWords(parts)}.</p>}
    </>
  );
}

/** "a, b and c". */
function joinWords(parts: string[]): string {
  return parts.length < 2 ? parts.join("") : `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

function FdaDetails({ status }: { status: EntityStatus }) {
  const r = status.recalls;
  const s = status.reports;
  return (
    <div className="status-fda">
      <dl className="status-facts">
        {r && (
          <>
          <div>
            <dt>Open (FDA status &quot;Open, Classified&quot;)</dt>
            <dd>
              {formatNumber(r.open)}
              {r.open_class ? `, most serious ${r.open_class}` : ""}
            </dd>
          </div>
          <div>
            <dt>Completed</dt>
            <dd>{formatNumber(r.completed)}</dd>
          </div>
          <div>
            <dt>Terminated</dt>
            <dd>
              {formatNumber(r.terminated)}
              {r.past_class ? `; most serious past recall ${r.past_class}` : ""}
            </dd>
          </div>
          </>
        )}
        <div>
          <dt>MAUDE adverse-event reports</dt>
          <dd>
            {formatNumber(s.total)} (Death {formatNumber(s.deaths)}, Injury {formatNumber(s.injuries)}, Malfunction{" "}
            {formatNumber(s.malfunctions)})
          </dd>
        </div>
      </dl>
      <ul className="status-words">
        <li>
          <strong>Recall:</strong> a company fixes, checks or removes a product that has a problem. FDA oversees it.
        </li>
        <li>
          <strong>Open:</strong> the recall is still going on. <strong>Completed:</strong> the company says it is done;
          FDA has not closed it yet. <strong>Terminated:</strong> FDA has confirmed it is done.
        </li>
        <li>
          <strong>Class I, II, III:</strong> FDA&apos;s rating of the risk, from most serious (I) to least serious (III).
        </li>
        <li>
          <strong>MAUDE:</strong> FDA&apos;s database of reports about devices that may have caused or contributed to a
          death or injury, or did not work as expected. Companies, hospitals, patients and others file them; FDA does not confirm each one.
        </li>
        <li>
          Recalls are linked to this page by product code, company, or the device&apos;s name in the recall text, so some
          may be about related models. These figures cover all records, even when filters are on.
        </li>
      </ul>
    </div>
  );
}
