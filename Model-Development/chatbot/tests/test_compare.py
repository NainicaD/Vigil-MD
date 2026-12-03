"""Tests for answer/compare.py and comparisons in the chatbot (no BigQuery: fake client)."""
import pytest

from answer import compare, pipeline, templates
from device_search import search
from tests import test_answer as ta


def facts(eid, title, reports, deaths, injuries, malfunctions, recalls, kind="device", codes=("BZD",),
          model=0, possible=0, problem="Noise", years=(2023, 2025), subtitle="Co"):
    return {"entity": {"type": kind, "id": eid, "found": True, "title": title, "subtitle": subtitle,
                       "product_codes": list(codes)},
            "counts": {"total_reports": reports, "model_reports": model, "possible_reports": possible,
                       "by_event_type": {"Death": deaths, "Injury": injuries, "Malfunction": malfunctions},
                       "by_year": {y: {"Malfunction": 1} for y in years}},
            "problems": {"device": [{"term": problem, "reports": 3}] if problem else [], "patient": []},
            "recalls": {"total": recalls, "shown": []}}


A = facts("dev:a", "DreamStation", 1000, 12, 40, 900, 4, model=300)
B = facts("dev:b", "AirSense 10", 400, 3, 40, 350, 1, problem=None, years=(2024,))


def test_table_has_entries_as_columns_and_facts_as_rows():
    t = compare.table([A, B])
    assert [c["title"] for c in t["columns"]] == ["DreamStation", "AirSense 10"]
    rows = {r["key"]: r["values"] for r in t["rows"]}
    assert rows["reports"] == [1000, 400] and rows["deaths"] == [12, 3] and rows["recalls"] == [4, 1]
    assert rows["matched"] == [300, 0] and "possible" not in rows        # no possible matches: no row
    assert rows["top_problem"] == ["Noise", None] and rows["years"] == ["2023–2025", "2024"]


def test_difference_lines_say_which_count_is_larger_never_which_is_better():
    lines = compare.difference_lines(compare.table([A, B]), metric="deaths")
    assert lines[0] == "DreamStation has more death reports than AirSense 10 (12 vs 3)."
    assert "DreamStation and AirSense 10 have the same number of injury reports (40)." in lines
    for line in lines:
        assert not ta._banned_in(line), line


def test_three_entries_are_ordered():
    c = facts("dev:c", "Luna", 50, 20, 1, 20, 0)
    lines = compare.difference_lines(compare.table([A, B, c]))
    assert lines[0] == "Luna has the most death reports (20), then DreamStation (12), AirSense 10 (3)."


def test_render_lists_each_fact_and_ends_with_the_notes():
    text = compare.render(compare.table([A, B]), [A, B])
    assert text.startswith(templates.COMPARE_TITLE)
    assert "- **Death reports:** DreamStation 12 · AirSense 10 3" in text
    assert "- **Most reported device problem:** DreamStation Noise · AirSense 10 –" in text
    assert text.endswith(templates.COMPARE_NOTE) and templates.COMPARE_CODES_DIFFER not in text
    assert not ta._banned_in(text)


def test_different_product_codes_and_kinds_get_a_note():
    other = facts("dev:x", "MiniMed", 10, 1, 1, 8, 0, codes=("LZG",))
    assert templates.COMPARE_CODES_DIFFER in compare.render(compare.table([A, other]), [A, other])
    company = facts("respironics", "RESPIRONICS", 5000, 50, 100, 4000, 30, kind="manufacturer", codes=())
    text = compare.render(compare.table([A, company]), [A, company])
    assert templates.COMPARE_KINDS_DIFFER in text and "Matched by device details" in text


# ── in the chatbot ────────────────────────────────────────────────────────────

def two_hits():
    return search.Resolution("several", [ta.hit(), ta.hit("dev:2", "AirSense 10", "ResMed", 10)],
                             "dreamstation vs airsense")


def test_compare_question_gets_one_table_instead_of_stacked_counts():
    bot, client, _ = ta.make_bot(["counts", "recalls"], resolution=two_hits())
    out = bot.answer("Compare deaths for the DreamStation vs the AirSense 10")
    kinds = [s["kind"] for s in out["sections"]]
    assert kinds.count("headline") == 2 and kinds.count("compare") == 1
    assert "counts" not in kinds and "recalls" not in kinds             # in the table instead
    sec = next(s for s in out["sections"] if s["kind"] == "compare")
    assert [c["id"] for c in sec["table"]["columns"]] == [ta.DEV, "dev:2"]
    assert out["intent_used"] is True and out["status"] == "answered"
    n_queries_compare = len([c for c in client.calls if not c[1].dry_run])
    bot2, client2, _ = ta.make_bot(["counts", "recalls"], resolution=two_hits())
    bot2.answer("How many deaths for the DreamStation and the AirSense 10")   # no compare intent
    assert n_queries_compare == len([c for c in client2.calls if not c[1].dry_run])  # no extra query


def test_one_named_entry_is_not_a_comparison():
    bot, _, _ = ta.make_bot(["counts"])
    out = bot.answer("Compare deaths for the DreamStation")
    assert "compare" not in [s["kind"] for s in out["sections"]] and out["intent_used"] is False
    assert "counts" in [s["kind"] for s in out["sections"]]


def test_a_compare_question_with_advice_keeps_todays_answer():
    bot, _, _ = ta.make_bot(["counts", "out_of_scope"], resolution=two_hits())
    out = bot.answer("DreamStation vs AirSense 10, which should I buy?")
    assert "compare" not in [s["kind"] for s in out["sections"]]
    assert any(s["kind"] == "medical_refusal" for s in out["sections"])


def test_without_two_found_entries_the_found_one_keeps_its_sections(monkeypatch):
    bot, _, _ = ta.make_bot(["counts"], resolution=two_hits())
    real = bot._entity_sections

    def one_missing(key, *a, **kw):
        res = real(key, *a, **kw)
        if key["entity_id"] == "dev:2":
            kw["collect"][-1]["entity"]["found"] = False
        return res
    monkeypatch.setattr(bot, "_entity_sections", one_missing)
    out = bot.answer("DreamStation vs AirSense 10")
    kinds = [s["kind"] for s in out["sections"]]
    assert "compare" not in kinds and "counts" in kinds
    assert kinds.index("counts") == kinds.index("headline") + 1            # right after its headline


def test_a_comparison_without_a_fact_word_is_compared_on_the_summary():
    bot, _, _ = ta.make_bot([], resolution=two_hits())
    out = bot.answer("DreamStation vs AirSense 10")
    assert pipeline.COMPARE_SUMMARY in out["rule_hits"]
    assert "compare" in [s["kind"] for s in out["sections"]]


def test_an_entry_the_search_cannot_settle_is_asked_about():
    ambiguous = search.Resolution("ambiguous", [ta.hit("dev:3", "AirSense 10 Filter", "Sunset", 5),
                                                ta.hit("dev:4", "AirSense 10 Tubing", "Sunset", 4)], "airsense 10")
    bot, _, _ = ta.make_bot([], resolution=ambiguous)
    out = bot.answer("DreamStation vs AirSense 10")
    assert out["status"] == "ambiguous"                     # "which one?", not "unclear"


def test_the_section_has_the_table_the_lines_and_the_notes_apart():
    sec = compare.section(compare.table([A, B]), [A, B], "deaths")
    assert sec["kind"] == "compare" and sec["title"] == templates.COMPARE_TITLE
    assert sec["differences"][0].startswith("DreamStation has more death reports")
    assert sec["notes"].endswith(templates.COMPARE_NOTE)
    assert sec["text"] == compare.render(sec["table"], [A, B], "deaths")
