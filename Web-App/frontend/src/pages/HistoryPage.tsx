import { useEffect, useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../api/client";
import { failureMessage, isAbortError } from "../api/errors";
import type { ChatHistoryItem, HistoryResponse, SearchHistoryItem, ViewHistoryItem } from "../api/types";
import { useAuth } from "../auth/authStore";
import { ACCOUNT_DELETED, HISTORY_DELETED, HISTORY_PRIVACY } from "../auth/privacy";
import { useChat } from "../chat/chatStore";
import { forgetRecentSearches } from "../hooks/useRecentSearches";
import { BotReply } from "../components/chat/BotReply";
import { KIND_LABEL } from "../lib/format";
import { paths, type ReturnState } from "../routes";
import { AccountSettings } from "../components/AccountSettings";

export const HISTORY_LOGIN_MESSAGE = "Log in to see the questions you asked and the pages you opened.";

type Result = { attempt: number } & ({ status: "done"; data: HistoryResponse } | { status: "error"; message: string });

/** "29 Nov 2026, 14:05" in the viewer's own time zone. */
function when(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** Keep the newest entry of each key (lists arrive newest first). */
function newestOnly<T>(items: T[], key: (item: T) => string): T[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    const k = key(item);
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
}

export function HistoryPage() {
  const { user } = useAuth();
  const location = useLocation();
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Result | null>(null);
  const [accountDeleted, setAccountDeleted] = useState(false);

  useEffect(() => {
    if (!user) return;
    const ctrl = new AbortController();
    api
      .history({ signal: ctrl.signal })
      .then((data) => setResult({ attempt, status: "done", data }))
      .catch((error: unknown) => {
        if (isAbortError(error)) return;
        setResult({ attempt, status: "error", message: failureMessage(error) });
      });
    return () => ctrl.abort();
  }, [user, attempt]);

  if (!user && accountDeleted) {
    return (
      <div className="page">
        <h1>Your history</h1>
        <p className="notice" role="status">
          {ACCOUNT_DELETED}
        </p>
      </div>
    );
  }

  if (!user) {
    const state: ReturnState = { from: location.pathname };
    return (
      <div className="page">
        <h1>Your history</h1>
        <p className="notice">
          {HISTORY_LOGIN_MESSAGE}{" "}
          <Link to={paths.login()} state={state}>
            Log in
          </Link>
        </p>
      </div>
    );
  }

  const current = result && result.attempt === attempt ? result : null;

  return (
    <div className="page history-page">
      <h1>Your history</h1>
      <p className="lead">{HISTORY_PRIVACY}</p>

      {!current && (
        <p className="hint" role="status">
          Loading your history…
        </p>
      )}
      {current?.status === "error" && (
        <div className="notice" role="alert">
          <p>{current.message}</p>
          <button type="button" className="btn" onClick={() => setAttempt((n) => n + 1)}>
            Try again
          </button>
        </div>
      )}
      {current?.status === "done" && (
        <>
          <ChatSection items={current.data.chat} />
          <ViewsSection items={current.data.views} />
          <SearchesSection items={current.data.searches} />
        </>
      )}

      <AccountSettings />

      <DeleteControls onHistoryDeleted={() => setAttempt((n) => n + 1)} onAccountDeleted={() => setAccountDeleted(true)} />
    </div>
  );
}

/** "Delete my history" (with a confirmation step) and "Delete my account" (asks for the password). */
function DeleteControls({ onHistoryDeleted, onAccountDeleted }: { onHistoryDeleted: () => void; onAccountDeleted: () => void }) {
  const { deleteAccount } = useAuth();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [accountError, setAccountError] = useState<string | null>(null);

  const removeHistory = async () => {
    setBusy(true);
    setMessage(null);
    try {
      await api.deleteHistory();
      forgetRecentSearches();
      setConfirming(false);
      setMessage(HISTORY_DELETED);
      onHistoryDeleted();
    } catch (error) {
      setMessage(failureMessage(error));
    } finally {
      setBusy(false);
    }
  };

  const removeAccount = async (e: FormEvent) => {
    e.preventDefault();
    if (!password) {
      setAccountError("Enter your password to delete your account.");
      return;
    }
    setBusy(true);
    setAccountError(null);
    try {
      await deleteAccount(password, () => {
        forgetRecentSearches();
        onAccountDeleted();
      });
    } catch (error) {
      setAccountError(failureMessage(error));
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="history-delete" className="history-section history-delete">
      <h2 id="history-delete">Delete</h2>
      {message && (
        <p className="notice" role="status">
          {message}
        </p>
      )}
      {confirming ? (
        <div className="delete-confirm">
          <p>Delete everything in your history? This can't be undone.</p>
          <button type="button" className="btn" disabled={busy} onClick={removeHistory}>
            {busy ? "Deleting…" : "Delete my history"}
          </button>{" "}
          <button type="button" className="btn secondary" disabled={busy} onClick={() => setConfirming(false)}>
            Cancel
          </button>
        </div>
      ) : (
        <button type="button" className="btn secondary" disabled={busy} onClick={() => setConfirming(true)}>
          Delete my history…
        </button>
      )}

      <form className="auth-form delete-account" onSubmit={removeAccount} aria-label="Delete my account" noValidate>
        <p>Delete your account and its history. This can't be undone. Enter your password to confirm.</p>
        <div className="field">
          <label htmlFor="delete-password" className="label">
            Password
          </label>
          <input
            id="delete-password"
            className="input"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </div>
        {accountError && (
          <p className="notice" role="alert">
            {accountError}
          </p>
        )}
        <button type="submit" className="btn" disabled={busy}>
          Delete my account
        </button>
      </form>
    </section>
  );
}

function ChatSection({ items }: { items: ChatHistoryItem[] }) {
  const chat = useChat();
  return (
    <section aria-labelledby="history-chat" className="history-section">
      <h2 id="history-chat">Questions you asked</h2>
      {items.length === 0 ? (
        <p className="muted">No questions yet. Ask the assistant something while logged in.</p>
      ) : (
        <ul className="history-list">
          {items.map((item, i) => (
            <li key={`${item.created_at}-${i}`} className="history-item">
              <p className="history-meta">
                {when(item.created_at)}
                {item.about && <> · about {item.about}</>}
              </p>
              <p className="history-question">{item.question}</p>
              <details>
                <summary>Show the answer</summary>
                <BotReply
                  turn={{
                    id: i,
                    question: item.question,
                    entity: item.entity,
                    about: item.about,
                    context: null,           // a saved answer: no short-term memory to replay
                    state: "done",
                    response: item.answer,
                  }}
                  busy
                  onChoose={() => undefined}
                  onRetry={() => undefined}
                />
              </details>
              <button
                type="button"
                className="btn small secondary"
                disabled={chat.pending}
                onClick={() => {
                  chat.setOpen(true);
                  chat.send(item.question, item.entity, item.about);
                }}
              >
                Ask again
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function ViewsSection({ items }: { items: ViewHistoryItem[] }) {
  const views = newestOnly(items, (v) => `${v.kind}|${v.entity_id}`);
  return (
    <section aria-labelledby="history-views" className="history-section">
      <h2 id="history-views">Device pages you opened</h2>
      {views.length === 0 ? (
        <p className="muted">No device pages yet.</p>
      ) : (
        <ul className="hit-list">
          {views.map((v) => (
            <li key={`${v.kind}|${v.entity_id}`}>
              <Link className="hit" to={paths.device(v.kind, v.entity_id)}>
                <span className="tag">{KIND_LABEL[v.kind] ?? v.kind}</span>
                <span className="hit-title">{v.title || v.entity_id}</span>
                {v.subtitle && <span className="hit-subtitle">{v.subtitle}</span>}
                <span className="hit-reports">{when(v.created_at)}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function SearchesSection({ items }: { items: SearchHistoryItem[] }) {
  const searches = newestOnly(items, (s) => s.query.toLowerCase());
  return (
    <section aria-labelledby="history-searches" className="history-section">
      <h2 id="history-searches">Searches you used</h2>
      {searches.length === 0 ? (
        <p className="muted">No searches yet. A search is saved when you open one of its results.</p>
      ) : (
        <ul className="history-searches">
          {searches.map((s) => (
            <li key={s.query.toLowerCase()}>
              <Link to={paths.search(s.query)}>{s.query}</Link>{" "}
              <span className="muted">{when(s.created_at)}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
