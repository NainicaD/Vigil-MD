import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api/client";
import { NotFoundError, failureMessage, isAbortError } from "../api/errors";
import type { PmaDecision, PmaRecord } from "../api/types";
import { formatNumber, formatReports } from "../lib/format";
import { decisionLabel, fdaUrl } from "../lib/premarket";
import { paths } from "../routes";

/** What the page is and is not: shown on every PMA page. */
export const PMA_NOTE =
  "From FDA's premarket approval (PMA) data. An approval means FDA found reasonable assurance of " +
  "safety and effectiveness for the approved use; it does not mean a device has no problems. " +
  "See the reports and recalls on each device's page.";

type State =
  | { status: "loading" }
  | { status: "done"; data: PmaRecord }
  | { status: "not_found" }
  | { status: "error"; message: string };

/** One PMA: the original approval, its supplements and the site's devices that cite it. */
export function PmaPage() {
  const { pmaNumber = "" } = useParams();
  const [result, setResult] = useState<{ key: string; state: State } | null>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    api
      .pma(pmaNumber, { signal: ctrl.signal })
      .then((data) => setResult({ key: pmaNumber, state: { status: "done", data } }))
      .catch((error: unknown) => {
        if (isAbortError(error)) return;
        setResult({
          key: pmaNumber,
          state:
            error instanceof NotFoundError
              ? { status: "not_found" }
              : { status: "error", message: failureMessage(error) },
        });
      });
    return () => ctrl.abort();
  }, [pmaNumber]);

  const state: State = result && result.key === pmaNumber ? result.state : { status: "loading" };
  const p = state.status === "done" ? state.data.pma : null;

  useEffect(() => {
    document.title = p ? `${p.pma_number} ${p.device_name ?? ""} · Vigil MD` : "Vigil MD";
    return () => {
      document.title = "Vigil MD";
    };
  }, [p]);

  return (
    <div className="page pma-page">
      <p className="back">
        <Link to={paths.search()}>← Search</Link>
      </p>
      {state.status === "loading" && (
        <p className="hint" role="status">
          Loading…
        </p>
      )}
      {state.status === "error" && <p className="notice">{state.message}</p>}
      {state.status === "not_found" && (
        <>
          <h1>PMA not found</h1>
          <p>
            {pmaNumber} is not in the FDA PMA data we hold. <Link to={paths.search()}>Search again</Link>.
          </p>
        </>
      )}
      {state.status === "done" && <PmaView data={state.data} />}
    </div>
  );
}

function PmaView({ data }: { data: PmaRecord }) {
  const p = data.pma;
  const fda = fdaUrl("pma", p.pma_number);
  return (
    <>
      <header className="entity-head">
        <div className="entity-head-text">
          <span className="tag">PMA {p.pma_number}</span>
          <h1>{p.device_name || p.pma_number}</h1>
          {p.applicant && <p className="entity-company">{p.applicant}</p>}
          {p.generic_name && <p className="entity-codes">{p.generic_name}</p>}
        </div>
      </header>

      <section className="card" aria-labelledby="pma-facts-heading">
        <h2 id="pma-facts-heading">Original approval</h2>
        <dl className="kv">
          <Row k="Decision" v={decisionLabel(p.decision_code)} />
          <Row k="Decision date" v={p.decision_date?.slice(0, 10)} />
          <Row k="Product code" v={p.product_code} />
          <Row k="Supplements" v={formatNumber(p.supplements)} />
          <Row k="Latest supplement" v={p.latest_supplement_date?.slice(0, 10)} />
        </dl>
        {fda && (
          <p>
            <a href={fda} target="_blank" rel="noopener noreferrer">
              FDA record of {p.pma_number}
            </a>
          </p>
        )}
        <p className="hint">{PMA_NOTE}</p>
      </section>

      <section className="card" aria-labelledby="pma-devices-heading">
        <h2 id="pma-devices-heading">Devices on this site that cite it</h2>
        {data.devices_total === 0 ? (
          <p className="muted">No device's GUDID records on this site name this PMA.</p>
        ) : (
          <>
            <p>
              {formatNumber(data.devices_total)} {data.devices_total === 1 ? "device" : "devices"}, by
              their GUDID records
              {data.devices.length < data.devices_total
                ? `. Showing the ${formatNumber(data.devices.length)} with the most reports.`
                : "."}
            </p>
            <ul className="hit-list">
              {data.devices.map((d) => (
                <li key={d.entity_id}>
                  <Link className="hit" to={paths.device("device", d.entity_id)}>
                    <span className="tag">Device</span>
                    <span className="hit-title">{d.title}</span>
                    {d.subtitle && <span className="hit-subtitle">{d.subtitle}</span>}
                    <span className="hit-reports hit-sources">
                      <span className="source">
                        <span className="source-name">MAUDE</span> {formatReports(d.reports) || "0 reports"}
                      </span>
                      <span className="source">
                        <span className="source-name">Recalls</span> {formatNumber(d.recalls ?? 0)}
                      </span>
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          </>
        )}
      </section>

      <section className="card" aria-labelledby="pma-decisions-heading">
        <h2 id="pma-decisions-heading">Decisions</h2>
        <p>
          {formatNumber(data.decisions_total)} {data.decisions_total === 1 ? "decision" : "decisions"}: the
          original first, then supplements, newest first
          {data.decisions.length < data.decisions_total ? `. Showing ${formatNumber(data.decisions.length)}.` : "."}
        </p>
        <ol className="recalls">
          {data.decisions.map((d, i) => (
            <DecisionItem key={`${d.supplement_number ?? "original"}-${i}`} d={d} />
          ))}
        </ol>
      </section>
    </>
  );
}

function DecisionItem({ d }: { d: PmaDecision }) {
  const fda = fdaUrl("pma", d.pma_number, d.supplement_number);
  return (
    <li className="recall">
      <dl className="recall-facts">
        <div>
          <dt>{d.supplement_number ? "Supplement" : "Original"}</dt>
          <dd>{d.supplement_number ?? d.pma_number}</dd>
        </div>
        <div>
          <dt>Decision</dt>
          <dd>{decisionLabel(d.decision_code) || "Not given"}</dd>
        </div>
        <div>
          <dt>Date</dt>
          <dd>{d.decision_date ? d.decision_date.slice(0, 10) : "Not given"}</dd>
        </div>
      </dl>
      {d.supplement_type && (
        <p className="recall-reason">
          <span className="label-inline">Type: </span>
          {d.supplement_type}
        </p>
      )}
      {d.supplement_reason && (
        <p className="recall-reason">
          <span className="label-inline">Reason: </span>
          {d.supplement_reason}
        </p>
      )}
      {fda && (
        <p className="recall-reason">
          <a href={fda} target="_blank" rel="noopener noreferrer">
            FDA record
          </a>
        </p>
      )}
    </li>
  );
}

function Row({ k, v }: { k: string; v: string | null | undefined }) {
  if (!v) return null;
  return (
    <div className="kv-row">
      <dt>{k}</dt>
      <dd>{v}</dd>
    </div>
  );
}
