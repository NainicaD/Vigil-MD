"""Device search, shared by the website's search box and the chatbot.

    index = DeviceIndex.open("vigil_md_dev")
    index.search("dreamstaton")            # ranked hits: devices, companies, product codes
    index.resolve("how many deaths for the dreamstaton?")
    # Resolution(status="resolved" | "several" | "ambiguous" | "none", matches=[...])
    index.query_key(hit)                   # {"entity_type", "entity_id"} for the query layer

Ranking: how well the user's words match the entry (typos allowed: difflib similarity,
prefixes of 4+ letters), then the number of reports. Words in a device's name and model
numbers count fully; its company name counts a little less, so "medtronic" ranks the
company first and "philips dreamstation" still finds the DreamStation.
"""
from __future__ import annotations

import collections
import copy
import functools
import itertools
import json
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .paths import index_path
from .normalize import PMA_NUMBER, norm, phrase_score, trigrams, word_similarity, words

MIN_SCORE = 0.75           # below this a hit is not shown
RESOLVE_SCORE = 0.85       # the top hit must reach this to be taken without asking
SUGGEST_SCORE = 0.80       # below this the closest matches are not offered as choices: "not found"
OTHER_WORD_WEIGHT = 0.9    # a match on a device's company counts this much
DOMINANT_RATIO = 3         # equal matches in one family: the top is taken at 3x the next one's reports
CROSS_COMPANY_RATIO = 20   # equal matches from different companies: only at 20x ("breast implants" asks)
KIND_ORDER = {"device": 0, "manufacturer": 1, "product_code": 2}

# Words in a question that are about what to fetch, not which device
STOPWORDS = set("""
a about after all also an and any are as at be been being by can compare compared
count counts deaths death describe did do does died ever events for from get give had
has have how i in injuries injury injured is it its last list made make makes
malfunction malfunctions manufacturer many me most my number of on or past people
please problem problems recall recalled recalls report reported reports show since so
summarize summary tell than that the there these this those to top total versus vs was
were what when which who why with year years you your company firm patients patient
happened happen issues issue common main more any reason reasons class device devices
fda maude goes go going went wrong work works working known about udi code product
safe safety unsafe dangerous risky good bad better best reliable ok okay worth should
stop stopped use using used keep still normal worried trust think
our ours we us they them their re ve ll
per each every yearly monthly annually
associated linked related connected caused due
recent latest newest oldest highest lowest largest greatest fewest least single
pma premarket approved approval cleared clearance authorized authorization 510k hde
submission submissions supplement supplements applicant pathway
just monday tuesday wednesday thursday friday saturday sunday january february march april
may june july august september october november december
""".split())
_LONG_STOPWORDS = tuple(sorted(w for w in STOPWORDS if len(w) >= 5))


@functools.lru_cache(maxsize=20_000)
def is_stopword(w: str) -> bool:
    """A stopword, or a typo of a long one ("aproved", "recals", "malfuntions"): left in, a typo
    counts as a device word and pulls the match under SUGGEST_SCORE. Not a prefix ("clear" of
    "cleared"): word_similarity scores prefixes high, and short names are real names."""
    if w in STOPWORDS:
        return True
    return len(w) >= 5 and any(abs(len(w) - len(s)) <= 2 and not s.startswith(w)
                               and word_similarity(w, s) >= 0.88 for s in _LONG_STOPWORDS)


# "just" in "approved or just cleared?" resolved to a device "Just"; "Thursday" in "I'm supposed to
# get one Thursday" was offered as a "Daily Countdown Scope Tag - Thursday" (2026-12-14). Days and
# months are dates, not names; "MAY" as a product code still resolves through _CODE.   # "our" is 0.86 like "four" (AF541 headgear) and resolved to it; "re" from "we're"
# "per" in "per year" matched "Professional" (Dexcom G6 Professional System, 24 reports, instead of
# the G6 Transmitter); "each", "every", "yearly", "monthly" and "annually" are the same kind.
# "associated" in "any deaths associated to this" matched GORE AND ASSOCIATED INC.; "linked",
# "related", "connected", "caused" and "due" are the same kind.
# "recent" in "the most recent recall for the Medtronic MiniMed 670G" left the phrase unresolved, and
# "highest" and "single" in "the highest number of deaths for the HeartMate 3 in a single year" made
# it ambiguous with "Heart Assist, Single Use" (#78 review): words that pick within one device's
# records, not part of a name.
_UDI = re.compile(r"\b\d{8,14}\b")
_CODE = re.compile(r"\b[A-Z]{3}\b")
# Capital words people write in questions that are also FDA product codes ("Is the Micra FDA
# approved?" resolved to product code FDA, 2026-12-13). They count as a product code only after
# "product code" / "code"; otherwise the device words decide.
COMMON_CAPITALS = frozenset("FDA PMA HDE UDI MRI LED USA CGM ICD OTC ECG EKG ICU AED CPR GPS ER "
                            "ACE ICGM GUDID MAUDE TAVR LVAD".split())
_SUBMISSION_WORD = re.compile(r"510\(?k\)?s?|[kp]\d{6}|den\d{6}|h\d{6}", re.IGNORECASE)
_NAMED_CODE = re.compile(r"\bcode\s+([A-Z]{3})\b", re.IGNORECASE)
_SPLIT = re.compile(r"\s+(?:vs\.?|versus|compared (?:to|with)|and|or)\s+|,", re.IGNORECASE)
# Sentence ends inside a question ("Our contract is up for renewal; how many reports ...").
# "t:slim" and "M.R.I.," have no space after the mark, so they are never split.
_CLAUSE = re.compile(r"(?<=[.;:?!])\s+")
_COMPARISON = re.compile(r"\b(?:compar\w*|vs\.?|versus|which (?:one |of them )?has more|both|each)\b", re.I)
_COMPARE_MIN_SCORE = 0.9   # an unclear part of a comparison is asked about only if it is a strong match


@dataclass
class Hit:
    id: str                         # index key "kind|entity_id"
    kind: str                       # device | manufacturer | product_code (= entity_type)
    entity_id: str
    title: str
    subtitle: str
    reports: int
    deaths: int
    injuries: int
    product_codes: list[str]
    company_norm: str | None
    score: float
    data: dict = field(default_factory=dict)
    recalls: int = 0                # recalls linked to the entry (entity_recalls), index v4+
    enforcement: int = 0            # of those, with an FDA enforcement record
    open_recalls: int | None = None  # of those, still open (FDA status "Open, …"); open_recalls()


@dataclass
class Resolution:
    status: str                     # resolved | several | ambiguous | none
    matches: list[Hit]
    phrase: str                     # the words that were searched


def score_entry(query_words: list[str], title_words: list[str], other_words: list[str]) -> float:
    """Mean over query words of the best similarity: full weight on title words, a little
    less on other words. Pure function."""
    if not query_words:
        return 0.0
    total = 0.0
    for q in query_words:
        best = max((word_similarity(q, t) for t in title_words), default=0.0)
        other = max((word_similarity(q, t) for t in other_words), default=0.0) * OTHER_WORD_WEIGHT
        total += max(best, other)
    return total / len(query_words)


def _named_runs(question: str) -> list[list[str]]:
    """Runs of name-like words as written: capitalised or with a digit ("EMBLEM", "S-ICD",
    "360"), not ignored words ("Has", "I") and not COMMON_CAPITALS ("FDA"). A run ends at
    punctuation or a lowercase word. Returns each run's device words. Pure function."""
    runs, run = [], []
    sentence_start = True
    for token in question.split():
        clean = token.strip(".,;:!?\"'[]")
        clean = clean.strip("()") if not re.search(r"\(\w\)", clean) else clean
        # single letters only inside a name ("S-ICD"), not from "I'm"
        short_ok = "-" in clean or re.search(r"\d", clean)
        w = [x for x in words(clean) if not is_stopword(x) and not re.fullmatch(r"(19|20)\d\d", x)
             and (len(x) > 1 or short_ok)]
        if _SUBMISSION_WORD.fullmatch(clean):            # "510(k)", "K241837": not a name
            w = []
        # "Would you…", "Red flag or no?": a sentence's first word is capitalised anyway; only
        # a name-shaped one counts there ("AirMini", "EMBLEM", "G7")
        plain_first = sentence_start and clean[1:] == clean[1:].lower() and not re.search(r"\d", clean)
        sentence_start = token.endswith((".", "?", "!", ":"))
        name_like = (clean[:1].isupper() or re.search(r"\d", clean)) and w \
            and clean.upper() not in COMMON_CAPITALS and not plain_first
        if name_like:
            run.extend(w)
        if run and (not name_like or token != clean):
            runs.append(run)
            run = []
    if run:
        runs.append(run)
    # a name has a letter: "top 5" or "in 2025" alone is not one
    return [r for r in runs if any(re.search(r"[a-z]", x) for x in r)]


def name_parts(question: str) -> set[str]:
    """Words that belong to a name even if they are stopwords or single letters: parts of a
    hyphenated name ("V-Go", "Accu-Chek"), a capitalised word right after a device word
    ("DreamStation Go") and a one-digit model number right after one ("HeartMate 3",
    "SAPIEN 3 Ultra"). Pure function."""
    keep = {w for m in re.finditer(r"\w+(?:-\w+)+", question) for w in words(m.group())}
    tokens = question.split()
    for prev, tok in zip(tokens, tokens[1:]):
        prev_words = words(prev)
        if (prev_words and not is_stopword(prev_words[-1])
                and not prev.endswith((".", "?", "!", ","))
                and (tok[:1].isupper() or re.fullmatch(r"\d[™®]?[?.!,]?", tok))):
            keep.update(words(tok))
    return keep - {c.lower() for c in COMMON_CAPITALS}   # "valve FDA approved": not a name part


def device_words(question: str) -> list[str]:
    """The question's words that could name a device: stopwords, 4-digit years and single
    letters removed, unless they are part of a name (name_parts). Pure function."""
    keep = name_parts(question)
    return [w for w in words(question)
            if w in keep or (not is_stopword(w) and len(w) > 1
                             and not re.fullmatch(r"(19|20)\d\d", w))]


def _name_starts_with(hit: "Hit", part: list[str]) -> bool:
    """True when hit's title, after any leading words of its company's name, starts with part
    ("micra" → "Micra AV", "medtronic micra" → "Medtronic Micra"). Pure function."""
    title, company = words(hit.title), set(words(hit.company_norm or ""))
    rest = list(itertools.dropwhile(lambda w: w in company, title))
    return title[:len(part)] == part or rest[:len(part)] == part


def _same_device_relisted(hit: "Hit", named: "Hit") -> bool:
    """True when hit is the same device as named listed again with its company's name in front:
    both devices of one company, and hit's title adds only words of the company's name
    ("Thoratec HeartMate 3" for "HeartMate 3" by Thoratec). Pure function."""
    if hit.kind != "device" or named.kind != "device" or hit.company_norm != named.company_norm:
        return False
    extra = set(words(hit.title)) - set(words(named.title))
    company = set(words(hit.company_norm or "")) | set(words(hit.subtitle or ""))
    return bool(extra) and extra <= company


def _matched_only_in_suffix(hit: "Hit", typed: set[str]) -> bool:
    """True for a manufacturer entry "COMPANY - SUFFIX" that shares no typed word with
    COMPANY (the typed words matched its suffix only). Pure function."""
    if hit.kind != "manufacturer" or " - " not in hit.title:
        return False
    return not set(words(hit.title.split(" - ", 1)[0])) & typed


class DeviceIndex:
    SEARCH_CACHE = 2000     # recent searches kept (the index is read-only, so they stay valid)

    def __init__(self, path: str | Path):
        """The index file (read-only); open() checks it exists. Each thread reads through its own
        connection (con)."""
        self._path = str(path)
        self._local = threading.local()
        self.meta = dict(self.con.execute("SELECT key, value FROM meta").fetchall())
        self._searches: collections.OrderedDict = collections.OrderedDict()
        self._searches_lock = threading.Lock()

    @property
    def con(self) -> sqlite3.Connection:
        """This thread's connection to the index. The API answers requests in worker threads,
        and Python's sqlite3 connection is not safe for queries from several threads at once:
        the load test of 2026-11-30 (Deployment/Load-Testing/README.md) got HTTP 500s and an
        almost empty Excel file served as a success while all threads shared one. The index is
        read-only, so one connection per thread reads the same data; each costs a few MB."""
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(f"file:{self._path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            self._local.con = con
        return con

    @classmethod
    def open(cls, dataset_or_path: str | Path) -> "DeviceIndex":
        p = Path(dataset_or_path)
        path = p if p.suffix == ".sqlite" else index_path(str(dataset_or_path))
        if not path.exists():
            raise FileNotFoundError(f"{path} not found: run python -m device_search.build_index")
        return cls(path)

    def _hit(self, row: sqlite3.Row, score: float) -> Hit:
        return Hit(row["id"], row["kind"], row["entity_id"], row["title"], row["subtitle"] or "",
                   row["reports"],
                   row["deaths"], row["injuries"],
                   [c for c in (row["product_codes"] or "").split(",") if c],
                   row["company_norm"], round(score, 4), json.loads(row["data"] or "{}"),
                   *((row["recalls"], row["enforcement"]) if "recalls" in row.keys() else (0, 0)))

    def get(self, entity_id: str) -> Hit | None:
        row = self.con.execute("SELECT * FROM entities WHERE id = ?", (entity_id,)).fetchone()
        return self._hit(row, 1.0) if row else None

    def titles(self, device_ids: list[str]) -> dict[str, tuple[str, str]]:
        """{device_id: (title, subtitle)} for the devices the index holds (one query, no BigQuery):
        names for a device page's possible matches. Devices it does not hold are left out."""
        ids = [f"device|{d}" for d in dict.fromkeys(device_ids)]
        if not ids:
            return {}
        rows = self.con.execute(
            f"SELECT entity_id, title, subtitle FROM entities WHERE id IN ({','.join('?' * len(ids))})",
            ids).fetchall()
        return {r["entity_id"]: (r["title"], r["subtitle"] or "") for r in rows}

    def by_udi(self, udi: str) -> Hit | None:
        row = self.con.execute("SELECT entity_id FROM udis WHERE udi_di = ?", (udi,)).fetchone()
        return self.get(row[0]) if row else None

    def source_summary(self, hits: list[Hit]) -> dict:
        """How many records these hits hold per FDA source, each record counted once:
        recalls and enforcement records over the distinct recalls linked to any hit (index v4
        recall_links; a device and its company often share a recall); MAUDE: the reports per
        kind of hit (devices, companies, product codes), never added across kinds, because a
        company's or product code's reports include its devices' reports (within one kind
        two hits do not share reports). None for recalls/enforcement without the links."""
        maude = []
        for kind in ("device", "manufacturer", "product_code"):
            of_kind = [h for h in hits if h.kind == kind]
            if of_kind:
                maude.append({"kind": kind, "results": len(of_kind),
                              "reports": sum(h.reports or 0 for h in of_kind)})
        out = {"results": len(hits), "maude": maude, "recalls": None, "enforcement": None}
        has_links = self.con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                                     "AND name = 'recall_links'").fetchone()
        if hits and has_links:
            ids = [h.id for h in hits]
            marks = ",".join("?" * len(ids))
            row = self.con.execute(
                f"SELECT COUNT(DISTINCT l.recall_number), COUNT(DISTINCT e.recall_number) "
                f"FROM recall_links AS l LEFT JOIN enforcement AS e ON e.recall_number = l.recall_number "
                f"WHERE l.entry_id IN ({marks})", ids).fetchone()
            out["recalls"], out["enforcement"] = int(row[0]), int(row[1])
        elif has_links:
            out["recalls"] = out["enforcement"] = 0
        return out

    def open_recalls(self, hits: list[Hit]) -> list[Hit]:
        """The hits with open_recalls set: how many of each hit's linked recalls are still open
        (FDA recall status "Open, Classified"), for the "Recall still going on" tag in the
        search list. One query over the hits' recall links. An index without recall links or
        the recalls table leaves None (unknown, not 0)."""
        has = {r[0] for r in self.con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('recall_links', 'recalls')")}
        if not hits or has != {"recall_links", "recalls"}:
            return hits
        ids = [h.id for h in hits]
        counts = dict(self.con.execute(
            f"SELECT l.entry_id, COUNT(DISTINCT l.recall_number) FROM recall_links AS l "
            f"JOIN recalls AS r ON r.recall_number = l.recall_number "
            f"WHERE l.entry_id IN ({','.join('?' * len(ids))}) AND r.recall_status LIKE 'Open%' "
            f"GROUP BY l.entry_id", ids).fetchall())
        for h in hits:
            h.open_recalls = int(counts.get(h.id, 0))
        return hits

    def search(self, text: str, limit: int = 10, candidates: int = 3000) -> list[Hit]:
        """Ranked hits for free text (a search box query or the device words of a question).

        candidates: entries taken from the trigram index before exact scoring. On the PROD
        index (337,729 devices) 300 missed "t:slim x2 control iq", crowded out by entries
        sharing common trigrams; 3,000 finds it (about 0.4 s instead of 0.07 s).
        Recent results are kept (SEARCH_CACHE, by normalized words): typing and a question's
        device resolution repeat searches. Callers get copies."""
        key = (tuple(words(text)), limit, candidates)
        with self._searches_lock:
            cached = self._searches.get(key)
            if cached is not None:
                self._searches.move_to_end(key)
        if cached is not None:
            return copy.deepcopy(cached)
        hits = self._search(text, limit, candidates)
        with self._searches_lock:
            self._searches[key] = copy.deepcopy(hits)
            while len(self._searches) > self.SEARCH_CACHE:
                self._searches.popitem(last=False)
        return hits

    def _search(self, text: str, limit: int, candidates: int) -> list[Hit]:
        q = words(text)
        if not q:
            return []
        if len(q) == 1 and _UDI.fullmatch(q[0]):
            hit = self.by_udi(q[0])
            return [hit] if hit else []
        grams = sorted({g for w in q for g in trigrams(w)})
        if grams:
            match = " OR ".join(f'"{g}"' for g in grams)
            ids = [r[0] for r in self.con.execute(
                "SELECT id FROM entities_fts WHERE entities_fts MATCH ? ORDER BY bm25(entities_fts) "
                "LIMIT ?", (match, candidates))]
        else:
            # Words shorter than 3 letters ("up", "go", "g6") have no trigrams. Scoring every
            # entry in Python took 17 s on PROD (360,000 entries) and timed out on Cloud Run,
            # so SQLite keeps the entries with a word starting with one of them ("up" -> "up",
            # "ups"), most reports first, as many as the trigram path.
            cond = " OR ".join(["instr(' ' || title_words || ' ' || other_words, ' ' || ?) > 0"]
                               * len(q))
            ids = [r[0] for r in self.con.execute(
                f"SELECT id FROM entities WHERE {cond} ORDER BY reports DESC LIMIT ?",
                (*q, candidates))]
        hits = []
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for row in self.con.execute(
                    f"SELECT * FROM entities WHERE id IN ({','.join('?' * len(chunk))})", chunk):
                s = score_entry(q, row["title_words"].split(), row["other_words"].split())
                if s >= MIN_SCORE:
                    hits.append(self._hit(row, s))
        hits.sort(key=lambda h: (-round(h.score, 2), -h.reports, KIND_ORDER[h.kind], h.title))
        return hits[:limit]

    def _resolve_phrase(self, phrase: str) -> Resolution:
        res = self._resolve_exact(phrase)
        if res.status == "resolved" or len(phrase.split()) < 2:
            return res
        # Chatty words ("…stop using mine", "…most often") lower every score: retry with
        # only the words that match an entry confidently ("mine" is only a typo-level match
        # for "MiniMe"); keep the retry only if it resolves to a device. A dropped word can be
        # a model name that is not in the index ("Medtronic Azure", "Philips Trilogy"), so a
        # retry that leaves only a company or product code is not taken: the user asked about
        # one device, not the whole firm. A word with a digit is a model number and is never
        # dropped ("MiniMed 780G").
        kept = [w for w in phrase.split() if re.search(r"\d", w)
                or any(h.score >= RESOLVE_SCORE for h in self.search(w, limit=1))]
        if kept and len(kept) < len(phrase.split()):
            retry = self._resolve_exact(" ".join(kept))
            if retry.status == "resolved" and retry.matches[0].kind == "device":
                return retry
        return res

    def _resolve_exact(self, phrase: str) -> Resolution:
        hits = self.search(phrase, limit=5)
        if not hits or hits[0].score < SUGGEST_SCORE:
            # nothing close enough to offer ("Zorbix 3000" is not "SPIFE 3000")
            return Resolution("none", [], phrase)
        if hits[0].score < RESOLVE_SCORE:
            return Resolution("ambiguous", hits[:3], phrase)
        top, rest = hits[0], [h for h in hits[1:] if round(h.score, 2) == round(hits[0].score, 2)]
        # Equal scores: the one entry whose whole name was typed wins ("Natrelle INSPIRA Breast
        # Implants" over "Natrelle Inspira SoftTouch Breast Implants"), unless GUDID lists the
        # same device again under the company's name plus the typed name, with DOMINANT_RATIO
        # times the reports ("HeartMate 3" 296 reports, "Thoratec HeartMate 3" 21,203). A
        # longer name with other words is a different variant ("CoreValve Evolut R") and does
        # not win. Manufacturer spellings ("TANDEM" vs "TANDEM DIABETES CARE") are left to the
        # company grouping.
        typed = set(words(phrase))
        whole = [h for h in [top] + rest if set(words(h.title)) <= typed]
        if rest and len(whole) == 1:
            named = whole[0]
            relisted = [h for h in [top] + rest if h is not named and _same_device_relisted(h, named)]
            biggest = max(relisted, key=lambda h: h.reports, default=None)
            if biggest and biggest.reports >= DOMINANT_RATIO * max(1, named.reports):
                return Resolution("resolved", [biggest], phrase)
            return Resolution("resolved", [named], phrase)
        # Some manufacturer spellings carry a product after " - " ("MANNKIND CORPORATION -
        # V-GO"). If the typed words match such an entry only in that suffix, it is the
        # product that was asked about: the entry leaves the tie and the devices decide
        # ("V-Go"). Typing the company ("mannkind") or a plain company name ("MENTOR TEXAS",
        # "OMNIPOD") keeps the entry, so those ties are unchanged.
        tied = [top] + rest
        kept = [h for h in tied if not _matched_only_in_suffix(h, typed)]
        if len(kept) < len(tied) and any(h.kind == "device" for h in kept):
            top, rest = kept[0], kept[1:]
        # manufacturer entries are spellings of company names (one firm can have several,
        # until the matching team groups them); devices count as one family per company
        def family(h):
            return h.kind == top.kind and (top.kind == "manufacturer"
                                           or h.company_norm == top.company_norm)
        # Each group is compared with its own ratio: the top must beat the next entry of its
        # family by DOMINANT_RATIO and the next entry of other companies by CROSS_COMPANY_RATIO
        # (Alaris: 51,260 vs 5,636 from the same company and 0 from another company).
        same = [h.reports for h in rest if family(h)]
        other = [h.reports for h in rest if not family(h)]
        dominates = (top.reports >= DOMINANT_RATIO * max(1, max(same, default=0))
                     and top.reports >= CROSS_COMPANY_RATIO * max(1, max(other, default=0)))
        if not rest or dominates:
            # one match; one product family where one entry dominates (DreamStation vs
            # DreamStation Go); or one entry far above other companies' (Impella vs a small
            # accessory). Similar matches across companies ("breast implants") ask.
            return Resolution("resolved", [top], phrase)
        return Resolution("ambiguous", [top] + rest[:2], phrase)

    def resolve(self, question: str) -> Resolution:
        """Which device(s) a chat question is about.

        resolved   one clear match
        several    a comparison ("X vs Y", "X and Y") where each part resolves
        ambiguous  close matches: the bot shows them and asks which one
        none       no device words, or nothing found: the bot asks which device
        Exact identifiers win: a UDI (8-14 digits), then a known product code in capitals."""
        for udi in _UDI.findall(question):
            hit = self.by_udi(udi)
            if hit:
                return Resolution("resolved", [hit], udi)
        named = {c.upper() for c in _NAMED_CODE.findall(question)}
        for code in _CODE.findall(question):
            if code in COMMON_CAPITALS and code not in named:
                continue
            hit = self.get("product_code|" + code)
            if hit:
                return Resolution("resolved", [hit], code)
        # A sentence that says why the user asks ("We're reviewing our suppliers this quarter.")
        # adds words that match nothing or the wrong entry. A clause is the question when it
        # resolves to one device with all of its device words, and every other clause finds
        # nothing or only a match on fewer than half of its words, left after the retry
        # dropped the rest ("quarter" of 3 words -> "Quarterly supply" kit; "one" of 4 in "My
        # dad is getting one" -> REMstar System One). "I asked about the DreamStation" (1 of 2)
        # is a named device, not noise. Otherwise the whole text decides, as before.
        clauses = [c for c in _CLAUSE.split(question) if device_words(c)]
        if len(clauses) > 1:
            def kind(c: str, r: Resolution) -> str:
                n = len(device_words(c))
                if r.status == "none" or (r.status == "resolved" and 2 * len(r.phrase.split()) < n):
                    return "noise"
                if (r.status == "resolved" and r.matches[0].kind == "device"
                        and len(r.phrase.split()) == n):
                    return "device"
                return "other"
            results = [(r, kind(c, r)) for c, r in zip(clauses, map(self._resolve_words, clauses))]
            devices = [r for r, k in results if k == "device"]
            if len(devices) == 1 and all(k in ("device", "noise") for _, k in results):
                return devices[0]
        res = self._resolve_words(question)
        # "is the micra pacemakr fda approved" (all lower case) resolved to product code PNJ:
        # a lower-case question that found a code or a company also gets the named-run retry
        lower_not_device = (res.status == "resolved" and res.matches[0].kind != "device"
                            and question == question.lower() and len(device_words(question)) > 1)
        if ((res.status in ("none", "ambiguous") or lower_not_device)
                and not _COMPARISON.search(question)):
            named = self._resolve_named_runs(question)
            if named is not None:
                return named
        return res

    def _resolve_named_runs(self, question: str) -> Resolution | None:
        """A long question whose device words find nothing clear ("Has the Medtronic Guardian 4
        glucose sensor been FDA cleared yet?": "glucose", "sensor", "yet" are not in the name
        "Guardian 4 Sensor"): retry with the names as written. A name is a run of capitalised or
        numbered words ("Boston Scientific EMBLEM S-ICD", "Plum 360"); each run is tried whole,
        then without its first words (usually the company). Only a resolved device whose name or
        company has every word of the run counts (the match itself is typo-tolerant); runs
        finding different devices are offered as a choice. None: nothing found, keep the first
        result. An all-lowercase question has no capitals to go by: its device words are one run."""
        found: list[Hit] = []
        tries = 0
        runs = _named_runs(question)
        lower = not runs and question == question.lower()
        if lower:
            runs = [device_words(question)]
        for run in runs:
            # longest first, then from the left: "HeartMate 3 LVAD" -> "HeartMate 3" before "3 LVAD"
            spans = sorted(((i, j) for i in range(len(run)) for j in range(i + 1, len(run) + 1)),
                           key=lambda ij: (ij[0] - ij[1], ij[0]))
            hit = None
            for i, j in spans:
                part = run[i:j]
                if part[0].isdigit():                      # a name does not start with a number
                    continue
                if len(part) == 1 and len(run) > 1 and not self._rare(part[0]):
                    continue                               # "Inogen One" -> "One"
                if tries >= self.NAMED_RUN_TRIES:
                    break
                tries += 1
                r = self._resolve_exact(" ".join(part))
                # exact words only: the match is typo-tolerant ("Write" found "wego")
                if (r.status == "resolved" and r.matches[0].kind == "device"
                        and set(part) <= set(words(r.matches[0].title))
                        | set(words(r.matches[0].subtitle or ""))
                        # no capitals to tell a name from a plain word ("insulin pump" is not
                        # "V-Go Disposable Insulin Delivery"): the name must start with the words
                        and (not lower or _name_starts_with(r.matches[0], part))):
                    hit = r.matches[0]
                    break
            if hit is None and any(self._rare(w) and not w.isdigit() for w in run):
                return None     # a name that finds nothing ("…the HeartMate 3 or the Impella X")
            if hit is not None and all(h.id != hit.id for h in found):
                found.append(hit)
        if not found:
            return None
        phrase = " | ".join(h.title for h in found)
        if len(found) == 1:
            return Resolution("resolved", found, phrase)
        return Resolution("ambiguous", found[:3], phrase)

    RARE_ENTRIES = 50
    NAMED_RUN_TRIES = 12      # searches per question for _resolve_named_runs

    def _rare(self, word: str) -> bool:
        """A word in at most RARE_ENTRIES index entries ("navitor" 2, "barostim" 6; "one",
        "space" thousands), or one with a digit. Trigram search: words under 3 letters are not."""
        if re.search(r"\d", word):
            return True
        if len(word) < 3:
            return False
        n = self.con.execute("SELECT count(*) FROM (SELECT 1 FROM entities_fts WHERE text MATCH ? "
                             "LIMIT ?)", ('"' + word + '"', self.RARE_ENTRIES + 1)).fetchone()[0]
        return n <= self.RARE_ENTRIES

    def _resolve_words(self, question: str) -> Resolution:
        """resolve() without the identifier and clause steps: comparisons, then the phrase."""
        parts = [p for p in _SPLIT.split(question) if device_words(p)]
        part_results = []
        if len(parts) > 1:
            part_results = [self._resolve_phrase(" ".join(device_words(p))) for p in parts]
            if all(r.status == "resolved" for r in part_results):
                return Resolution("several", [r.matches[0] for r in part_results],
                                  " | ".join(r.phrase for r in part_results))
        phrase = " ".join(device_words(question))
        if not phrase:
            return Resolution("none", [], "")
        whole = self._resolve_phrase(phrase)
        # A comparison whose parts each found something, but not one device each ("DreamStation
        # and t:slim X2": t:slim X2 has 3 versions): the joined phrase ("dreamstation slim x2")
        # matched an unrelated device. Ask which one is meant for the first unclear part instead.
        # A name with "and" in it ("Smith and Nephew") still resolves as a whole first.
        # Only for a real comparison: a clause joined by "and" that names no device ("…, and can u
        # summarize a few" -> product code FEW) must not be asked about.
        if (whole.status != "resolved" and part_results and _COMPARISON.search(question)
                and all(r.status in ("resolved", "ambiguous") for r in part_results)
                and all(r.matches[0].score >= _COMPARE_MIN_SCORE
                        for r in part_results if r.status == "ambiguous")):
            return next(r for r in part_results if r.status == "ambiguous")
        return whole

    def udis_for(self, hit: Hit) -> list[str]:
        return [r[0] for r in self.con.execute(
            "SELECT udi_di FROM udis WHERE entity_id = ? ORDER BY udi_di", (hit.id,))]

    # ── FDA premarket approvals (index v6; an older index or a dataset without PMA has none) ──

    @property
    def has_pma(self) -> bool:
        return self.con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                                "AND name = 'pma_entries'").fetchone() is not None

    @staticmethod
    def pma_number(text: str) -> str | None:
        """'P970003', 'p970003/S050', 'PMA P970003', 'P970003 supplement 3', 'N18286' → the PMA
        number (upper case); None otherwise."""
        m = PMA_NUMBER.fullmatch(re.sub(r"^pma\s*", "", norm(text)))
        return m.group(1).upper() if m else None

    def search_pma(self, text: str, limit: int = 5, candidates: int = 500) -> list[dict]:
        """PMAs for the search box: an exact PMA number, else ranked by how well the words match
        the device and generic name (fully) and the applicant and product code (a little less),
        then by how many site devices cite the PMA. Words under 3 letters alone find nothing."""
        if not self.has_pma:
            return []
        cols = ("pma_number, device_name, generic_name, applicant, product_code, decision_code, "
                "decision_date, supplements, latest_supplement_date, devices")
        number = self.pma_number(text)
        if number:
            row = self.con.execute(f"SELECT {cols} FROM pma_entries WHERE pma_number = ?",
                                   (number,)).fetchone()
            return [{**dict(row), "score": 1.0}] if row else []
        q = words(text)
        grams = sorted({g for w in q for g in trigrams(w)})
        if not grams:
            return []
        numbers = [r[0] for r in self.con.execute(
            "SELECT pma_number FROM pma_fts WHERE pma_fts MATCH ? ORDER BY bm25(pma_fts) LIMIT ?",
            (" OR ".join(f'"{g}"' for g in grams), candidates))]
        hits = []
        for i in range(0, len(numbers), 500):
            chunk = numbers[i:i + 500]
            for row in self.con.execute(
                    f"SELECT {cols}, title_words, other_words FROM pma_entries "
                    f"WHERE pma_number IN ({','.join('?' * len(chunk))})", chunk):
                score = score_entry(q, row["title_words"].split(), row["other_words"].split())
                if score >= MIN_SCORE:
                    hit = {k: row[k] for k in row.keys() if k not in ("title_words", "other_words")}
                    hits.append({**hit, "score": round(score, 4)})
        hits.sort(key=lambda h: (-round(h["score"], 2), -h["devices"], h["pma_number"]))
        return hits[:limit]

    def pma_record(self, number: str, max_decisions: int = 2000,
                   max_devices: int = 100) -> dict | None:
        """One PMA: its search entry, every decision (the original first, then supplements
        newest first) and the site devices that cite it (most reports first). None if the
        index does not hold it."""
        number = self.pma_number(number) or ""
        if not number or not self.has_pma:
            return None
        entry = self.con.execute("SELECT * FROM pma_entries WHERE pma_number = ?", (number,)).fetchone()
        if entry is None:
            return None
        decisions = [dict(r) for r in self.con.execute(
            "SELECT * FROM pma WHERE pma_number = ? "
            "ORDER BY supplement_number IS NOT NULL, decision_date DESC, supplement_number DESC "
            "LIMIT ?", (number, max_decisions))]
        devices = [dict(r) for r in self.con.execute(
            "SELECT e.entity_id, e.title, e.subtitle, e.reports, e.recalls FROM pma_devices AS d "
            "JOIN entities AS e ON e.id = 'device|' || d.entity_id WHERE d.pma_number = ? "
            "ORDER BY e.reports DESC, e.title LIMIT ?", (number, max_devices))]
        return {"pma": {k: entry[k] for k in entry.keys() if k not in ("title_words", "other_words")},
                "decisions": decisions,
                "decisions_total": self.con.execute("SELECT COUNT(*) FROM pma WHERE pma_number = ?",
                                                    (number,)).fetchone()[0],
                "devices": devices, "devices_total": entry["devices"]}

    @staticmethod
    def query_key(hit: Hit) -> dict:
        """What the query layer needs: device_summary(backend, **index.query_key(hit))."""
        return {"entity_type": hit.kind, "entity_id": hit.entity_id}
