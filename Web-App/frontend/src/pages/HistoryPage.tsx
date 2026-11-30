import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../api/client";
import { failureMessage, isAbortError } from "../api/errors";
import type { ChatHistoryItem, HistoryResponse, SearchHistoryItem, ViewHistoryItem } from "../api/types";
import { useAuth } from "../auth/authStore";
import { useChat } from "../chat/chatStore";
import { BotReply } from "../components/chat/BotReply";
import { KIND_LABEL } from "../lib/format";
import { paths, type ReturnState } from "../routes";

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
      <p className="lead">
        What you did while logged in: your questions with the answers you got, the device pages you opened and the
        searches you used. Only you can see it.
      </p>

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
    </div>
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
