import type { Suggestion } from "../../api/types";

/**
 * Suggested questions as buttons: a click sends that question (with its entry, if it has one).
 * Plain text in buttons, never markup. Disabled while an answer is awaited.
 */
export function SuggestionButtons({
  suggestions,
  onPick,
  busy,
  label,
}: {
  suggestions: Suggestion[];
  onPick: (s: Suggestion) => void;
  busy: boolean;
  label: string;
}) {
  if (suggestions.length === 0) return null;
  return (
    <div className="suggestions" role="group" aria-label={label}>
      {suggestions.map((s) => (
        <button
          key={`${s.text}|${s.entity?.entity_id ?? ""}`}
          type="button"
          className="suggestion"
          onClick={() => onPick(s)}
          disabled={busy}
        >
          {s.text}
        </button>
      ))}
    </div>
  );
}
