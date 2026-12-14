"""Tests for the chatbot's premarket answers (PMA data, 2026-12): the premarket section of a device
answer, the PMA number lookup and its follow-ups. Fake router, index and BigQuery client: no cost."""
import datetime as dt

import pytest

from answer import intents, pipeline, render, suggestions, templates
from device_search import search
from query_layer import summary
from tests import test_answer as ta
from tests import test_query_layer as tq

TODAY = dt.date(2026, 12, 13)
PMA_REC = {
    "pma": {"pma_number": "P970003", "device_name": "PACEMAKER", "applicant": "ACME MEDICAL",
            "decision_code": "APPR", "decision_date": "1997-06-01", "supplements": 120},
    "decisions": [], "decisions_total": 121,
    "devices": [{"entity_id": f"dev:{i}", "title": f"Pacer {i}", "subtitle": "", "reports": 10 - i,
                 "recalls": 0} for i in range(5)],
    "devices_total": 5,
}


def premarket_facts(rows, kind="device"):
    """A device_summary() result with only the premarket part."""
    return {"entity": {"type": kind, "id": "x", "found": True},
            "premarket": summary.summarize_premarket(kind, rows)}


# ── the premarket section ─────────────────────────────────────────────────────

def test_premarket_lists_pmas_with_decision_and_others_by_kind():
    lines = render.premarket(premarket_facts(tq.PREMARKET_ROWS))
    assert lines[0].startswith("**Premarket approval and clearance:** 2 premarket submissions")
    assert lines[1].startswith("- PMA P970003 (PACEMAKER): approved 1997-06-01, 120 supplements")
    assert "the GUDID records name S050" in lines[1]
    assert lines[2] == "- 510(k) K123456."
    assert lines[-1] == templates.PREMARKET_NOTE


def test_premarket_without_submissions_says_so_and_keeps_the_note():
    lines = render.premarket(premarket_facts([], "product_code"))
    assert lines == [templates.PREMARKET_NONE["product_code"], templates.PREMARKET_NOTE]


def test_premarket_without_the_table_says_not_available():
    assert render.premarket(premarket_facts(None)) == [templates.PREMARKET_UNAVAILABLE]


def test_premarket_lists_at_most_five_then_more():
    rows = [{**tq.PREMARKET_ROWS[1], "submission_number": f"K{i:06d}", "total": 9, "pma_total": 0}
            for i in range(9)]
    lines = render.premarket(premarket_facts(rows))
    assert sum(line.startswith("- 510(k)") for line in lines) == render.PREMARKET_SHOWN
    assert "- …and 4 more." in lines


def test_premarket_pma_missing_from_the_fda_data_is_said_plainly():
    row = {**tq.PREMARKET_ROWS[0], "in_fda_data": False, "total": 1}
    lines = render.premarket(premarket_facts([row]))
    assert lines[1] == "- PMA P970003: not in the FDA PMA data this service holds."


def test_premarket_question_end_to_end_adds_the_section_after_recalls():
    rows = {**ta.ROWS, "premarket": tq.PREMARKET_ROWS}
    out = ta.make_bot(["recalls", "premarket"], rows=rows)[0].answer(
        "Was the DreamStation recalled and was it FDA approved?")
    assert out["status"] == "answered"
    assert ta.kinds(out)[:3] == ["headline", "recalls", "premarket"]
    assert "PMA P970003" in out["text"]


def test_rendered_premarket_text_never_judges():
    texts = (render.premarket(premarket_facts(tq.PREMARKET_ROWS))
             + render.premarket(premarket_facts([], "manufacturer"))
             + render.pma_record("P970003", PMA_REC) + render.pma_record("P999999", None))
    for text in texts:
        assert not ta._banned_in(text), text


# ── the PMA number lookup ─────────────────────────────────────────────────────

def test_pma_record_names_three_devices_then_more():
    lines = render.pma_record("P970003", PMA_REC)
    assert lines[0].startswith("**PMA P970003 (PACEMAKER):** Approved 1997-06-01, applicant ACME MEDICAL.")
    assert "5 devices cite it in their GUDID records: Pacer 0, Pacer 1, Pacer 2 and 2 more." in lines[0]
    assert lines[-1] == templates.PREMARKET_NOTE


def test_an_applicant_ending_in_a_full_stop_gets_one_full_stop():
    rec = {**PMA_REC, "pma": {**PMA_REC["pma"], "applicant": "LivaNova USA, Inc."}}
    line = render.pma_record("P970003", rec)[0]
    assert "applicant LivaNova USA, Inc. " in line and ".." not in line


def test_pma_record_not_found():
    assert render.pma_record("P999999", None) == [templates.PMA_NOT_FOUND.format(number="P999999")]


@pytest.mark.parametrize("question,number", [
    ("What is P970003?", "P970003"),
    ("tell me about pma p970003/s002", "P970003"),
    ("PMA P970003 S050", "P970003"),
])
def test_a_pma_number_is_a_lookup(question, number):
    got = intents.detect(question, TODAY)
    assert got is not None and got.kind == intents.PMA_LOOKUP and got.scope == number


# The same written forms the search box reads (test_pma_search.test_pma_number_is_read_...)
PMA_FORMS = [("P150033/S003/A001", "P150033"), ("P150033 supplement 3", "P150033"),
             ("PMA P150033", "P150033"), ("p150033s003", "P150033"), ("P150033 S003", "P150033")]


@pytest.mark.parametrize("text,number", PMA_FORMS)
def test_chat_and_search_box_read_the_same_pma_forms(text, number):
    from device_search.search import DeviceIndex
    assert DeviceIndex.pma_number(text) == number
    got = intents.detect(f"what is {text}", TODAY)
    assert got is not None and got.kind == intents.PMA_LOOKUP and got.scope == number


@pytest.mark.parametrize("question,kind", [
    ("How many deaths for devices approved under P150033?", None),   # router: a count question
    ("K123456 recalls", None),
    ("compare P150033 and P160054", intents.COMPARE),
])
def test_a_number_inside_another_question_does_not_take_it_over(question, kind):
    got = intents.detect(question, TODAY)
    assert (got.kind if got else None) == kind


@pytest.mark.parametrize("question", ["Is P970003 safe?", "What is a PMA?", "What is product code LZG?"])
def test_judgement_glossary_and_other_codes_are_not_a_lookup(question):
    got = intents.detect(question, TODAY)
    assert got is None or got.kind != intents.PMA_LOOKUP


class PmaIndex(ta.FakeIndex):
    """The fake index with a PMA table holding P970003."""

    def __init__(self):
        super().__init__(None)
        self.looked_up = []

    def pma_record(self, number):
        self.looked_up.append(number)
        return PMA_REC if number == "P970003" else None


def pma_bot(labels=()):
    index = PmaIndex()
    client = tq.FakeClient(rows=ta.ROWS)
    return pipeline.Chatbot(ta.FakeRouter(list(labels)), index, tq.backend(client)), client, index


def test_pma_lookup_answers_from_the_index_without_bigquery():
    bot, client, index = pma_bot()
    out = bot.answer("What is P970003?")
    assert out["status"] == "pma" and index.looked_up == ["P970003"]
    assert out["pma"] == {"pma_number": "P970003", "device_name": "PACEMAKER"}
    assert "pma" in ta.kinds(out) and client.calls == []


def test_unknown_pma_number_is_not_found():
    out = pma_bot()[0].answer("What is P999999?")
    assert out["status"] == "not_found" and out["pma"] is None


def test_pma_lookup_is_never_used_on_advice():
    bot, _, index = pma_bot(["out_of_scope"])
    out = bot.answer("PMA P970003, should i stop using it")
    assert out["status"] != "pma" and index.looked_up == []


# ── suggestions ───────────────────────────────────────────────────────────────

def test_pma_answer_follow_ups_are_the_two_glossary_questions():
    out = {"status": "pma", "entities": []}
    got = [s["text"] for s in suggestions.follow_ups(out, None, router=None, today=TODAY)]
    assert got == [templates.SUGGEST_TERMS["pma_supplement"], templates.SUGGEST_TERMS["pma_vs_510k"]]


def test_premarket_follow_up_comes_after_problems_and_recalls():
    out = {"status": "answered", "run_queries": ["problems", "recalls"],
           "entities": [{"found": True, "type": "manufacturer", "id": "m:1", "title": "Acme"}]}
    got = [s["text"] for s in suggestions.follow_ups(out, None, router=None, today=TODAY)]
    assert got == ["Was Acme FDA approved or cleared?", "Show example reports for Acme"]


# ── 510(k), De Novo and HDE numbers (no records here) ──────────────────────────

@pytest.mark.parametrize("question,number", [
    ("K213456", "K213456"), ("k190288?", "K190288"), ("DEN180044", "DEN180044"),
    ("what is hde h990014", "H990014"), ("H990014 hde approval", "H990014"),
])
def test_other_submission_numbers_are_a_lookup(question, number):
    got = intents.detect(question, TODAY)
    assert got is not None and got.kind == intents.PMA_LOOKUP and got.scope == number


@pytest.mark.parametrize("question", ["catalog number H749392", "K2134567", "is K213456 safe?"])
def test_lookalike_numbers_and_judgements_are_not_a_lookup(question):
    got = intents.detect(question, TODAY)
    assert got is None or got.kind != intents.PMA_LOOKUP


@pytest.mark.parametrize("number,kind,url", [
    ("K213456", "510(k)", "cfpmn/pmn.cfm?ID=K213456"),
    ("DEN180044", "De Novo", "cfpmn/denovo.cfm?ID=DEN180044"),
    ("H990014", "HDE", "cfhde/hde.cfm?id=H990014"),
])
def test_other_number_names_its_kind_and_fda_page(number, kind, url):
    text = render.other_number(number)
    assert text.startswith(f"**{kind} {number}:**") and text.endswith(url)
    assert not ta._banned_in(text)


def test_a_510k_number_is_answered_without_the_index_or_bigquery():
    bot, client, index = pma_bot()
    out = bot.answer("K213456")
    assert out["status"] == "premarket_number" and index.looked_up == [] and client.calls == []
    assert ta.kinds(out) == ["premarket_number"] and "510(k)" in out["text"]


def test_other_number_follow_ups_explain_that_kind():
    out = {"status": "premarket_number", "entities": [], "intent": {"scope": "DEN180044"}}
    got = [s["text"] for s in suggestions.follow_ups(out, None, router=None, today=TODAY)]
    assert got == [templates.SUGGEST_TERMS["de_novo"], templates.SUGGEST_TERMS["pma_vs_510k"]]


# ── a PMA number inside another question (2026-12-14 preview re-test) ────────
# Before: "How many deaths for devices approved under P150033?" and "compare P150033 and
# P160054" ended in "couldn't find". Now the number stands for the site devices that cite it.

def _rec(number, devices):
    return {**PMA_REC, "pma": {**PMA_REC["pma"], "pma_number": number}, "devices": devices,
            "devices_total": len(devices)}


ONE = [{"entity_id": ta.DEV, "title": "DreamStation", "subtitle": "Respironics", "reports": 30356,
        "recalls": 2}]
OTHER = [{"entity_id": "dev:other", "title": "AirSense 10", "subtitle": "ResMed", "reports": 900,
          "recalls": 0}]
RECORDS = {"P970001": _rec("P970001", ONE), "P970002": _rec("P970002", OTHER),
           "P970003": PMA_REC, "P970009": _rec("P970009", [])}


class PmaNumberIndex(ta.FakeIndex):
    """The device search finds nothing (it cannot read a PMA number); the PMA table can."""

    def __init__(self):
        super().__init__(search.Resolution("none", [], "under p970001"))

    def pma_record(self, number):
        return RECORDS.get(number)


def number_bot(labels=("counts",)):
    client = tq.FakeClient(rows=ta.ROWS)
    return pipeline.Chatbot(ta.FakeRouter(list(labels)), PmaNumberIndex(), tq.backend(client))


def test_a_count_question_with_a_pma_number_answers_for_its_device():
    out = number_bot().answer("How many deaths for devices approved under P970001?")
    assert out["status"] == "answered", out["text"]
    assert "DreamStation" in out["text"] and "couldn't find" not in out["text"]
    assert out["search"]["status"] == "resolved"


def test_a_pma_number_with_several_devices_asks_which_one():
    out = number_bot().answer("How many deaths for devices approved under P970003?")
    assert out["status"] == "ambiguous" and "couldn't find" not in out["text"]
    assert all(f"Pacer {i}" in out["text"] for i in range(3))   # top 3 by reports


def test_compare_two_pma_numbers_asks_for_the_one_with_several_devices():
    out = number_bot().answer("compare P970001 and P970003")
    assert out["status"] == "ambiguous" and "Pacer 0" in out["text"]
    assert "couldn't find" not in out["text"]


def test_compare_two_pma_numbers_with_one_device_each_compares_them():
    out = number_bot().answer("compare P970001 and P970002")
    assert out["search"]["status"] == "several" and "couldn't find" not in out["text"]
    assert [e["id"] for e in out["entities"]] == [ta.DEV, "dev:other"]


def test_a_pma_number_no_site_device_cites_gets_the_pma_record():
    out = number_bot().answer("How many deaths for devices approved under P970009?")
    assert out["status"] == "pma" and out["pma"]["pma_number"] == "P970009"


def test_an_unknown_pma_number_inside_a_question_says_it_is_not_in_the_pma_data():
    out = number_bot().answer("How many deaths for devices approved under P999999?")
    assert out["status"] == "not_found" and "P999999" in out["text"]


# ── the PMA number before the device search (2026-12-14 preview, c204689) ────
# The typo-tolerant device search matched P numbers to unrelated model numbers at 0.92:
# "Is P150033 safe for me?" answered for a face mask, "compare P180008 and P170011" asked
# about a hip system. The number is now read first; the device search is not asked.

FACE_MASK = ta.hit(eid="dev:mask", title="Protect U Guard Earloop Face Mask", subtitle="Acme",
                   reports=0)


class LooseMatchIndex(PmaNumberIndex):
    """The device search 'finds' an unrelated device for any P number, as the real one did."""

    def __init__(self):
        super().__init__()
        self.resolution = search.Resolution("resolved", [FACE_MASK], "p970001")
        self.searched = []

    def resolve(self, question):
        self.searched.append(question)
        return self.resolution


def loose_bot(labels=("counts",)):
    client = tq.FakeClient(rows=ta.ROWS)
    index = LooseMatchIndex()
    return pipeline.Chatbot(ta.FakeRouter(list(labels)), index, tq.backend(client)), index


@pytest.mark.parametrize("question,status,device", [
    ("How many deaths for devices approved under P970001?", "answered", "DreamStation"),
    ("Is P970001 safe for me?", "answered", "DreamStation"),
    ("How many deaths for devices approved under P970003?", "ambiguous", "Pacer 0"),
])
def test_a_pma_number_is_read_before_the_device_search(question, status, device):
    bot, index = loose_bot()
    out = bot.answer(question)
    assert out["status"] == status and device in out["text"], out["text"]
    assert "Face Mask" not in out["text"] and index.searched == []


def test_two_pma_numbers_are_compared_without_the_device_search():
    bot, index = loose_bot()
    out = bot.answer("compare P970001 and P970002")
    assert [e["id"] for e in out["entities"]] == [ta.DEV, "dev:other"]
    assert "Face Mask" not in out["text"] and index.searched == []


def test_a_refused_question_with_an_uncited_pma_number_is_never_matched_loosely():
    """No site device cites P970009 and the question is not plain (a guardrail rule or the
    classifier refused it): no PMA answer, and no loose device match either."""
    bot, index = loose_bot(["medical_refusal"])
    out = bot.answer("Should I get the device approved under P970009?")
    assert out["status"] != "pma" and out["pma"] is None
    assert "Face Mask" not in out["text"] and index.searched == []


def test_a_question_without_a_pma_number_still_uses_the_device_search():
    bot, index = loose_bot()
    out = bot.answer("How many deaths has the face mask had?")
    # the fake database returns DreamStation rows for any device: check the device chosen
    assert index.searched and [e["id"] for e in out["entities"]] == ["dev:mask"]
