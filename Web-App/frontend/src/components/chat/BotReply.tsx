import { Link } from "react-router-dom";
import type { AnswerResponse, AnswerSection, SearchMatch, Suggestion } from "../../api/types";
import type { Turn } from "../../chat/chatStore";
import { sectionsToShow } from "../../lib/answer";
import { finderPath } from "../../lib/answerLinks";
import { paths } from "../../routes";
import { SafeText } from "../SafeText";
import { CompareSection } from "./CompareSection";
import { RankingSection } from "./RankingSection";
import { SuggestionButtons } from "./SuggestionButtons";

export const LOOKING_UP_MESSAGE = "Looking this up…";

interface Props {
  turn: Turn;
  /** Another answer is awaited: buttons that send are disabled. */
  busy: boolean;
  onChoose: (match: SearchMatch) => void;
  onRetry: () => void;
  /** Called when "Search the device list" is used (e.g. to close the panel on a phone). */
  onNavigate?: () => void;
  /** The newest reply only: its suggested next questions, sent with this. */
  onSuggest?: (suggestion: Suggestion) => void;
}

/**
 * One reply, shown according to its status (handover §5). The bot's sections are shown as
 * given and in the order received; this component only adds the buttons and links the
 * status table asks for.
 */
export function BotReply({ turn, busy, onChoose, onRetry, onNavigate, onSuggest }: Props) {
  if (turn.state === "pending") {
    return (
      <div className="reply reply-pending" role="status">
        {LOOKING_UP_MESSAGE}
      </div>
    );
  }

  if (turn.state === "failed") {
    return (
      <div className="reply" role="alert">
        <p>{turn.message}</p>
        <RetryButton busy={busy} onRetry={onRetry} />
      </div>
    );
  }

  const r = turn.response;
  return (
    <div className="reply" data-status={r.status}>
      {sectionsToShow(r).map((s, i) => (
        <Section key={i} section={s} response={r} onNavigate={onNavigate} />
      ))}

      {r.status === "ambiguous" && (
        <ChoiceButtons matches={r.search?.matches ?? []} busy={busy} onChoose={onChoose} />
      )}
      {r.status === "not_found" && (
        <p className="reply-extra">
          <Link to={paths.search()} onClick={onNavigate}>
            Search the device list
          </Link>
        </p>
      )}
      {r.status === "error" && <RetryButton busy={busy} onRetry={onRetry} />}
      {r.status === "recall_list" && r.recall_list && r.recall_list.total > 0 && (
        <p className="reply-extra">
          {r.recall_list.finder ? (
            <Link className="btn secondary small" to={finderPath(r.recall_list.finder)} onClick={onNavigate}>
              Open these recalls in the recall finder
            </Link>
          ) : r.recall_list.device ? (
            <Link className="btn secondary small" to={paths.device("device", r.recall_list.device.entity_id)} onClick={onNavigate}>
              Open the device page
            </Link>
          ) : null}
        </p>
      )}
      {r.status === "pma" && r.pma && (
        <p className="reply-extra">
          <Link className="btn secondary small" to={paths.pma(r.pma.pma_number)} onClick={onNavigate}>
            Open the PMA page
          </Link>
        </p>
      )}
      {onSuggest && r.suggestions && r.suggestions.length > 0 && (
        <SuggestionButtons
          suggestions={r.suggestions}
          onPick={onSuggest}
          busy={busy}
          label="Suggested next questions"
        />
      )}
    </div>
  );
}

function Section({
  section,
  response,
  onNavigate,
}: {
  section: AnswerSection;
  response: AnswerResponse;
  onNavigate?: () => void;
}) {
  // A ranking or a comparison with its data: links and a table. Without the data (an older
  // answer, history), the text below, as before.
  if (section.kind === "ranking" && response.ranking && response.ranking.rows.length > 0) {
    return <RankingSection ranking={response.ranking} onNavigate={onNavigate} />;
  }
  if (section.kind === "compare" && section.table && section.table.columns.length > 0) {
    return <CompareSection section={section} table={section.table} onNavigate={onNavigate} />;
  }
  if (section.kind === "medical_refusal") {
    // Fixed text, shown first and unchanged; a calm note, not an error (handover §4).
    return <SafeText className="section refusal-note" text={section.text} />;
  }
  return <SafeText className={`section section-${section.kind}`} text={section.text} />;
}

function ChoiceButtons({
  matches,
  busy,
  onChoose,
}: {
  matches: SearchMatch[];
  busy: boolean;
  onChoose: (match: SearchMatch) => void;
}) {
  if (matches.length === 0) return null;
  return (
    <div className="choices" role="group" aria-label="Choose the one you mean">
      {matches.map((m) => (
        <button key={`${m.type}|${m.id}`} type="button" className="choice" disabled={busy} onClick={() => onChoose(m)}>
          {m.title}
        </button>
      ))}
    </div>
  );
}

function RetryButton({ busy, onRetry }: { busy: boolean; onRetry: () => void }) {
  return (
    <button type="button" className="btn secondary" disabled={busy} onClick={onRetry}>
      Try again
    </button>
  );
}
