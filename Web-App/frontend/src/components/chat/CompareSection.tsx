import { Link } from "react-router-dom";
import { ENTITY_KINDS, type AnswerSection, type CompareTable, type EntityKind } from "../../api/types";
import { formatNumber } from "../../lib/format";
import { paths } from "../../routes";
import { SafeText } from "../SafeText";

function isEntityKind(kind: string): kind is EntityKind {
  return (ENTITY_KINDS as readonly string[]).includes(kind);
}

/**
 * A comparison: one table (entries as columns, each heading a link to its page), then the
 * "X has more ... than Y" lines and the notes. The table scrolls sideways inside its box on a
 * narrow screen; the row labels stay in view.
 */
export function CompareSection({
  section,
  table,
  onNavigate,
}: {
  section: AnswerSection;
  table: CompareTable;
  onNavigate?: () => void;
}) {
  return (
    <div className="section section-compare">
      {section.title && <SafeText text={section.title} />}
      <div className="table-scroll compare-table">
        <table>
          <thead>
            <tr>
              <th scope="col">
                <span className="visually-hidden">Fact</span>
              </th>
              {table.columns.map((c) => (
                <th scope="col" key={`${c.type}|${c.id}`}>
                  {isEntityKind(c.type) ? (
                    <Link to={paths.device(c.type, c.id)} onClick={onNavigate}>
                      {c.title}
                    </Link>
                  ) : (
                    c.title
                  )}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {table.rows.map((r) => (
              <tr key={r.key}>
                <th scope="row">{r.label}</th>
                {r.values.map((v, i) => (
                  <td key={i} className={typeof v === "number" ? "num" : "text"}>
                    {typeof v === "number" ? formatNumber(v) : (v ?? "–")}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {section.differences && section.differences.length > 0 && (
        <SafeText className="compare-differences" text={section.differences.join("\n\n")} />
      )}
      {section.notes && <SafeText className="compare-notes muted" text={section.notes} />}
    </div>
  );
}
