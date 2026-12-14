/**
 * Names and FDA links for premarket submissions (PMA, 510(k), HDE, De Novo).
 *
 * Decision codes: only the meanings FDA documents (openFDA devicepma.yaml) are spelled out;
 * any other code (e.g. OK30, APCB) is shown as FDA wrote it.
 */
const FDA = "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs";

export const PREMARKET_KIND_LABEL: Record<string, string> = {
  pma: "PMA",
  "510k": "510(k)",
  hde: "HDE",
  de_novo: "De Novo",
  other: "Other",
};

/** What each kind means, in a few words. */
export const PREMARKET_KIND_MEANING: Record<string, string> = {
  pma: "Premarket approval",
  "510k": "Premarket notification (clearance)",
  hde: "Humanitarian device exemption",
  de_novo: "De Novo classification",
  other: "Other submission",
};

const DECISIONS: Record<string, string> = {
  APPR: "Approved",
  WTDR: "Withdrawn",
  DENY: "Denied",
  LE30: "30-day notice accepted",
  GT30: "No decision in 30 days",
  APRL: "Reclassified after approval",
  APWD: "Withdrawn after approval",
  APCV: "Converted after approval",
};

/** "Approved (APPR)"; an undocumented code as it is ("OK30"); "" for none. */
export function decisionLabel(code: string | null | undefined): string {
  if (!code) return "";
  const name = DECISIONS[code];
  return name ? `${name} (${code})` : code;
}

/** The FDA database page of a submission; null for kinds FDA has no page pattern for here. */
export function fdaUrl(kind: string, number: string, supplement?: string | null): string | null {
  const id = encodeURIComponent(number + (supplement ?? ""));
  switch (kind) {
    case "pma":
      return `${FDA}/cfpma/pma.cfm?id=${id}`;
    case "510k":
      return `${FDA}/cfpmn/pmn.cfm?ID=${id}`;
    case "de_novo":
      return `${FDA}/cfpmn/denovo.cfm?ID=${id}`;
    case "hde":
      return `${FDA}/cfhde/hde.cfm?id=${id}`;
    default:
      return null;
  }
}
