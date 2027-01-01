/**
 * The draft API contract (front-end handover, section 2). Field names are fixed by the
 * contract; do not rename them. Real data can be long or missing, so fields the handover
 * says may be absent are typed as nullable and the UI must handle both.
 */

export type EntityKind = "device" | "manufacturer" | "product_code";

export const ENTITY_KINDS: readonly EntityKind[] = ["device", "manufacturer", "product_code"];

export function isEntityKind(value: string | undefined | null): value is EntityKind {
  return !!value && (ENTITY_KINDS as readonly string[]).includes(value);
}

// ---------------------------------------------------------------- /api/auth (user accounts)

export interface User {
  username: string;
  full_name: string | null;
  /** From GET /api/auth/me: false for accounts made before recovery codes (they can make one). */
  has_recovery_code?: boolean;
}

/** POST /api/auth/register: the profile and the recovery code, shown to the user once. */
export interface RegisterResponse extends User {
  recovery_code: string;
}

/** POST /api/auth/reset and /api/auth/recovery-code: a new recovery code, shown once. */
export interface RecoveryCodeResponse {
  recovery_code: string;
}

/** POST /api/auth/register (JSON). */
export interface RegisterRequest {
  username: string;
  password: string;
  full_name?: string | null;
}

/** POST /api/auth/login (form fields username, password). */
export interface TokenResponse {
  access_token: string;
  token_type: "bearer";
}

// ---------------------------------------------------------------- /api/history (logged in)

export interface ChatHistoryItem {
  question: string;
  entity: AnswerEntity | null;
  about: string | null;
  /** The answer exactly as it was shown. */
  answer: AnswerResponse;
  /** ISO 8601, UTC. */
  created_at: string;
}

export interface ViewHistoryItem {
  kind: EntityKind;
  entity_id: string;
  title: string | null;
  subtitle: string | null;
  created_at: string;
}

export interface SearchHistoryItem {
  query: string;
  created_at: string;
}

/** GET /api/history: each list newest first. */
export interface HistoryResponse {
  chat: ChatHistoryItem[];
  views: ViewHistoryItem[];
  searches: SearchHistoryItem[];
}

// ---------------------------------------------------------------- /api/watchlist

export interface WatchedItem {
  entity_id: string;
  title: string;
  subtitle?: string | null;
}

/**
 * none = no address; pending = only an address waiting for its confirmation link;
 * active = weekly e-mail on (a change of address may be pending as well).
 */
export type WatchlistStatus = "none" | "pending" | "active";

export interface Watchlist {
  devices: WatchedItem[];
  companies: WatchedItem[];
  /** The confirmed address the weekly e-mail goes to. */
  email: string | null;
  /** A new address waiting for its confirmation link; it replaces `email` once clicked. */
  pending_email: string | null;
  status: WatchlistStatus;
  limits: { devices: number; companies: number };
}

// ---------------------------------------------------------------- GET /api/search

export interface SearchHit {
  /** "<kind>|<entity_id>", unique per hit. */
  id: string;
  kind: EntityKind;
  entity_id: string;
  title: string;
  /** The company, for a device. May be missing. */
  subtitle: string | null;
  reports: number | null;
  deaths: number | null;
  injuries: number | null;
  product_codes: string[] | null;
  /** FDA recalls linked to the result (as on its page); missing from older APIs. */
  recalls?: number | null;
  /** Of those recalls, how many have an FDA enforcement report. */
  enforcement?: number | null;
  /** Of those recalls, how many are still open (FDA status "Open, Classified"); missing from
   * older APIs, null = unknown. */
  open_recalls?: number | null;
}

/** What the hits hold per FDA source, each record counted once (missing from older APIs). */
export interface SearchSummary {
  results: number;
  /** MAUDE reports per kind of hit present; never added across kinds (a company's reports
   * include its devices'). */
  maude: { kind: EntityKind; results: number; reports: number }[];
  /** Distinct recalls linked to any hit, and how many have an enforcement report; null = unknown. */
  recalls: number | null;
  enforcement: number | null;
}

export interface SearchResponse {
  query: string;
  hits: SearchHit[];
  summary?: SearchSummary;
  /** FDA premarket approvals matching the words or the number (missing from older APIs). */
  pma?: PmaHit[];
}

/** One PMA number in the search results: its original approval. */
export interface PmaHit {
  pma_number: string;
  device_name: string | null;
  generic_name: string | null;
  applicant: string | null;
  product_code: string | null;
  decision_code: string | null;
  decision_date: string | null;
  supplements: number;
  latest_supplement_date: string | null;
  /** Devices on this site whose GUDID records cite the PMA. */
  devices: number;
}

// ---------------------------------------------------------------- GET /api/pma/<number>

export interface PmaDecision {
  pma_number: string;
  /** null: the original approval */
  supplement_number: string | null;
  device_name: string | null;
  generic_name: string | null;
  applicant: string | null;
  product_code: string | null;
  advisory_committee: string | null;
  supplement_type: string | null;
  supplement_reason: string | null;
  decision_code: string | null;
  decision_date: string | null;
  date_received: string | null;
  expedited_review: string | null;
}

export interface PmaDevice {
  entity_id: string;
  title: string;
  subtitle: string | null;
  reports: number | null;
  recalls: number | null;
}

export interface PmaRecord {
  pma: PmaHit;
  /** The original first, then supplements newest first. */
  decisions: PmaDecision[];
  decisions_total: number;
  /** Most reports first. */
  devices: PmaDevice[];
  devices_total: number;
}

// ---------------------------------------------------------------- GET /api/entity/<kind>/<id>

/** A page of the site named by its id and title (e.g. a device's company page). */
export interface EntityRef {
  entity_id: string;
  title: string;
}

export interface EntityInfo {
  type: EntityKind;
  id: string;
  /** false: the entry is in the search index but has no data. */
  found: boolean;
  title?: string | null;
  subtitle?: string | null;
  product_codes?: string[] | null;
  /** Devices only: the device's company page, when its company has one. */
  company?: EntityRef | null;
}

export interface Counts {
  total_reports: number;
  /** e.g. {"Malfunction": 29000, "Injury": 888, "Death": 468} */
  by_event_type: Record<string, number>;
  /** year -> event type -> reports, e.g. {"2021": {"Malfunction": 9000}} */
  by_year: Record<string, Record<string, number>>;
}

export interface ProblemTerm {
  term: string;
  reports: number;
}

export interface Problems {
  device: ProblemTerm[];
  patient: ProblemTerm[];
  no_harm_reports: number | null;
}

export interface Recall {
  recall_number: string | null;
  recall_class: string | null;
  record_date: string | null;
  recall_status: string | null;
  product: string | null;
  firm: string | null;
  reason_text: string | null;
  root_cause: string | null;
  action: string | null;
}

export interface Recalls {
  total: number;
  /** Newest first, as sent by the API. */
  shown: Recall[];
}

export interface Source {
  query: string;
  tables: string[];
}

export type PremarketKind = "pma" | "510k" | "hde" | "de_novo" | "other";

/** One premarket submission of a page: a device's from its GUDID records; a product code's or
 * company's PMAs. PMA rows carry the original approval's details. */
export interface PremarketRow {
  matched_by: "udi" | "product_code" | "manufacturer" | string;
  kind: PremarketKind | string;
  submission_number: string;
  /** Devices: the supplements their GUDID records cite. */
  cited_supplements: string[] | null;
  udis: number | null;
  /** PMA rows: false = the number is not in FDA's PMA data. */
  in_fda_data: boolean | null;
  device_name: string | null;
  generic_name: string | null;
  applicant: string | null;
  product_code: string | null;
  advisory_committee: string | null;
  decision_code: string | null;
  decision_date: string | null;
  supplements: number | null;
  latest_supplement_date: string | null;
}

export interface Premarket {
  total: number;
  pma_total: number;
  /** What the rows rest on; show as given. */
  note: string;
  /** PMAs first (newest approval first), then the other kinds. */
  shown: PremarketRow[];
}

export interface EntityResponse {
  entity: EntityInfo;
  counts: Counts;
  /** Show as given, next to the numbers. */
  counts_note: string | null;
  problems: Problems;
  recalls: Recalls;
  /** table -> ISO timestamp of its last update */
  data_as_of: Record<string, string | null>;
  sources: Source[];
  /** The page's count per FDA source (missing from older APIs); with filters, what matches. */
  source_summary?: PageSourceSummary | null;
  /** The "At a glance" box, over all records (missing from older APIs). */
  status?: EntityStatus | null;
  /** Premarket submissions; null = not available for this data yet; missing from older APIs.
   * Filters do not apply to them. */
  premarket?: Premarket | null;
}

/** Where an entry's recalls stand, over all of them (filters do not apply). */
export interface RecallStatus {
  total: number;
  /** FDA status "Open, Classified". */
  open: number;
  completed: number;
  terminated: number;
  /** The most serious class among the open recalls ("Class I" etc.), and their first and latest date. */
  open_class: string | null;
  open_first: string | null;
  open_latest: string | null;
  /** The same over the past recalls (completed or terminated). */
  past_class: string | null;
  past_first: string | null;
  past_latest: string | null;
}

/** The entry's MAUDE reports, before any filter. */
export interface ReportStatus {
  total: number;
  deaths: number;
  injuries: number;
  malfunctions: number;
  first_year: number | null;
  last_year: number | null;
}

/** The page's "At a glance" box. recalls null = the API could not say. */
export interface EntityStatus {
  recalls: RecallStatus | null;
  reports: ReportStatus;
}

export interface PageSourceSummary {
  maude_reports: number;
  recalls: number;
  /** Of those recalls, how many have an FDA enforcement report; null = unknown. */
  enforcement: number | null;
  filtered: boolean;
}

// ---------------------------------------------------------------- POST /api/answer

/** The entity sent with a question (device page, or an "ambiguous" choice). */
export interface AnswerEntity {
  entity_type: EntityKind;
  entity_id: string;
}

/** The API rejects longer questions (api/app.py MAX_QUESTION_CHARS). */
export const MAX_QUESTION_LENGTH = 1000;

/**
 * Short-term memory: the previous turn, sent with a question that has no page entity. The
 * browser keeps it (one turn back, in memory only); the server stores nothing.
 */
export interface AnswerContext {
  /** The previous turn's question (at most MAX_QUESTION_LENGTH). */
  previous_question: string;
  /** The previous answer's status, e.g. "need_device". */
  previous_status: string;
  /** The previous answer's entity, when it had exactly one found entity. */
  entity: AnswerEntity | null;
}

export interface AnswerRequest {
  question: string;
  entity: AnswerEntity | null;
  /** Optional: omitted, the question is answered on its own. */
  context?: AnswerContext;
  /** The entity's title as shown; only kept in a logged-in user's history. */
  about?: string | null;
  /** The question was a suggested one (a click): counted in monitoring. */
  suggested?: boolean;
}

/** A suggested question: as shown, and the entry to send with it (null: none). */
export interface Suggestion {
  text: string;
  entity: AnswerEntity | null;
}

/** What the server used from `context`: the earlier question, or the earlier entity. */
export type ContextUsed = "previous_question" | "entity";

export type AnswerStatus =
  | "answered"
  | "refused"
  | "help"
  | "scope"
  | "unclear"
  | "need_device"
  | "not_found"
  | "ambiguous"
  | "budget"
  | "error"
  | "glossary"
  | "ranking"
  | "ranking_scope"
  | "recall_list"
  | "pma"
  | "premarket_number";

export type SectionKind =
  | "medical_refusal"
  | "help"
  | "scope"
  | "unclear"
  | "need_device"
  | "not_found"
  | "ambiguous"
  | "note"
  | "headline"
  | "identity"
  | "counts"
  | "problems"
  | "recalls"
  | "narratives"
  | "budget"
  | "error"
  | "footer"
  | "glossary"
  | "ranking"
  | "compare"
  | "premarket"
  | "pma"
  | "premarket_number";

export interface AnswerSection {
  /** One of SectionKind; typed as string so an unknown new kind still renders. */
  kind: SectionKind | (string & {});
  /** Markdown subset: **bold**, *italic*, "- " list lines. Render with SafeText. */
  text: string;
  entity?: string | null;
  /** kind "compare": the side-by-side data; without it the text is shown. */
  table?: CompareTable | null;
  /** kind "compare": the heading, the "X has more ... than Y" lines and the notes (SafeText). */
  title?: string;
  differences?: string[];
  notes?: string;
}

/** A comparison: entries as columns, facts as rows (answer/compare.py). */
export interface CompareTable {
  columns: { type: EntityKind | (string & {}); id: string; title: string; subtitle?: string | null }[];
  rows: { key: string; label: string; values: (number | string | null)[] }[];
}

/** One row of a ranking answer, as shown (answer/rankings.py). */
export interface RankingRow {
  /** device | manufacturer | product_code: a page; year: a recall finder year; company: no page. */
  kind: EntityKind | "year" | "company" | (string & {});
  entity_id: string | null;
  title: string;
  subtitle: string | null;
  value: number;
  /** "death reports" or "death report", as the value needs. */
  unit: string;
}

/** A ranking answer's data: its rows and, for a recall ranking, the recall finder's filters. */
export interface RankingData {
  target: string;
  metric: "reports" | "deaths" | "injuries" | "malfunctions" | "recalls" | (string & {});
  heading: string | null;
  /** The finder's URL parameters that show exactly the counted recalls; null when none can. */
  finder: Record<string, string | number> | null;
  rows: RankingRow[];
}

export interface SearchMatch {
  type: EntityKind;
  id: string;
  title: string;
  score?: number | null;
}

export interface AnswerSearch {
  status: "resolved" | "several" | "ambiguous" | "none" | (string & {});
  phrase?: string | null;
  matches: SearchMatch[];
}

export interface AnswerEntitySummary {
  type: EntityKind;
  id: string;
  title?: string | null;
  found: boolean;
  total_reports?: number | null;
}

export interface AnswerResponse {
  status: AnswerStatus | (string & {});
  /** The whole answer as text. The UI renders `sections`, in order. */
  text: string;
  sections: AnswerSection[];
  search?: AnswerSearch | null;
  entities?: AnswerEntitySummary[] | null;
  /** Set when the answer used the previous turn (short-term memory). */
  context_used?: ContextUsed | null;
  /** Set for status "ranking": the rows, to show them as links. */
  ranking?: RankingData | null;
  /** Up to three next questions, each checked by the API before it was offered. */
  suggestions?: Suggestion[] | null;
  /** Set for status "recall_list": the recall finder's filters, or the one device counted. */
  recall_list?: RecallListData | null;
  /** Set for status "pma" (a PMA number looked up): the PMA, to link its page. */
  pma?: AnswerPma | null;
}

/** The PMA a "What is P970003?" answer is about. */
export interface AnswerPma {
  pma_number: string;
  device_name?: string | null;
}

/** A recall count's data (answer/recall_lists.py): where its recalls can be seen. */
export interface RecallListData {
  total: number;
  /** The finder's URL parameters that show exactly these recalls; null when none can. */
  finder: Record<string, string | number> | null;
  /** The one device whose page recalls were counted, or null. */
  device: { entity_id: string; title: string } | null;
}

/** An "ambiguous" choice becomes the entity of the re-sent question (handover §5). */
export function matchToEntity(match: SearchMatch): AnswerEntity {
  return { entity_type: match.type, entity_id: match.id };
}
