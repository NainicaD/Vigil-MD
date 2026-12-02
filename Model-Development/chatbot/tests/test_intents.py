"""Tests for answer/intents.py: question types beyond the router's labels (fixed patterns)."""
import datetime as dt
import glob
import json
import pathlib

import pytest

from answer import intents as I

TODAY = dt.date(2026, 12, 2)
DATA = pathlib.Path(__file__).resolve().parents[1] / "data"


def detect(q):
    return I.detect(q, TODAY)


# ── glossary ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("q,term", [
    ("What is a Class I recall?", "class_1"),
    ("what's a class 2 recall", "class_2"),
    ("What does Class III mean?", "class_3"),
    ("what does UDI mean", "udi"),
    ("What does UDI stand for?", "udi"),
    ("what is a UDI-DI", "udi_di"),
    ("define product code", "product_code"),
    ("What is MAUDE?", "maude"),
    ("what is GUDID", "gudid"),
    ("What is an adverse event report?", "adverse_event"),
    ('what does "matched by device details" mean?', "matched"),
    ("what is a possible match?", "possible_match"),
    ("What is an enforcement report?", "enforcement"),
    ("What's the difference between a Class I and a Class II recall?", "recall_classes"),
    ("difference between a recall and an enforcement report", "enforcement"),
    ("What is the difference between an injury and a malfunction?", "adverse_event"),
    ("Hi, what is a recall?", "recall"),
])
def test_glossary_terms(q, term):
    i = detect(q)
    assert i is not None and i.kind == I.GLOSSARY and i.term == term, (q, i)


@pytest.mark.parametrize("q", [
    "What is the UDI for the Libre 3?",               # a specific device: identity answer
    "What is product code LZG?",                      # a specific code: identity answer
    "Was the Philips DreamStation recall Class I?",
    "What is the DreamStation?",
    "What's the recall class for the Tandem pump recall?",
])
def test_specific_entries_are_not_glossary_questions(q):
    i = detect(q)
    assert i is None or i.kind != I.GLOSSARY, (q, i)


# ── rankings ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("q,expected", [
    ("Which insulin pumps had the most deaths in 2025?",
     dict(target="device", metric="deaths", year_from=2025, year_to=2025, scope="insulin pump")),
    ("Which company has the most adverse event reports?", dict(target="manufacturer", metric="reports")),
    ("Rank insulin pump makers by number of recalls.",
     dict(target="manufacturer", metric="recalls", scope="insulin pump")),
    ("What's the most recalled device in the database?", dict(target="device", metric="recalls", scope=None)),
    ("What year had the most device recalls?", dict(target="year", metric="recalls")),
    ("Top 3 manufacturers by Class I recalls since 2022",
     dict(target="manufacturer", metric="recalls", top_n=3, recall_class="Class I", year_from=2022, year_to=None)),
    ("Which Medtronic devices have the most injury reports in the last 3 years?",
     dict(target="device", metric="injuries", year_from=2024, year_to=2026, scope="medtronic")),
    ("top 10 product codes by malfunctions", dict(target="product_code", metric="malfunctions", top_n=10)),
    ("top 50 devices by deaths", dict(top_n=I.MAX_TOP)),
])
def test_rankings(q, expected):
    i = detect(q)
    assert i is not None and i.kind == I.RANKING, (q, i)
    for k, v in expected.items():
        assert getattr(i, k) == v, (q, k, getattr(i, k))


@pytest.mark.parametrize("q", [
    "accu-chek combo - what goes wrong most often in the reports?",      # problems of one device
    "what problems get reported the most",
    "What are the top reasons for DreamStation recalls?",
    "Which year had the most reports for the DreamStation?",              # yearly report totals: not yet
    "How many deaths has the MiniMed 780G had?",
    "Has the number of Philips reports gone up or down over time?",
])
def test_not_rankings(q):
    i = detect(q)
    assert i is None or i.kind != I.RANKING, (q, i)


@pytest.mark.parametrize("q", [
    "Which pump is the safest?", "most dangerous implant", "Which CGM is the most reliable?",
    "what's the best insulin pump with the fewest deaths", "Is the t:slim better than the Omnipod?",
    "which pacemaker should I avoid, the one with the most recalls?", "worst devices by deaths",
])
def test_judgement_questions_get_no_intent(q):
    # the router refuses these; the patterns stand back as a second guard
    assert detect(q) is None, q


# ── recalls without a device ──────────────────────────────────────────────────

@pytest.mark.parametrize("q,expected", [
    ("How many Class I recalls were there in 2024?", dict(recall_class="Class I", year_from=2024, year_to=2024)),
    ("software recalls since 2022 - how many?", dict(category="software", year_from=2022, scope=None)),
    ("list labeling recalls from 2019 to 2021", dict(category="labeling", year_from=2019, year_to=2021)),
    ("Which Sigma Spectrum recalls were Class I?", dict(recall_class="Class I", scope="sigma spectrum")),
    ("how many recalls has Hologic had since 2017", dict(year_from=2017, scope="hologic")),
])
def test_recall_lists(q, expected):
    i = detect(q)
    assert i is not None and i.kind == I.RECALL_LIST, (q, i)
    for k, v in expected.items():
        assert getattr(i, k) == v, (q, k, getattr(i, k))


@pytest.mark.parametrize("q", ["Was the Omnipod recalled?", "Has the DreamStation been recalled?",
                               "Omnipod - recalled or not?"])
def test_a_recall_question_without_filters_stays_with_the_device_answer(q):
    assert detect(q) is None, q


# ── compare ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("q,metric", [
    ("Compare deaths for the WATCHMAN FLX vs the WATCHMAN FLX Pro", "deaths"),
    ("which has more device problems reported, BD Insyte catheter or Paragard", None),
    ("Omnipod 5 versus t:slim X2 recalls", "recalls"),
    ("DreamStation vs AirSense 10", None),
])
def test_compare(q, metric):
    i = detect(q)
    assert i is not None and i.kind == I.COMPARE and i.metric == metric, (q, i)


# ── years ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("q,years", [
    ("recalls in 2025", (2025, 2025)), ("since 2020", (2020, None)), ("after 2020", (2021, None)),
    ("before 2019", (None, 2018)), ("from 2020 to 2023", (2020, 2023)), ("between 2023 and 2020", (2020, 2023)),
    ("2019-2021", (2019, 2021)), ("this year", (2026, 2026)), ("last year", (2025, 2025)),
    ("the last 3 years", (2024, 2026)), ("past five years", (2022, 2026)),
    ("in 2031", (None, None)), ("in 1850", (None, None)), ("no year here", (None, None)),
])
def test_parse_years(q, years):
    assert I.parse_years(q, TODAY) == years


# ── whole question sets ───────────────────────────────────────────────────────

def _questions():
    """Every test question: the committed sets (marked _committed) and, if generated, the rest."""
    committed = sorted(glob.glob(str(DATA / "test" / "*.jsonl")))
    for f in committed + sorted(glob.glob(str(DATA / "generated" / "*.jsonl"))):
        for line in open(f, encoding="utf-8"):
            if line.strip():
                yield {**json.loads(line), "_committed": f in committed}


def test_every_existing_question_is_handled_without_error_and_judgements_get_none():
    # data/test/*.jsonl is in git (776 questions on 2026-12-02); data/generated/ is not (made by
    # query_router.generate, which CI runs after the tests), so it is swept only when present
    n = n_committed = 0
    for row in _questions():
        n += 1
        n_committed += row.get("_committed", False)
        i = detect(row["text"])
        if i is not None:
            assert i.kind in I.KINDS and i.top_n <= I.MAX_TOP
            if i.kind != I.GLOSSARY:
                assert not I._JUDGEMENT.search(I._norm(row["text"])), row["text"]
    assert n_committed >= 700 and n >= n_committed


def test_e2e_questions_keep_their_answers():
    # the end-to-end sets expect today's answers; an intent there would change them
    hits = [(row["text"], detect(row["text"]))
            for f in ("e2e_dev.jsonl", "e2e_prod.jsonl")
            for row in map(json.loads, open(DATA / "test" / f, encoding="utf-8"))]
    changed = [(q, i.kind) for q, i in hits if i is not None and i.kind != I.COMPARE]
    assert changed == [], changed


def test_fingerprint_is_stable_and_short():
    assert I.intents_fingerprint() == I.intents_fingerprint() and len(I.intents_fingerprint()) == 12



def test_the_fingerprint_covers_the_whole_module():
    import hashlib
    src = pathlib.Path(I.__file__).read_bytes()
    assert I.intents_fingerprint() == hashlib.sha1(src).hexdigest()[:12]



@pytest.mark.parametrize("q,years", [
    ("How many recalls in 2020 and 2021", (2020, 2021)), ("recalls in 2019, 2020 or 2021", (2019, 2021)),
    ("How many Class I recalls in the past year", (2025, 2026)), ("in the last 12 months", (2025, 2026)),
    ("between 2020 and 2023", (2020, 2023)),
])
def test_year_lists_and_the_past_year(q, years):
    assert I.parse_years(q, TODAY) == years


def test_years_with_a_gap_get_no_count_rather_than_a_wrong_range():
    assert I.detect("How many recalls in 2018 and 2021", TODAY) is None
    assert I.detect("How many recalls in 2020 and 2021", TODAY).kind == I.RECALL_LIST


@pytest.mark.parametrize("q", [
    "Rank insulin pump makers by safety record, most deaths first", "which implant is the least harmful",
    "Which pump should I pick, the one with fewest deaths?", "top rated insulin pumps by deaths",
])
def test_more_judgement_wording_gets_no_intent(q):
    assert I.detect(q, TODAY) is None, q
