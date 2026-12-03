import { useContext, useEffect, useState, type KeyboardEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import { useMaybeAuth } from "../auth/authStore";
import { SearchResults } from "../components/SearchResults";
import { SourceSummary } from "../components/SourceSummary";
import { RECORDS_PER_RESULT } from "../api/export";
import { DownloadButtons } from "../components/export/DownloadButtons";
import { Icon, type IconName } from "../components/icons";
import { ChatContext } from "../chat/chatStore";
import { paths } from "../routes";
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import { useRecentSearches } from "../hooks/useRecentSearches";
import { MIN_QUERY_LENGTH, useSearch } from "../hooks/useSearch";

/** Search 300 ms after typing stops (handover §3). */
export const SEARCH_DEBOUNCE_MS = 300;

export function SearchPage() {
  const [params, setParams] = useSearchParams();
  const [text, setText] = useState(() => params.get("q") ?? "");
  const query = useDebouncedValue(text, SEARCH_DEBOUNCE_MS);
  const state = useSearch(query);
  const auth = useMaybeAuth();
  const recent = useRecentSearches(auth?.user ? auth.token : null);

  // The recent-searches dropdown: open while the box is focused and empty, until Escape.
  const [focused, setFocused] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const [active, setActive] = useState(-1);
  const showRecent = focused && !dismissed && text.trim() === "" && recent.queries.length > 0;

  /** A logged-in user opened a result: save the search to their history (best effort). */
  const rememberSearch = () => {
    const q = query.trim();
    if (!auth?.user || q.length < MIN_QUERY_LENGTH) return;
    api.recordSearch(q).catch(() => undefined);
    recent.add(q);
  };

  const chooseRecent = (q: string) => {
    setText(q);
    setActive(-1);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    const n = recent.queries.length;
    if (e.key === "Escape" && showRecent) {
      e.preventDefault(); // also keeps the browser from clearing the box
      setDismissed(true);
      setActive(-1);
    } else if (e.key === "ArrowDown" && text.trim() === "" && n > 0) {
      e.preventDefault();
      if (!showRecent) setDismissed(false);
      setActive((i) => (showRecent ? (i + 1) % n : 0));
    } else if (e.key === "ArrowUp" && showRecent) {
      e.preventDefault();
      setActive((i) => (i <= 0 ? n - 1 : i - 1));
    } else if (e.key === "Enter" && showRecent && active >= 0) {
      e.preventDefault();
      const q = recent.queries[active];
      if (q) chooseRecent(q);
    }
  };

  // Keep the search in the address, so "back" from a device page shows the same results.
  useEffect(() => {
    const q = query.trim();
    if ((params.get("q") ?? "") !== q) setParams(q ? { q } : {}, { replace: true });
  }, [query, params, setParams]);

  const tooShort = text.trim().length > 0 && text.trim().length < MIN_QUERY_LENGTH;

  return (
    <div className="page search-page">
      <section className="hero">
        <p className="hero-date">
          <Icon name="calendar" size={14} />
          {TODAY.format(new Date())}
        </p>
        <h1>Search FDA device reports and recalls</h1>
        <p className="lead">Find a device, a company or a 3-letter FDA product code, then open its page.</p>

      <form className="search-form" role="search" onSubmit={(e) => e.preventDefault()}>
        <label htmlFor="search-input" className="label">
          Device, company or product code
        </label>
        <input
          id="search-input"
          className="search-input"
          type="search"
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setDismissed(false);
            setActive(-1);
          }}
          onFocus={() => {
            setFocused(true);
            setDismissed(false);
          }}
          onBlur={() => {
            setFocused(false);
            setActive(-1);
          }}
          onKeyDown={onKeyDown}
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={showRecent}
          aria-controls={showRecent ? "recent-searches" : undefined}
          aria-activedescendant={showRecent && active >= 0 ? `recent-search-${active}` : undefined}
          placeholder="e.g. a brand name, a company or a product code"
          autoComplete="off"
          spellCheck={false}
          maxLength={200}
          autoFocus
        />
        {showRecent && (
          <div className="recent-searches">
            <p className="recent-searches-title" id="recent-searches-title">
              Recent searches
            </p>
            <ul id="recent-searches" role="listbox" aria-labelledby="recent-searches-title">
              {recent.queries.map((q, i) => (
                <li
                  key={q.toLowerCase()}
                  id={`recent-search-${i}`}
                  role="option"
                  aria-selected={i === active}
                  className={i === active ? "recent-search active" : "recent-search"}
                  // mousedown would blur the box and close the list before the click lands
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => chooseRecent(q)}
                >
                  {q}
                </li>
              ))}
            </ul>
          </div>
        )}
      </form>
      </section>

      {text.trim() === "" && <QuickActions loggedIn={!!auth?.user} />}

      <div className="search-state" aria-live="polite">
        {tooShort && <p className="hint">Type at least {MIN_QUERY_LENGTH} characters.</p>}
        {state.status === "loading" && <p className="hint">Searching…</p>}
        {state.status === "error" && <p className="notice">{state.message}</p>}
      </div>
      {state.status === "done" && state.hits.length > 0 && state.summary && <SourceSummary summary={state.summary} />}
      {state.status === "done" && <SearchResults hits={state.hits} onOpen={rememberSearch} />}
      {state.status === "done" && state.hits.length > 0 && (
        <section className="card downloads-card" aria-label="Download these results">
          <DownloadButtons target={{ kind: "search", q: query.trim() }} noun="results" title="This list of results" />
          <DownloadButtons
            target={{ kind: "records", q: query.trim() }}
            noun="results"
            title="All records of these results"
            description={`MAUDE reports, recalls and enforcement records, by source: the newest ${RECORDS_PER_RESULT} of each for the ${state.hits.length} results shown (MAUDE reports for devices only).`}
          />
        </section>
      )}
    </div>
  );
}

const TODAY = new Intl.DateTimeFormat("en-US", { weekday: "long", month: "long", day: "numeric" });

/** Below an empty search box: where else to start (UI audit §5.3). */
function QuickActions({ loggedIn }: { loggedIn: boolean }) {
  // Optional: the page also renders without the assistant (e.g. in tests); then no "Ask" card.
  const chat = useContext(ChatContext);
  return (
    <section className="quick" aria-labelledby="quick-heading">
      <h2 id="quick-heading" className="section-title">
        Other ways to start
      </h2>
      <div className="quick-grid">
        <QuickLink to={paths.recalls()} icon="recall" tone="t1" title="Browse recalls" text="Every FDA device recall, with filters and downloads." />
        {chat && (
          <button type="button" className="quick-card" onClick={() => chat.setOpen(true)}>
            <span className="tile-icon t2">
              <Icon name="chat" />
            </span>
            <span className="quick-title">Ask a question</span>
            <span className="quick-text">For example: how many reports does a device have?</span>
          </button>
        )}
        {loggedIn && (
          <QuickLink to={paths.history()} icon="history" tone="t3" title="Your questions and pages" text="Everything you asked or opened while logged in." />
        )}
        {loggedIn && (
          <QuickLink to={paths.watchlist()} icon="watch" tone="t4" title="Your watched devices" text="E-mails when a watched device gets new reports or recalls." />
        )}
      </div>
    </section>
  );
}

function QuickLink({ to, icon, tone, title, text }: { to: string; icon: IconName; tone: string; title: string; text: string }) {
  return (
    <Link to={to} className="quick-card">
      <span className={`tile-icon ${tone}`}>
        <Icon name={icon} />
      </span>
      <span className="quick-title">{title}</span>
      <span className="quick-text">{text}</span>
    </Link>
  );
}
