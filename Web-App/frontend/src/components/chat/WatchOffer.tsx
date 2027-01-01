import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../../api/client";
import { failureMessage, isAbortError } from "../../api/errors";
import type { Watchlist } from "../../api/types";
import { useMaybeAuth } from "../../auth/authStore";
import { useChat, type PageEntity } from "../../chat/chatStore";
import { paths, type ReturnState } from "../../routes";

type Field = "devices" | "companies";

interface Target {
  field: Field;
  entity_id: string;
  title: string;
}

/** What a page can add to the watchlist: a device (and its company, if it has a page) or a
 * company. Product codes: nothing, the watchlist does not hold them. */
function targetsOf(page: PageEntity | null): Target[] {
  if (!page?.watchable) return [];
  const { entity_type: kind, entity_id: id } = page.entity;
  if (kind === "manufacturer") return [{ field: "companies", entity_id: id, title: page.title }];
  if (kind !== "device") return [];
  const targets: Target[] = [{ field: "devices", entity_id: id, title: page.title }];
  if (page.company) targets.push({ field: "companies", ...page.company });
  return targets;
}

const ids = (list: Watchlist, field: Field) => list[field].map((i) => i.entity_id);

/**
 * On a device or company page, the assistant offers to add the device and its company to the
 * watchlist, so the visitor need not find them again on the Watchlist page. It says when an
 * entry is already there, and when a list is full (20 devices, 10 companies) that one must be
 * removed first. "Not now" hides it for that page until a reload. Shown once the page has
 * loaded (the entry's name is known) and only for entries with data.
 */
export function WatchOffer({ onNavigate }: { onNavigate?: () => void }) {
  const auth = useMaybeAuth();
  const { pageEntity, watchOfferHidden, hideWatchOffer } = useChat();
  const targets = targetsOf(pageEntity);
  if (!auth || !pageEntity || targets.length === 0) return null;
  const key = `${pageEntity.entity.entity_type}|${pageEntity.entity.entity_id}`;
  if (watchOfferHidden.includes(key)) return null;
  const hide = () => hideWatchOffer(key);
  if (!auth.user) return <LoginOffer title={pageEntity.title} onHide={hide} onNavigate={onNavigate} />;
  // key: a new page or user starts with a fresh card (list, "added", errors).
  return (
    <OfferCard
      key={`${key}|${auth.user.username}|${targets.map((t) => t.entity_id).join("|")}`}
      targets={targets}
      onHide={hide}
      onNavigate={onNavigate}
    />
  );
}

function LoginOffer({ title, onHide, onNavigate }: { title: string; onHide: () => void; onNavigate?: () => void }) {
  const location = useLocation();
  const state: ReturnState = { from: `${location.pathname}${location.search}` };
  return (
    <section className="watch-offer" aria-label="Watchlist">
      <p>
        <Link to={paths.login()} state={state} onClick={onNavigate}>
          Log in
        </Link>{" "}
        to add <b>{title}</b> to your watchlist and get a weekly e-mail about it.
      </p>
      <div className="watch-offer-foot">
        <button type="button" className="btn secondary small" onClick={onHide}>
          Not now
        </button>
      </div>
    </section>
  );
}

function OfferCard({ targets, onHide, onNavigate }: { targets: Target[]; onHide: () => void; onNavigate?: () => void }) {
  const [list, setList] = useState<Watchlist | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [added, setAdded] = useState<string[]>([]);

  useEffect(() => {
    const ctrl = new AbortController();
    api
      .watchlist({ signal: ctrl.signal })
      .then(setList)
      .catch((e: unknown) => {
        if (!isAbortError(e)) setError(failureMessage(e));
      });
    return () => ctrl.abort();
  }, []);

  // Reads the list again just before saving, so a change made meanwhile (another tab, the
  // Watchlist page) is kept, and a list that filled up meanwhile is reported instead of sent.
  async function add(t: Target) {
    setBusy(true);
    setError(null);
    try {
      const current = await api.watchlist();
      const taken = ids(current, t.field);
      if (taken.includes(t.entity_id) || taken.length >= current.limits[t.field]) {
        setList(current);
        return;
      }
      const next = { devices: ids(current, "devices"), companies: ids(current, "companies") };
      next[t.field] = [...taken, t.entity_id];
      const saved = await api.saveWatchlist(next.devices, next.companies);
      setList(saved);
      setAdded((a) => [...a, t.entity_id]);
    } catch (e) {
      setError(failureMessage(e));
    } finally {
      setBusy(false);
    }
  }

  if (!list && !error) return null;        // loading: nothing yet, so nothing jumps

  const on = (t: Target) => !!list && ids(list, t.field).includes(t.entity_id);
  const offerLeft = !!list && targets.some((t) => !on(t) && ids(list, t.field).length < list.limits[t.field]);

  return (
    <section className="watch-offer" aria-label="Watchlist">
      {offerLeft && <p className="watch-offer-title">Get a weekly e-mail when something new is reported or recalled?</p>}
      {list && (
        <ul className="watch-offer-items">
          {targets.map((t) => {
            const what = t.field === "devices" ? "devices" : "companies";
            const full = ids(list, t.field).length >= list.limits[t.field];
            return (
              <li key={`${t.field}|${t.entity_id}`}>
                {on(t) && added.includes(t.entity_id) ? (
                  <span role="status">
                    Added <b>{t.title}</b> to your watchlist.
                  </span>
                ) : on(t) ? (
                  <span>
                    <b>{t.title}</b> is on your watchlist.
                  </span>
                ) : full ? (
                  <span role="status">
                    Your watchlist already has {list.limits[t.field]} {what}, the most it can hold. To add{" "}
                    <b>{t.title}</b>, first remove one on the Watchlist page.
                  </span>
                ) : (
                  <button type="button" className="btn small" disabled={busy} onClick={() => void add(t)}>
                    Add {t.title}
                    {t.field === "companies" ? " (company)" : ""}
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {list && added.length > 0 && list.status === "none" && (
        <p>Add your e-mail address on the Watchlist page to get the weekly e-mail.</p>
      )}
      {error && (
        <p className="notice" role="alert">
          {error}
        </p>
      )}
      <div className="watch-offer-foot">
        <Link to={paths.watchlist()} onClick={onNavigate}>
          Open your watchlist
        </Link>
        <button type="button" className="btn secondary small" onClick={onHide}>
          {offerLeft && added.length === 0 ? "Not now" : "Close"}
        </button>
      </div>
    </section>
  );
}
