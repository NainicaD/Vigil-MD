"""Tests for answer/suggestions.py: starters and follow-ups, each checked before it is shown."""
import datetime as dt
import pathlib
import types

import pytest

from answer import intents, pipeline, suggestions as SG, templates
from tests import test_answer as ta
from tests import test_rankings as tr

TODAY = dt.date(2026, 12, 2)


class Router:
    """Answers everything, except the texts it is told to refuse."""

    def __init__(self, refuse=()):
        self.refuse, self.seen = set(refuse), []

    def classify(self, text):
        self.seen.append(text)
        bad = text in self.refuse
        return {"reply_kind": "medical_refusal" if bad else None, "out_of_scope": bad, "rule_hits": []}


class Index:
    """The ranking test index plus a device search that answers "several" for comparisons."""

    def __init__(self, con, several=None):
        self.con, self.several = con, several or {}

    def resolve(self, text):
        ids = self.several.get(text)
        return types.SimpleNamespace(status="several" if ids else "none",
                                     matches=[types.SimpleNamespace(entity_id=i) for i in ids or []])


@pytest.fixture
def con(tmp_path):
    return tr._index(tmp_path)


# ── fixed texts ───────────────────────────────────────────────────────────────

def test_every_glossary_suggestion_is_read_back_as_its_term():
    for term, text in templates.SUGGEST_TERMS.items():
        got = intents.detect(text, TODAY)
        assert got is not None and got.kind == intents.GLOSSARY and got.term == term, (term, text)
    assert set(templates.SUGGEST_TERMS) == set(intents.GLOSSARY_TERMS)
    for term, nexts in SG.GLOSSARY_NEXT.items():
        assert term in intents.GLOSSARY_TERMS
        assert all(n in intents.GLOSSARY_TERMS or n in ("ranking", "recall_ranking") for n in nexts)


def test_starter_rankings_are_read_back_as_rankings():
    for key in ("ranking_start", "recall_ranking_start"):
        got = intents.detect(templates.SUGGEST[key].format(year=2025), TODAY)
        assert got is not None and got.kind == intents.RANKING, key


def test_suggestions_never_judge_or_advise():
    for text in [*templates.SUGGEST.values(), *templates.SUGGEST_TERMS.values()]:
        assert not ta._banned_in(text), text


# ── starters ──────────────────────────────────────────────────────────────────

def test_starters_offer_one_question_per_kind(con):
    index = Index(con, several={"Compare PumpA and PumpB": ["dev:pumpA", "dev:pumpB"]})
    got = SG.starters(index, Router(), today=TODAY)
    texts = [s["text"] for s in got]
    assert texts[0] == "How many reports does SleepBox have?"            # the most reports, a real name
    assert got[0]["entity"] == {"entity_type": "device", "entity_id": "dev:cpap"}
    assert "Which insulin pumps had the most death reports in 2025?" in texts
    assert "Which companies had the most Class I recalls in 2025?" in texts
    assert "What is a Class I recall?" in texts and len(got) <= 5


def test_a_device_pages_starters_carry_its_entry(con):
    got = SG.starters(Index(con), Router(), entity=("device", "dev:pumpA"), title="PumpA", today=TODAY)
    assert [s["text"] for s in got] == ["How many reports does PumpA have?", "What problems are reported for PumpA?",
                                        "Has PumpA been recalled?", "Show example reports for PumpA"]
    assert all(s["entity"] == {"entity_type": "device", "entity_id": "dev:pumpA"} for s in got)


def test_a_suggestion_the_router_would_refuse_is_dropped(con):
    text = "Which insulin pumps had the most death reports in 2025?"
    got = SG.starters(Index(con), Router(refuse={text}), today=TODAY)
    assert text not in [s["text"] for s in got] and len(got) >= 3


def test_a_comparison_is_offered_only_when_the_search_finds_both(con):
    assert not [s for s in SG.starters(Index(con), Router(), today=TODAY) if s["text"].startswith("Compare")]


def test_placeholder_and_generic_names_are_never_suggested(con):
    for s in SG.starters(Index(con), Router(), today=TODAY):
        assert "NA" not in s["text"].split() and "VENTILATOR" not in s["text"]


def test_peer_is_the_device_with_the_most_shared_product_codes(con):
    # PumpA (LZG) and PumpB (LZG, PKU) share half of their codes; NA (LZG) too but has no real name
    assert SG.peer(Index(con), "dev:pumpA") == ("dev:pumpB", "PumpB")
    assert SG.peer(Index(con), "dev:cpap") is None            # VENTILATOR shares BZD but is a generic name


# ── follow-ups ────────────────────────────────────────────────────────────────

def test_after_a_device_answer_the_facts_not_asked_yet_and_a_comparison(con):
    index = Index(con, several={"Compare PumpA and PumpB": ["dev:pumpA", "dev:pumpB"]})
    out = {"status": "answered", "run_queries": ["counts"],
           "entities": [{"type": "device", "id": "dev:pumpA", "title": "PumpA", "found": True}]}
    got = SG.follow_ups(out, index, Router(), TODAY)
    assert [s["text"] for s in got] == ["What problems are reported for PumpA?", "Has PumpA been recalled?",
                                        "Compare PumpA and PumpB"]
    assert got[0]["entity"]["entity_id"] == "dev:pumpA" and got[2]["entity"] is None


def test_after_a_ranking_the_first_named_row_and_another_measure(con):
    out = tr.ask(con, "Which insulin pumps had the most deaths in 2025?")      # first row: Unnamed device
    got = SG.follow_ups(out, Index(con), Router(), TODAY)
    assert got[0] == {"text": "How many reports does PumpA have?", "entity": {"entity_type": "device", "entity_id": "dev:pumpA"}}
    assert got[1]["text"] == "Which devices had the most injury reports in 2025 among insulin pumps?"
    again = intents.detect(got[1]["text"], TODAY)
    assert (again.kind, again.metric, again.scope, again.year_from) == ("ranking", "injuries", "insulin pump", 2025)


def test_after_a_glossary_answer_related_terms():
    got = SG.follow_ups({"status": "glossary", "intent": {"kind": "glossary", "term": "class_1"}}, None, Router(), TODAY)
    assert [s["text"] for s in got] == ["What is a Class II recall?", "Which companies had the most Class I recalls in 2025?"]


def test_after_a_question_the_bot_could_not_place_two_starters(con):
    got = SG.follow_ups({"status": "unclear"}, Index(con), Router(), TODAY)
    assert len(got) == 2 and got[0]["text"].startswith("How many reports does")


def test_every_answer_gets_suggestions_and_a_failure_never_breaks_it(monkeypatch):
    bot = ta.make_bot(["counts"])[0]
    out = bot.answer("How many deaths has the DreamStation had?")
    assert out["status"] == "answered" and isinstance(out["suggestions"], list) and out["suggestions"]
    monkeypatch.setattr(SG, "follow_ups", lambda *a, **k: 1 / 0)
    out = bot.answer("How many deaths has the DreamStation had?")
    assert out["status"] == "answered" and out["suggestions"] == []


# ── the real router ───────────────────────────────────────────────────────────

MODEL = pathlib.Path(pipeline.DEFAULT_MODEL_DIR)


@pytest.mark.skipif(not (MODEL / "meta.json").exists(), reason="no router model here (CI trains it elsewhere)")
def test_the_champion_router_answers_every_fixed_suggestion():
    from query_router.predict import QueryRouter
    try:
        router = QueryRouter.load(MODEL)
    except Exception as e:                                   # noqa: BLE001 (other rules, missing extras)
        pytest.skip(f"router not loadable here: {e}")
    # glossary: answered unless a guardrail rule fires (the pipeline's glossary_over_model)
    refused = [t for t in templates.SUGGEST_TERMS.values() if not SG._router_ok(router, t, intents.GLOSSARY)]
    texts = [templates.SUGGEST["ranking_start"].format(year=2025),
             templates.SUGGEST["recall_ranking_start"].format(year=2025)]
    texts += [templates.SUGGEST[k].format(name=n) for k in ("counts", "problems", "recalls", "narratives", "identity")
              for n in ("DreamStation", "Omnipod 5 Pod", "product code LZG", "MEDTRONIC MINIMED")]
    refused += [t for t in texts if not SG._router_ok(router, t)]
    assert refused == [], refused


def test_a_glossary_suggestion_follows_the_pipelines_rule():
    flagged = type("R", (), {"classify": lambda self, t: {"reply_kind": "medical_refusal", "out_of_scope": True,
                                                         "rule_hits": []}})()
    ruled = type("R", (), {"classify": lambda self, t: {"reply_kind": "medical_refusal", "out_of_scope": True,
                                                       "rule_hits": ["should_i"]}})()
    assert SG._router_ok(flagged, "What is MAUDE?", intents.GLOSSARY) is True     # classifier alone
    assert SG._router_ok(ruled, "What is MAUDE?", intents.GLOSSARY) is False      # a rule hit
    assert SG._router_ok(flagged, "How many reports does X have?") is False



def test_a_recall_firm_without_a_company_page_is_not_suggested(con):
    # recall rankings list recall firms; "tandem diabetes care" has no manufacturer entry here
    out = tr.ask(con, "Rank insulin pump makers by number of recalls.")
    assert [r["entity_id"] for r in out["ranking"]["rows"]] == ["medtronic minimed", "tandem diabetes care"]
    got = SG.follow_ups(out, Index(con), Router(), TODAY)
    assert all((s["entity"] or {}).get("entity_id") != "tandem diabetes care" for s in got)
    assert got[0]["entity"] == {"entity_type": "manufacturer", "entity_id": "medtronic minimed"}


def test_starters_are_built_once_per_index_and_day(con):
    index, router = Index(con), Router()
    SG.starters(index, router, today=TODAY)
    n = len(router.seen)
    SG.starters(index, router, today=TODAY)
    assert len(router.seen) == n                                      # kept, not rebuilt
    SG.starters(index, router, today=dt.date(2027, 1, 2))
    assert len(router.seen) > n                                       # a new day: rebuilt (names 2026)


@pytest.mark.parametrize("name, ok", [
    ("Dexcom G7 GSS (161)", False), ("Dexcom G7 GSS (1)", False), ("Pump ( 2 )", False),
    ("Dexcom G7 GSS", True), ("Pump (Model X) 2", True), ("MiniMed 780G", True),
    ("FreeStyle Libre (Reader)", True), ("Lead 5076 (52 cm)", True),
])
def test_variant_names_ending_in_a_bracketed_number_are_not_suggested(name, ok):
    # GUDID variants such as "Dexcom G7 GSS (161)" read like codes in an example question
    assert SG._ok_name(name) is ok
