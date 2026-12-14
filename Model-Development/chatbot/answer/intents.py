"""Question types beyond the router's five fact labels, recognised by fixed patterns (no model).

  glossary     what a term means: "What is a Class I recall?", "What does UDI mean?"
  ranking      a top list across all records: "Which manufacturers have the most death
               reports in 2025?", "Rank insulin pump makers by number of recalls"
  recall_list  recalls with filters, no device needed: "How many Class I recalls were there
               in 2024?", "software recalls since 2022"
  compare      two or three named entries side by side: "Compare X and Y", "X vs Y"

Where it runs (answer/pipeline.py): after the router and its guardrail rules, which decide help,
scope and every refusal exactly as before. An intent is used only for a question the router
did not flag as advice or out of scope, so these patterns never turn a refusal into an answer.
They also stand back from judgement words ("safest", "best", "most dangerous"): ranking by
safety is a judgement, and the bot reports counts only.

Not in query_router/guardrails.py on purpose: the guardrail rules are part of the router's
training (its thresholds were tuned with them, QueryRouter.load checks their fingerprint), so a
change there means retraining. A change here changes only intents_fingerprint(), which every
answer records like the rules and templates fingerprints.

detect() is pure: no index, no BigQuery. The words it does not recognise are returned as
`scope` ("insulin pump" in "Rank insulin pump makers by number of recalls"); the pipeline
looks them up with the device search.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import pathlib
import re
from dataclasses import dataclass, field

from device_search.normalize import PMA_NUMBER

GLOSSARY, RANKING, RECALL_LIST, COMPARE = "glossary", "ranking", "recall_list", "compare"
PMA_LOOKUP = "pma_lookup"
KINDS = (GLOSSARY, RANKING, RECALL_LIST, COMPARE, PMA_LOOKUP)

DEFAULT_TOP = 5
MAX_TOP = 10
FIRST_YEAR = 1990            # earliest year a question can name (MAUDE starts in the 1990s)

# ── glossary ──────────────────────────────────────────────────────────────────

# Term key -> pattern for the term itself. The texts are in answer/templates.py GLOSSARY.
GLOSSARY_TERMS: dict[str, str] = {
    "class_1": r"class\s+(?:i|1|one)(?:\s+recall)?",
    "class_2": r"class\s+(?:ii|2|two)(?:\s+recall)?",
    "class_3": r"class\s+(?:iii|3|three)(?:\s+recall)?",
    "recall_classes": r"(?:recall\s+class(?:es|ification)?|class(?:es)?\s+of\s+recalls?|recall\s+classes)",
    "recall": r"(?:device\s+|fda\s+)?recall",
    "enforcement": r"(?:fda\s+)?enforcement\s+(?:report|record|action)s?",
    "udi_di": r"(?:udi[\s-]?di|device\s+identifier|primary\s+di)",
    "udi": r"(?:udi|unique\s+device\s+identifier)",
    "product_code": r"(?:fda\s+)?product\s+code",
    "maude": r"(?:maude|the\s+maude\s+database|an?\s+mdr|mdr|medical\s+device\s+report)",
    "gudid": r"(?:gudid|global\s+unique\s+device\s+identification\s+database)",
    "adverse_event": r"(?:an?\s+)?adverse\s+event(?:\s+report)?",
    "malfunction": r"(?:a\s+)?malfunction(?:\s+report)?",
    "injury": r"(?:an?\s+)?(?:serious\s+)?injury(?:\s+report)?",
    "death": r"(?:a\s+)?death\s+report",
    "matched": r"[\"']?matched\s+by\s+device\s+details[\"']?",
    "possible_match": r"(?:a\s+)?[\"']?possible\s+match(?:es)?[\"']?",
    "pma_vs_510k": r"pma\s+(?:vs\.?|versus|or)\s+(?:a\s+)?510\s*\(?k\)?",
    "pma_supplement": r"(?:pma\s+)?supplements?(?:\s+to\s+(?:a|an)\s+pma)?",
    "pma": r"(?:pma|pre-?market\s+approval)(?:\s+(?:approval|application))?",
    "510k": r"(?:510\s*\(?k\)?(?:\s+(?:clearance|submission|notification))?|pre-?market\s+notification)",
    "de_novo": r"de\s*novo(?:\s+(?:request|classification|pathway|submission))?",
    "hde": r"(?:hde|hud|humanitarian\s+device\s+exemption|humanitarian\s+use\s+device)",
}
# A term asked about on its own: "What is a Class I recall?", "what does UDI stand for", "define
# product code". Anchored on both ends, so "What is the UDI for the Libre 3?" and "What is
# product code LZG?" (a specific entry: the identity answer) do not match.
_ASK = (r"^(?:so\s+|ok\s+|and\s+)?(?:what(?:'s|\s+is|\s+are|\s+does|\s+do)|what\s+exactly\s+is|define|"
        r"explain|meaning\s+of|what\s+is\s+meant\s+by|what\s+do\s+you\s+mean\s+by|tell\s+me\s+what)\s+")
_ARTICLE = r"(?:(?:a|an|the)\s+)?"
_TAIL = (r"(?:\s+(?:mean|means|stand\s+for|stands\s+for|refer\s+to|refers\s+to|is|are))?"
         r"(?:\s+(?:in|on)\s+(?:fda|maude|gudid|this\s+(?:site|tool|data|database)|the\s+(?:site|data|reports)))?"
         r"(?:\s+exactly)?\s*[?.!]*$")
# "What's the difference between a Class I and a Class II recall?" and similar pairs.
_DIFFERENCE = r"^(?:what(?:'s|\s+is)\s+the\s+)?differences?\s+between\s+(.+?)\s+and\s+(.+?)\s*[?.!]*$"
_DIFFERENCE_TERMS = {
    frozenset({"class_1", "class_2"}): "recall_classes", frozenset({"class_2", "class_3"}): "recall_classes",
    frozenset({"class_1", "class_3"}): "recall_classes",
    frozenset({"recall", "enforcement"}): "enforcement",
    frozenset({"udi", "udi_di"}): "udi_di",
    frozenset({"injury", "malfunction"}): "adverse_event", frozenset({"death", "injury"}): "adverse_event",
    frozenset({"maude", "gudid"}): "gudid",
    frozenset({"pma", "510k"}): "pma_vs_510k",
}

# ── rankings, recalls, years ──────────────────────────────────────────────────

# Words that make a question a safety judgement, never a ranking or a list ("which pump is the
# safest", "most dangerous implant"). The router refuses these; this is a second guard.
_JUDGEMENT = re.compile(
    r"\b(?:safe(?:st|r|ty)?|unsafe|danger(?:ous)?|risk(?:y|iest)?|reliab(?:le|ility)|trust(?:worthy)?|"
    r"harm(?:ful|less)?|best|worst|better|worse|recommend\w*|should|good|bad|avoid|pick|choose|"
    r"choice|prefer\w*|rat(?:ed|ing|ings)|quality)\b")
_SUPERLATIVE = re.compile(
    r"\b(?:most|highest(?:\s+number\s+of)?|largest\s+number\s+of|greatest\s+number\s+of|"
    r"top(?:\s+(?P<n>\d{1,2}|three|five|ten))?|rank(?:ed|ing|s)?|leading)\b")
_NUMBER_WORDS = {"three": 3, "five": 5, "ten": 10}
# Metric words, most specific first.
_METRICS: tuple[tuple[str, str], ...] = (
    ("deaths", r"\b(?:deaths?|death\s+reports?|fatal(?:ity|ities)?|died)\b"),
    ("injuries", r"\binjur(?:y|ies)(?:\s+reports?)?\b"),
    ("malfunctions", r"\bmalfunctions?(?:\s+reports?)?\b"),
    ("recalls", r"\brecall(?:s|ed)?\b"),
    ("reports", r"\b(?:(?:adverse\s+event|mdr|maude|fda)\s+)?(?:reports?|complaints?|mdrs|adverse\s+events)\b"),
)
# What is ranked. "makers"/"companies" before "devices": "pump makers" ranks manufacturers.
_TARGETS: tuple[tuple[str, str], ...] = (
    ("manufacturer", r"\b(?:manufacturers?|compan(?:y|ies)|makers?|firms?|vendors?|suppliers?)\b"),
    ("product_code", r"\b(?:product\s+codes?|device\s+types?|types\s+of\s+devices?|kinds?\s+of\s+devices?)\b"),
    # only years asked about as the thing ranked: "which year had the most recalls", "by year";
    # not a range ("in the last 3 years")
    ("year", r"\b(?:which|what)\s+years?\b|\bby\s+year\b|\byears?\s+(?:had|has|have|with|saw)\b"),
    ("device", r"\b(?:devices?|products?|models?|brands?)\b"),
)
_CLASS = re.compile(r"\bclass\s+(i{1,3}|[123]|one|two|three)\b")
_CLASS_NAMES = {"i": "Class I", "1": "Class I", "one": "Class I", "ii": "Class II", "2": "Class II",
                "two": "Class II", "iii": "Class III", "3": "Class III", "three": "Class III"}
# Recall finder categories (export/filters.py CATEGORY_SLUGS), by the words people use.
_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("software", r"\bsoftware\b"),
    ("design", r"\bdesign\b"),
    ("manufacturing", r"\b(?:manufacturing|production|process)\b"),
    ("component", r"\b(?:component|supplier|part)s?\b"),
    ("labeling", r"\b(?:label(?:l?ing|s)?|packaging|instructions)\b"),
)
# A question about what goes wrong, why, or how often for one entry is a problems / narratives /
# recall-reason question ("what goes wrong most often", "top reasons for the recalls"), not a
# ranking across entries.
_NOT_RANKING = re.compile(
    r"\b(?:problems?|issues?|go(?:es)?\s+wrong|fail(?:s|ed|ing|ures?)?|reasons?|causes?|why|often|"
    r"common(?:ly)?|frequent(?:ly)?|happen\w*|describe\w*|summar\w*|kinds?\s+of\s+(?:problems|failures)|"
    # one device's own extremes ("the most recent recall for X", "the highest number of deaths for
    # X in a single year") are questions about that device, not rankings across devices
    r"recent|latest|newest|single\s+year|per\s+year|in\s+a\s+year|each\s+year)\b")
_RECALL_WORD = re.compile(r"\brecall(?:s|ed)?\b")
_COUNT_ASK = re.compile(r"\b(?:how\s+many|number\s+of|count\s+of|list|show|which|what)\b")

_YEAR = r"(19\d{2}|20\d{2})"
_SMALL = {"two": 2, "three": 3, "four": 4, "five": 5, "ten": 10}

# ── compare ───────────────────────────────────────────────────────────────────

_COMPARE = re.compile(
    r"\bcompar(?:e|ed|ing|ison)\b|\b(?:vs\.?|versus)\s|\bside\s+by\s+side\b|"
    r"\bdifferences?\s+between\b|\bwhich\s+(?:one\s+)?has\s+(?:more|fewer|less)\b")

# Words the scope phrase leaves out: question words, fillers, and the words the patterns use.
_FILLER = set("""
which what who whose is are was were has have had do does did the a an of by with for in on at to
from among across all any ever so far date most highest largest greatest number numbers count
counts top rank ranked ranking ranks leading list show me give tell please reported reports report
been there database fda maude total overall many how much over time most-reported recalled recall
recalls class i ii iii one two three five ten year years since between and after before during this
last past these those their its it per get got gets biggest more fewer less what's whats
who's which's whose reason reasons each why us our
""".split())


@dataclass(frozen=True)
class Intent:
    """A recognised question type and its slots (only the ones its kind uses are set)."""
    kind: str
    term: str | None = None                     # glossary: a GLOSSARY_TERMS key
    target: str | None = None                   # ranking: device | manufacturer | product_code | year
    metric: str | None = None                   # ranking: deaths | injuries | malfunctions | reports | recalls
    top_n: int = DEFAULT_TOP
    recall_class: str | None = None             # "Class I" ...
    category: str | None = None                 # recall finder slug, e.g. "software"
    year_from: int | None = None
    year_to: int | None = None
    scope: str | None = None                    # words left for the device search, e.g. "insulin pump"
    rule: str = ""                              # which pattern matched (recorded in the answer)
    notes: tuple[str, ...] = field(default=())

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, (), "")}


def _norm(question: str) -> str:
    q = question.strip().lower().replace("’", "'").replace("“", '"').replace("”", '"')
    q = re.sub(r"^(?:hi|hey|hello)\b[\s,!.]*", "", q)
    q = re.sub(r"[\s,]*\b(?:please|thanks|thank you)\b[\s!.]*$", "", q)
    return re.sub(r"\s+", " ", q).strip()


_YEAR_LIST = re.compile(rf"\b{_YEAR}(?:\s*(?:,|and|or|&)\s*{_YEAR})+(?:\s*(?:,|and|or|&)\s*{_YEAR})*\b")


def years_listed(q: str) -> list[int]:
    """The years of a list ("2020 and 2021", "2019, 2020 or 2021"), sorted; [] without one. "between
    2020 and 2023" is a range, not a list. Pure."""
    m = _YEAR_LIST.search(q)
    if not m or re.search(rf"\bbetween\s+{_YEAR}\s+and\s+{_YEAR}", q):
        return []
    return sorted({int(y) for y in re.findall(_YEAR, m.group(0))})


def _years_ok(q: str) -> bool:
    """False for a list of years with a gap ("2018 and 2021"): a year range would count the years
    between, so the question gets no ranking or count (answered as before)."""
    ys = years_listed(q)
    return not ys or ys == list(range(ys[0], ys[-1] + 1))


def parse_years(q: str, today: dt.date) -> tuple[int | None, int | None]:
    """The year range a question names: "in 2025", "in 2020 and 2021", "since 2020", "before 2019",
    "from 2020 to 2023", "between 2020 and 2023", "this year", "last year", "the past year" (last
    year and this year: counts are by year), "the last 3 years". (None, None) without one. A year
    outside FIRST_YEAR..today's year is ignored. Pure."""
    now = today.year

    def ok(y: int) -> bool:
        return FIRST_YEAR <= y <= now
    listed = years_listed(q)
    if len(listed) >= 2:                        # "in 2020 and 2021": consecutive years as one range
        return (listed[0], listed[-1]) if all(ok(y) for y in listed) else (None, None)
    m = re.search(r"\b(?:in\s+)?the\s+(?:past|last)\s+(?:year|12\s+months|twelve\s+months)\b", q)
    if m:                                       # year granularity: last year and this year
        return (now - 1, now)
    m = re.search(rf"\b(?:from|between)\s+{_YEAR}\s*(?:to|and|-|–|through|until)\s*{_YEAR}\b", q)
    if m:
        a, b = sorted((int(m.group(1)), int(m.group(2))))
        return (a, b) if ok(a) and ok(b) else (None, None)
    m = re.search(rf"\b{_YEAR}\s*(?:-|–|to)\s*{_YEAR}\b", q)
    if m:
        a, b = sorted((int(m.group(1)), int(m.group(2))))
        return (a, b) if ok(a) and ok(b) else (None, None)
    m = re.search(rf"\b(?:since|after|from)\s+{_YEAR}\b", q)
    if m and ok(int(m.group(1))):
        y = int(m.group(1))
        return (y + 1 if q[m.start():].startswith("after") else y, None)
    m = re.search(rf"\bbefore\s+{_YEAR}\b", q)
    if m and ok(int(m.group(1)) - 1):
        return (None, int(m.group(1)) - 1)
    m = re.search(r"\b(?:the\s+)?(?:last|past)\s+(\d{1,2}|two|three|four|five|ten)\s+years\b", q)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _SMALL[m.group(1)]
        return (max(FIRST_YEAR, now - n + 1), now) if n >= 1 else (None, None)
    if re.search(r"\bthis\s+year\b", q):
        return (now, now)
    if re.search(r"\blast\s+year\b", q):
        return (now - 1, now - 1)
    m = re.search(rf"\b(?:in|during|for|of)\s+{_YEAR}\b", q) or re.search(rf"\b{_YEAR}\b", q)
    if m and ok(int(m.group(1))):
        return (int(m.group(1)), int(m.group(1)))
    return (None, None)


def _glossary(q: str) -> Intent | None:
    for key, term in GLOSSARY_TERMS.items():
        if re.match(_ASK + _ARTICLE + rf"{term}(?!\w)" + _TAIL, q):
            return Intent(GLOSSARY, term=key, rule=f"glossary:{key}")
    m = re.match(_DIFFERENCE, q)
    if m:
        keys = []
        for part in (m.group(1), m.group(2)):
            part = re.sub(r"^(?:a|an|the)\s+", "", part.strip())
            hit = next((k for k, t in GLOSSARY_TERMS.items() if re.fullmatch(rf"{t}s?", part)), None)
            keys.append(hit)
        # "Class I and Class II recall": the first part lacks "recall"
        if None not in keys:
            pair = _DIFFERENCE_TERMS.get(frozenset(keys))
            if pair:
                return Intent(GLOSSARY, term=pair, rule="glossary:difference")
    return None


def _first(patterns, q: str) -> str | None:
    return next((name for name, pat in patterns if re.search(pat, q)), None)


def _scope(q: str, used: list[str]) -> str | None:
    """The words no pattern used: what the device search should look up ("insulin pump")."""
    rest = q
    for pat in used:
        rest = re.sub(pat, " ", rest)
    rest = re.sub(rf"\b{_YEAR}\b", " ", rest)
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9:+.&'/-]*", rest)
             if w not in _FILLER and not re.fullmatch(r"\d+", w)]
    # plural device-type words read as the type: "insulin pumps" -> "insulin pump"
    words = [re.sub(r"(?<=[a-z]{3})s$", "", w) if w.endswith(("pumps", "monitors", "implants", "valves",
                                                                 "stents", "leads", "catheters", "meters",
                                                                 "sensors", "ventilators", "machines"))
             else w for w in words]
    return " ".join(words) or None


def _ranking(q: str, today: dt.date) -> Intent | None:
    sup = _SUPERLATIVE.search(q)
    metric = _first(_METRICS, q)
    if not sup or not metric or _NOT_RANKING.search(q):
        return None
    target = _first(_TARGETS, q)
    n = sup.group("n")
    top = int(n) if n and n.isdigit() else _NUMBER_WORDS.get(n or "", DEFAULT_TOP)
    if target == "year" and metric != "recalls":
        return None             # yearly totals of reports are not in the index yet
    yf, yt = parse_years(q, today)
    rc = _CLASS.search(q)
    used = [_SUPERLATIVE.pattern, dict(_METRICS)[metric], *(p for _, p in _TARGETS), _CLASS.pattern,
            r"\b(?:in|since|after|before|from|between|during)\b"]
    category = _first(_CATEGORIES, q) if metric == "recalls" else None
    if category:
        used.append(dict(_CATEGORIES)[category])
    return Intent(RANKING, target=target or "device", metric=metric, top_n=max(1, min(top, MAX_TOP)),
                  recall_class=_CLASS_NAMES[rc.group(1)] if rc and metric == "recalls" else None,
                  category=category, year_from=yf, year_to=yt, scope=_scope(q, used),
                  rule=f"ranking:{metric}")


def _recall_list(q: str, today: dt.date) -> Intent | None:
    if not _RECALL_WORD.search(q) or not _COUNT_ASK.search(q):
        return None
    rc = _CLASS.search(q)
    category = _first(_CATEGORIES, q)
    yf, yt = parse_years(q, today)
    if not (rc or category or yf or yt):
        return None              # "Was the Omnipod recalled?" stays with the device answer
    used = [_RECALL_WORD.pattern, _COUNT_ASK.pattern, _CLASS.pattern,
            r"\b(?:in|since|after|before|from|between|during|were|was|there|by|of|for)\b"]
    if category:
        used.append(dict(_CATEGORIES)[category])
    return Intent(RECALL_LIST, recall_class=_CLASS_NAMES[rc.group(1)] if rc else None,
                  category=category, year_from=yf, year_to=yt, scope=_scope(q, used),
                  rule="recall_list")


# A PMA number in the question ("What is P970003?", "p970003/s002"): answered from the search
# index. The pattern is the search box's (device_search.normalize.PMA_NUMBER). N numbers (old
# PMAs, N18286) only next to the word PMA, so model numbers are left alone.
_PMA_N_NUMBER = re.compile(r"\bpma\b.*?\b(n\d{4,6})\b|\b(n\d{4,6})\b.*?\bpma\b")
# Other submission numbers (no data here; the answer names the kind and FDA's database): 510(k)
# K123456 and De Novo DEN123456 anywhere; HDE H123456 only next to "hde" (H + 6 digits is also
# a common catalog number shape).
_OTHER_NUMBER = re.compile(r"\b(k\d{6}|den\d{6})\b")
_HDE_NUMBER = re.compile(r"\bhde\b.*?\b(h\d{6})\b|\b(h\d{6})\b.*?\bhde\b")


def _pma_lookup(q: str) -> Intent | None:
    # "How many deaths for devices approved under P150033?", "K123456 recalls": the question is
    # about reports or recalls, not the number; the router answers it, as without a number
    if _first(_METRICS, q):
        return None
    number = next((m.group(1) for m in PMA_NUMBER.finditer(q) if m.group(1)[0] == "p"), None)
    if number is None:
        n = _PMA_N_NUMBER.search(q)
        number = (n.group(1) or n.group(2)) if n else None
    if number is None:
        o = _OTHER_NUMBER.search(q)
        h = None if o else _HDE_NUMBER.search(q)
        number = o.group(1) if o else ((h.group(1) or h.group(2)) if h else None)
    return Intent(PMA_LOOKUP, scope=number.upper(), rule="pma_number") if number else None


def detect(question: str, today: dt.date | None = None) -> Intent | None:
    """The question's intent, or None (the router's labels then decide, as before). Pure."""
    q = _norm(question)
    if not q:
        return None
    today = today or dt.date.today()
    gl = _glossary(q)
    if gl:
        return gl
    if _JUDGEMENT.search(q):
        return None
    # A submission number answers the question only when nothing else does: "compare P150033
    # and P160054" or "K123456 recalls" keep their compare / recall-list intent.
    if _COMPARE.search(q):
        return Intent(COMPARE, metric=_first(_METRICS, q), rule="compare")
    other = (_ranking(q, today) or _recall_list(q, today)) if _years_ok(q) else None
    return other or _pma_lookup(q)


def intents_fingerprint() -> str:
    """12 hex of a hash over this module's source: every pattern, table and rule above (also the
    year parsing and the scope words), so any change to what is detected changes it. Recorded in
    each answer."""
    return hashlib.sha1(pathlib.Path(__file__).read_bytes()).hexdigest()[:12]
