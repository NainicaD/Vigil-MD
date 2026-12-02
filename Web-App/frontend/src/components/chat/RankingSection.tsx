import { Link } from "react-router-dom";
import type { RankingData } from "../../api/types";
import { finderPath, rankingRowPath } from "../../lib/answerLinks";
import { formatNumber } from "../../lib/format";
import { SafeText } from "../SafeText";

/**
 * A ranking answer: its heading, the rows in order (each a link to its page where it has one) and,
 * for a recall ranking the recall finder can show exactly, a link to the finder with the same
 * filters. Row names are shown as text, never parsed as markup.
 */
export function RankingSection({ ranking, onNavigate }: { ranking: RankingData; onNavigate?: () => void }) {
  return (
    <div className="section section-ranking">
      {ranking.heading && <SafeText text={ranking.heading} />}
      <ol className="ranking-list">
        {ranking.rows.map((row, i) => {
          const to = rankingRowPath(row, ranking);
          const body = (
            <>
              <span className="ranking-name">
                <span className="ranking-title">{row.title}</span>
                {row.subtitle && <span className="ranking-sub">{row.subtitle}</span>}
              </span>
              <span className="ranking-value">
                {formatNumber(row.value)} {row.unit}
              </span>
            </>
          );
          return (
            <li key={`${row.kind}|${row.entity_id ?? i}`}>
              {to ? (
                <Link className="ranking-row" to={to} onClick={onNavigate}>
                  {body}
                </Link>
              ) : (
                <div className="ranking-row">{body}</div>
              )}
            </li>
          );
        })}
      </ol>
      {ranking.metric === "recalls" && ranking.finder && (
        <p className="reply-extra">
          <Link className="btn secondary small" to={finderPath(ranking.finder)} onClick={onNavigate}>
            Open these recalls in the recall finder
          </Link>
        </p>
      )}
    </div>
  );
}
