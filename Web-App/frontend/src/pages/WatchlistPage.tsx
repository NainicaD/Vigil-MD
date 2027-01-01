import { useEffect, useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../api/client";
import { failureMessage, isAbortError } from "../api/errors";
import type { SearchHit, WatchedItem, Watchlist } from "../api/types";
import { useAuth } from "../auth/authStore";
import { WATCHLIST_PRIVACY } from "../auth/privacy";
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import { useSearch } from "../hooks/useSearch";
import { paths, type ReturnState } from "../routes";

export const WATCHLIST_LOGIN_MESSAGE = "Log in to follow devices and companies and get a weekly e-mail.";

/** Where the weekly e-mail goes, and any address still waiting for its confirmation link. */
function EmailStatus({ list }: { list: Watchlist }) {
  const { email, pending_email: pending } = list;
  if (email && pending) {
    return (
      <p role="status">
        Weekly e-mail goes to <b>{email}</b>. We sent a confirmation link to <b>{pending}</b>; it takes
        over once you click it.
      </p>
    );
  }
  if (email) {
    return (
      <p role="status">
        Weekly e-mail on: every Wednesday to <b>{email}</b>, what is new for your watchlist.
      </p>
    );
  }
  if (pending) {
    return (
      <p role="status">
        We sent a confirmation link to <b>{pending}</b>. The weekly e-mail starts once you click it.
      </p>
    );
  }
  return <p role="status">No weekly e-mail yet. Enter an address to get one.</p>;
}

type Field = "devices" | "companies";
const FIELD_KIND: Record<Field, SearchHit["kind"]> = { devices: "device", companies: "manufacturer" };

/** Up to 20 devices and 10 companies, and the address the weekly digest goes to. */
export function WatchlistPage() {
  const { user } = useAuth();
  const location = useLocation();
  const [list, setList] = useState<Watchlist | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [query, setQuery] = useState("");
  const [email, setEmail] = useState("");
  const results = useSearch(useDebouncedValue(query, 300));

  useEffect(() => {
    if (!user) return;
    const ctrl = new AbortController();
    api
      .watchlist({ signal: ctrl.signal })
      .then((w) => {
        setList(w);
        setEmail(w.email ?? w.pending_email ?? "");
      })
      .catch((e: unknown) => {
        if (!isAbortError(e)) setError(failureMessage(e));
      });
    return () => ctrl.abort();
  }, [user]);

  if (!user) {
    const state: ReturnState = { from: location.pathname };
    return (
      <div className="page">
        <h1>Your watchlist</h1>
        <p className="notice">
          {WATCHLIST_LOGIN_MESSAGE}{" "}
          <Link to={paths.login()} state={state}>
            Log in
          </Link>
        </p>
      </div>
    );
  }

  async function run(action: () => Promise<Watchlist | void>) {
    setBusy(true);
    setError(null);
    try {
      const w = await action();
      if (w) setList(w);
    } catch (e) {
      setError(failureMessage(e));
    } finally {
      setBusy(false);
    }
  }

  const ids = (field: Field, w: Watchlist) => w[field].map((i) => i.entity_id);
  const save = (devices: string[], companies: string[]) => run(() => api.saveWatchlist(devices, companies));
  const change = (field: Field, next: string[]) => {
    if (!list) return;
    void save(field === "devices" ? next : ids("devices", list), field === "companies" ? next : ids("companies", list));
  };

  const onEmail = (e: FormEvent) => {
    e.preventDefault();
    void run(() => api.setWatchlistEmail(email));
  };

  const fieldOf = (hit: SearchHit): Field | null =>
    hit.kind === "device" ? "devices" : hit.kind === "manufacturer" ? "companies" : null;
  const hits = results.status === "done" ? results.hits.filter((h) => fieldOf(h)) : [];

  return (
    <div className="page watchlist-page">
      <h1>Your watchlist</h1>
      <p className="lead">{WATCHLIST_PRIVACY}</p>
      {error && (
        <p className="notice" role="alert">
          {error}
        </p>
      )}
      {!list && !error && (
        <p className="hint" role="status">
          Loading your watchlist…
        </p>
      )}

      {list && (
        <>
          <section aria-labelledby="watch-add" className="history-section">
            <h2 id="watch-add">Add devices and companies</h2>
            <label htmlFor="watch-search" className="label">
              Search
            </label>
            <input
              id="watch-search"
              className="input"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Device or company name"
              autoComplete="off"
            />
            {results.status === "error" && <p className="notice">{results.message}</p>}
            {hits.length > 0 && (
              <ul className="watch-results">
                {hits.map((hit) => {
                  const field = fieldOf(hit) as Field;
                  const taken = ids(field, list);
                  const added = taken.includes(hit.entity_id);
                  const full = taken.length >= list.limits[field];
                  return (
                    <li key={hit.id}>
                      <span>
                        <b>{hit.title}</b> {hit.subtitle && <span className="muted">· {hit.subtitle}</span>}{" "}
                        <span className="muted">({field === "devices" ? "device" : "company"})</span>
                      </span>{" "}
                      <button
                        type="button"
                        className="btn small"
                        disabled={busy || added || full}
                        onClick={() => change(field, [...taken, hit.entity_id])}
                        aria-label={`Add ${hit.title}`}
                      >
                        {added ? "Added" : full ? "List full" : "Add"}
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
            {(["devices", "companies"] as Field[])
              .filter((f) => ids(f, list).length >= list.limits[f] && hits.some((h) => fieldOf(h) === f))
              .map((f) => (
                <p key={f} className="hint" role="status">
                  Your watchlist already has {list.limits[f]} {f}, the most it can hold. To add another, first remove
                  one below.
                </p>
              ))}
          </section>

          {(["devices", "companies"] as Field[]).map((field) => (
            <WatchedList
              key={field}
              field={field}
              items={list[field]}
              max={list.limits[field]}
              busy={busy}
              onRemove={(id) => change(field, ids(field, list).filter((x) => x !== id))}
            />
          ))}

          <section aria-labelledby="watch-email" className="history-section">
            <h2 id="watch-email">Weekly e-mail</h2>
            <EmailStatus list={list} />
            <form className="watch-email-form" onSubmit={onEmail} aria-label="Weekly e-mail address">
              <label htmlFor="watch-email-input" className="label">
                E-mail address
              </label>
              <input
                id="watch-email-input"
                className="input"
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                autoComplete="email"
                maxLength={254}
              />{" "}
              <button className="btn" type="submit" disabled={busy || !email.trim()}>
                Send confirmation link
              </button>
            </form>
            {list.status !== "none" && (
              <button type="button" className="btn secondary watch-remove" disabled={busy}
                onClick={() => void run(async () => {
                  await api.deleteWatchlist();
                  return api.watchlist();
                })}>
                Remove my watchlist and address
              </button>
            )}
          </section>
        </>
      )}
    </div>
  );
}

function WatchedList({ field, items, max, busy, onRemove }: {
  field: Field;
  items: WatchedItem[];
  max: number;
  busy: boolean;
  onRemove: (entityId: string) => void;
}) {
  const label = field === "devices" ? "Devices" : "Companies";
  return (
    <section aria-labelledby={`watch-${field}`} className="history-section">
      <h2 id={`watch-${field}`}>
        {label} ({items.length} of {max})
      </h2>
      {items.length === 0 ? (
        <p className="hint">None yet.</p>
      ) : (
        <ul>
          {items.map((item) => (
            <li key={item.entity_id}>
              <Link to={paths.device(FIELD_KIND[field], item.entity_id)}>{item.title}</Link>
              {item.subtitle && <span className="muted"> · {item.subtitle}</span>}{" "}
              <button type="button" className="btn small secondary" disabled={busy}
                onClick={() => onRemove(item.entity_id)} aria-label={`Remove ${item.title}`}>
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
