import { ENTITY_KINDS, type EntityKind, type RankingData, type RankingRow } from "../api/types";
import { paths } from "../routes";

/** The recall finder's parameters, in its own order (api/export.ts FILTER_KEYS "recalls"). */
const FINDER_KEYS = ["category", "class", "year_from", "year_to", "manufacturer", "product_code"] as const;

function isEntityKind(kind: string): kind is EntityKind {
  return (ENTITY_KINDS as readonly string[]).includes(kind);
}

/** The recall finder with these filters: only the finder's own parameters, values as given. */
export function finderPath(filters: Record<string, string | number | null | undefined>): string {
  const params = new URLSearchParams();
  for (const key of FINDER_KEYS) {
    const value = filters[key];
    if (value !== undefined && value !== null && String(value).trim() !== "") params.set(key, String(value));
  }
  const query = params.toString();
  return query ? `${paths.recalls()}?${query}` : paths.recalls();
}

/**
 * Where a ranking row leads, built from its kind and id only (never from answer text):
 * a device, company or product code page; for a recall ranking, a year or a recall firm opens
 * the recall finder with the ranking's filters. null: no page (companies counted by their
 * devices, or a recall ranking the finder cannot show exactly).
 */
export function rankingRowPath(row: RankingRow, ranking: RankingData): string | null {
  const id = row.entity_id;
  if (!id) return null;
  if (ranking.metric === "recalls" && (row.kind === "year" || row.kind === "manufacturer")) {
    if (!ranking.finder) return null;
    if (row.kind === "year") {
      return /^\d{4}$/.test(id) ? finderPath({ ...ranking.finder, year_from: id, year_to: id }) : null;
    }
    return finderPath({ ...ranking.finder, manufacturer: id });
  }
  return isEntityKind(row.kind) ? paths.device(row.kind, id) : null;
}
