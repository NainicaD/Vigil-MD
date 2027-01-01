import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type PointerEvent } from "react";
import { api } from "../../api/client";
import { MAX_QUESTION_LENGTH, type Suggestion } from "../../api/types";
import { contextAbout, useChat } from "../../chat/chatStore";
import { BotReply } from "./BotReply";
import { SuggestionButtons } from "./SuggestionButtons";
import { WatchOffer } from "./WatchOffer";

export const CHAT_TOGGLE_ID = "chat-toggle";

/** Panel widths in pixels: the normal one, and the narrowest a drag can make it. */
export const CHAT_NORMAL_WIDTH = 420;
export const CHAT_MIN_WIDTH = 320;
/** How much one arrow key press on the resize handle changes the width. */
const KEY_STEP = 40;
/** Room kept for the sidebar and the page beside the panel. */
const SIDEBAR_WIDTH = 248;
const MIN_PAGE_WIDTH = 360;

function halfWidth(): number {
  return Math.max(CHAT_NORMAL_WIDTH, window.innerWidth / 2);
}

function maxWidth(): number {
  return Math.max(CHAT_NORMAL_WIDTH, Math.min(window.innerWidth * 0.7, window.innerWidth - SIDEBAR_WIDTH - MIN_PAGE_WIDTH));
}

function clampWidth(width: number): number {
  return Math.round(Math.min(maxWidth(), Math.max(CHAT_MIN_WIDTH, width)));
}

/**
 * The assistant panel, available on every page (handover §3). On a device page the
 * question is sent with that device as `entity`; elsewhere `entity: null`.
 * Side panel on wide screens: normal width, half the screen with the tab on its left edge, or
 * any width in between by dragging that edge (or arrow keys on it). Full screen on phones,
 * where the × closes it; elsewhere the top bar's button and Esc do. Esc closes it everywhere.
 */
export function ChatPanel() {
  const chat = useChat();
  const { turns, pending, pageEntity, setOpen, wide, setWide, width, setWidth } = chat;
  const panelRef = useRef<HTMLElement>(null);
  const [text, setText] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const [starters, setStarters] = useState<Suggestion[]>([]);

  // Starter questions for an empty chat (about the page's entry on a device page). Without
  // them (an error, an older API) the panel shows its usual text only.
  const empty = turns.length === 0;
  const pageKind = pageEntity?.entity?.entity_type ?? null;
  const pageId = pageEntity?.entity?.entity_id ?? null;
  useEffect(() => {
    if (!empty) return;
    const controller = new AbortController();
    const entity = pageKind && pageId ? { entity_type: pageKind, entity_id: pageId } : null;
    api
      .suggestions(entity, { signal: controller.signal })
      .then((r) => setStarters(Array.isArray(r?.suggestions) ? r.suggestions : []))
      .catch(() => setStarters([]));
    return () => controller.abort();
  }, [empty, pageKind, pageId]);

  // Focus the input when the panel opens; give focus back to the toggle when it closes.
  useEffect(() => {
    inputRef.current?.focus();
    return () => document.getElementById(CHAT_TOGGLE_ID)?.focus();
  }, []);

  // Keep the newest reply in view.
  useEffect(() => {
    endRef.current?.scrollIntoView?.({ block: "end" });
  }, [turns]);

  // "need_device": put the focus back in the input (handover §5).
  const last = turns[turns.length - 1];
  const lastNeedsDevice = last?.state === "done" && last.response.status === "need_device";
  useEffect(() => {
    if (lastNeedsDevice) inputRef.current?.focus();
  }, [lastNeedsDevice, last?.id]);

  function submit(e?: FormEvent) {
    e?.preventDefault();
    if (pending || !text.trim()) return;
    chat.send(text, pageEntity?.entity ?? null, pageEntity?.title ?? null);
    setText("");
  }

  function onKeyDown(e: KeyboardEvent<HTMLElement>) {
    if (e.key === "Escape") {
      e.stopPropagation();
      setOpen(false);
    }
  }

  function onInputKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    // Enter sends; Shift+Enter adds a new line.
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      submit();
    }
  }

  // The width now: one the visitor dragged to, or the tab's normal / half-screen width.
  const current = width ?? (wide ? halfWidth() : CHAT_NORMAL_WIDTH);
  const isHalf = width === null ? wide : width >= halfWidth() - 1;

  /** The tab: half the screen, or back to normal (a dragged width counts as normal below half). */
  function toggleHalf() {
    setWidth(null);
    setWide(!isHalf);
  }

  function onResizeStart(e: PointerEvent<HTMLDivElement>) {
    if (e.button !== 0) return;
    e.preventDefault();
    const handle = e.currentTarget;
    const startX = e.clientX;
    const startWidth = panelRef.current?.getBoundingClientRect().width || current;
    handle.setPointerCapture?.(e.pointerId);
    document.body.classList.add("chat-resizing");
    // The panel is on the right: dragging left makes it wider.
    const move = (ev: globalThis.PointerEvent) => setWidth(clampWidth(startWidth + startX - ev.clientX));
    const stop = () => {
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", stop);
      handle.removeEventListener("pointercancel", stop);
      document.body.classList.remove("chat-resizing");
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", stop);
    handle.addEventListener("pointercancel", stop);
  }

  function onResizeKey(e: KeyboardEvent<HTMLDivElement>) {
    const next =
      e.key === "ArrowLeft" ? current + KEY_STEP
      : e.key === "ArrowRight" ? current - KEY_STEP
      : e.key === "Home" ? CHAT_MIN_WIDTH
      : e.key === "End" ? maxWidth()
      : null;
    if (next === null) return;
    e.preventDefault();
    setWidth(clampWidth(next));
  }

  const closeOnPhone = () => {
    if (window.matchMedia?.("(max-width: 720px)").matches) setOpen(false);
  };

  return (
    <aside
      id="chat-panel"
      ref={panelRef}
      className={wide && width === null ? "chat-panel chat-panel-wide" : "chat-panel"}
      style={width === null ? undefined : { width }}
      aria-labelledby="chat-title"
      onKeyDown={onKeyDown}
    >
      {/* The panel's left edge: drag it (or use the arrow keys on it) to any width. */}
      <div
        className="chat-resize"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize the assistant"
        aria-valuemin={CHAT_MIN_WIDTH}
        aria-valuemax={Math.round(maxWidth())}
        aria-valuenow={Math.round(current)}
        tabIndex={0}
        title="Drag to resize. Arrow keys work too."
        onPointerDown={onResizeStart}
        onKeyDown={onResizeKey}
      />
      {/* A tab on that edge: one click for half the screen, and back to normal. */}
      <button
        type="button"
        className="chat-edge"
        onClick={toggleHalf}
        aria-pressed={isHalf}
        aria-label={isHalf ? "Make the assistant narrow" : "Make the assistant half the screen"}
        title={isHalf ? "Make the assistant narrow" : "Make the assistant half the screen"}
      >
        <span aria-hidden="true">{isHalf ? "›" : "‹"}</span>
      </button>
      <div className="chat-head">
        <h2 id="chat-title">Assistant</h2>
        <div className="chat-head-actions">
          {turns.length > 0 && (
            <button type="button" className="btn secondary small" onClick={chat.clear} disabled={pending}>
              Clear
            </button>
          )}
          {/* Phones only (CSS): there the panel covers the top bar's "Close assistant". */}
          <button type="button" className="icon-btn chat-close" onClick={() => setOpen(false)} aria-label="Close the assistant">
            ×
          </button>
        </div>
      </div>

      <p className="chat-context">
        {pageEntity ? (
          <>
            Questions here are about <strong>{pageEntity.title}</strong>.
          </>
        ) : (
          "Ask about a device, a company or an FDA product code."
        )}
      </p>

      <WatchOffer onNavigate={closeOnPhone} />

      <div className="chat-log" aria-live="polite" aria-relevant="additions">
        {turns.length === 0 && (
          <>
            <p className="chat-empty">
              The assistant reports what FDA adverse-event reports and recalls say. It does not give medical advice.
            </p>
            {starters.length > 0 && (
              <>
                <p className="chat-starters-title">You can ask, for example:</p>
                <SuggestionButtons
                  suggestions={starters}
                  onPick={chat.suggest}
                  busy={pending}
                  label="Example questions"
                />
              </>
            )}
          </>
        )}
        {turns.map((turn) => {
          const about = turn.about ?? contextAbout(turn);
          return (
            <div key={turn.id} className="turn">
              <div className="question">
                {about && <span className="question-about">About: {about}</span>}
                <span className="question-text">{turn.question}</span>
              </div>
              <BotReply
                turn={turn}
                busy={pending}
                onChoose={(m) => chat.choose(turn, m)}
                onRetry={() => chat.retry(turn)}
                onNavigate={closeOnPhone}
                onSuggest={turn.id === turns[turns.length - 1]?.id ? chat.suggest : undefined}
              />
            </div>
          );
        })}
        <div ref={endRef} />
      </div>

      <form className="chat-form" onSubmit={submit}>
        <label htmlFor="chat-input" className="visually-hidden">
          Your question
        </label>
        <textarea
          id="chat-input"
          ref={inputRef}
          className="chat-input"
          rows={2}
          value={text}
          maxLength={MAX_QUESTION_LENGTH}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onInputKeyDown}
          placeholder={pageEntity ? `Ask about ${pageEntity.title}` : "Ask a question"}
        />
        <button type="submit" className="btn" disabled={pending || !text.trim()}>
          {pending ? "Wait…" : "Ask"}
        </button>
      </form>
    </aside>
  );
}
