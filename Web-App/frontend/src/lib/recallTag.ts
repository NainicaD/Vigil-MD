import type { SearchHit } from "../api/types";
import { formatNumber } from "./format";

/** The answer to "was it recalled?" on a result, in words: "Recall still going on", "Past recalls
 * only" or "No recalls found". Neutral style like the other labels (handover §4); nothing when
 * the API does not say (an older API). */
export function recallTagText(hit: SearchHit): string | null {
  if (typeof hit.open_recalls !== "number" || typeof hit.recalls !== "number") return null;
  if (hit.open_recalls > 0) return hit.open_recalls === 1 ? "Recall still going on" : `${formatNumber(hit.open_recalls)} recalls still going on`;
  return hit.recalls > 0 ? "Past recalls only" : "No recalls found";
}
