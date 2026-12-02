"""Tests for answer/rankings.py: ranking answers from a small search index (no BigQuery)."""
import datetime as dt
import re
import sqlite3

import pytest

from answer import intents, pipeline, rankings, templates
from device_search import build_index as bi

TODAY = dt.date(2026, 12, 2)

# (id, kind, entity_id, title, subtitle, company_norm, product_codes, reports, deaths, injuries)
ENTITIES = [
    ("device|dev:pumpA", "device", "dev:pumpA", "PumpA", "MEDTRONIC MINIMED, INC.", "medtronic minimed", "LZG", 100, 9, 20),
    ("device|dev:pumpB", "device", "dev:pumpB", "PumpB", "Tandem Diabetes Care", "tandem diabetes care", "LZG,PKU", 50, 4, 5),
    ("device|dev:cpap", "device", "dev:cpap", "SleepBox", "Respironics, Inc.", "respironics", "BZD", 300, 2, 30),
    ("device|dev:app", "device", "dev:app", "PumpApp", "MEDTRONIC MINIMED, INC.", "medtronic minimed", "PKU", 40, 0, 1),
    ("device|dev:na", "device", "dev:na", "NA", "DEPUY (IRELAND)", "depuy ireland", "LZG", 70, 6, 3),
    ("device|dev:vent", "device", "dev:vent", "VENTILATOR", "Zoll Medical", "zoll medical", "BZD", 5, 0, 0),
    ("manufacturer|medtronic minimed", "manufacturer", "medtronic minimed", "MEDTRONIC MINIMED", "LZG, PKU",
     "medtronic minimed", "LZG,PKU", 140, 9, 21),
    ("manufacturer|respironics", "manufacturer", "respironics", "RESPIRONICS", "BZD", "respironics", "BZD", 300, 2, 30),
    ("product_code|LZG", "product_code", "LZG", "Product code LZG", "PumpA; PumpB", None, "LZG", 150, 13, 25),
    ("product_code|BZD", "product_code", "BZD", "Product code BZD", "SleepBox", None, "BZD", 300, 2, 30),
]
# (id, kind, year, reports, deaths, injuries, malfunctions)
YEARS = [
    ("device|dev:pumpA", "device", 2024, 60, 5, 10, 45), ("device|dev:pumpA", "device", 2025, 40, 4, 10, 26),
    ("device|dev:pumpB", "device", 2025, 50, 4, 5, 41), ("device|dev:cpap", "device", 2025, 300, 2, 30, 268),
    ("device|dev:app", "device", 2025, 40, 0, 1, 39), ("device|dev:na", "device", 2025, 70, 6, 3, 61),
    ("device|dev:vent", "device", 2025, 5, 0, 0, 5),
    ("manufacturer|medtronic minimed", "manufacturer", 2025, 140, 9, 21, 110),
    ("manufacturer|respironics", "manufacturer", 2025, 300, 2, 30, 268),
    ("product_code|LZG", "product_code", 2025, 150, 13, 25, 112), ("product_code|BZD", "product_code", 2025, 300, 2, 30, 268),
]
# (recall_number, class, date, status, product, firm, reason, root_cause, action, product_code, mfr_norm, category)
RECALLS = [
    ("Z-1", "Class I", "2024-03-01", "Terminated", "PumpA", "Medtronic MiniMed", "r", "Software design", "a", "LZG", "medtronic minimed", "Software"),
    ("Z-2", "Class II", "2025-05-01", "Ongoing", "PumpA", "Medtronic MiniMed", "r", "Design", "a", "LZG", "medtronic minimed", "Design"),
    ("Z-3", "Class I", "2025-06-01", "Ongoing", "PumpB", "Tandem", "r", "Software", "a", "LZG", "tandem diabetes care", "Software"),
    ("Z-4", "Class I", "2021-01-01", "Terminated", "SleepBox", "Philips Respironics", "r", "Component", "a", "BZD", "respironics", "Component or supplier"),
    ("Z-5", "Class I", "2021-02-01", "Terminated", "SleepBox", "Philips Respironics", "r", "Component", "a", "BZD", "respironics", "Component or supplier"),
]
LINKS = [("device|dev:pumpA", "Z-1"), ("device|dev:pumpA", "Z-2"), ("device|dev:pumpB", "Z-3"),
         ("device|dev:cpap", "Z-4"), ("device|dev:cpap", "Z-5"),
         # a placeholder and a generic brand, linked to recalls by a word in the recall text
         ("device|dev:na", "Z-1"), ("device|dev:na", "Z-2"), ("device|dev:na", "Z-3"),
         ("device|dev:vent", "Z-1"), ("device|dev:vent", "Z-4"), ("device|dev:vent", "Z-5")]


def _index(tmp_path, years=True):
    path = tmp_path / ("v5.sqlite" if years else "v4.sqlite")
    con = sqlite3.connect(path)
    con.executescript(bi.SCHEMA)
    if not years:
        con.execute("DROP TABLE entity_years")
    con.executemany("INSERT INTO entities (id, kind, entity_id, title, subtitle, title_words, other_words, "
                    "reports, deaths, injuries, product_codes, company_norm, data) "
                    "VALUES (?, ?, ?, ?, ?, '', '', ?, ?, ?, ?, ?, '{}')",
                    [(i, k, e, t, s, r, d, inj, pc, cn) for i, k, e, t, s, cn, pc, r, d, inj in ENTITIES])
    if years:
        con.executemany("INSERT INTO entity_years VALUES (?, ?, ?, ?, ?, ?, ?)", YEARS)
    con.executemany("INSERT INTO recalls VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", RECALLS)
    con.executemany("INSERT INTO recall_links VALUES (?, ?)", LINKS)
    con.commit()
    return con


@pytest.fixture
def con(tmp_path):
    return _index(tmp_path)


def ask(con, q):
    i = intents.detect(q, TODAY)
    assert i is not None and i.kind == intents.RANKING, (q, i)
    return rankings.answer(i, con, TODAY)


def titles(out):
    return [r["title"] for r in out["ranking"]["rows"]]


def test_devices_of_a_type_in_a_year(con):
    out = ask(con, "Which insulin pumps had the most deaths in 2025?")
    assert out["status"] == "ranking" and titles(out) == ["Unnamed device", "PumpA", "PumpB"]
    assert [r["value"] for r in out["ranking"]["rows"]] == [6, 4, 4]         # ties: by name
    text = "\n".join(s["text"] for s in out["sections"])
    assert "**Devices with the most death reports in 2025** (insulin pump):" in text
    assert "FDA product codes counted: LZG (Pump, Infusion, Insulin)" in text
    assert templates.DISCLAIMER in text and "SleepBox" not in text


def test_all_years_add_up_and_zero_rows_are_left_out(con):
    out = ask(con, "Which Medtronic devices have the most death reports?")
    assert [(r["title"], r["value"]) for r in out["ranking"]["rows"]] == [("PumpA", 9)]   # PumpApp has 0


def test_companies_within_a_device_type_count_their_devices(con):
    out = ask(con, "Which insulin pump makers have the most death reports?")
    assert [(r["title"], r["value"]) for r in out["ranking"]["rows"]] == \
        [("MEDTRONIC MINIMED, INC.", 9), ("DEPUY (IRELAND)", 6), ("Tandem Diabetes Care", 4)]
    assert "counting the reports of their devices with these product codes" in out["sections"][0]["text"]


def test_companies_overall_use_the_maude_names(con):
    out = ask(con, "Which company has the most adverse event reports?")
    assert titles(out) == ["RESPIRONICS", "MEDTRONIC MINIMED"]
    assert "(LZG, PKU)" not in out["sections"][0]["text"]          # no product codes as a subtitle
    assert templates.RANKING_NOTES["manufacturer"] in out["sections"][1]["text"]


def test_product_codes_show_their_fda_names(con):
    out = ask(con, "top 2 product codes by malfunctions")
    assert out["sections"][0]["text"].splitlines()[1] == \
        "- **Product code BZD** (Ventilator, Non-Continuous (Respirator)): 268 malfunction reports"


@pytest.mark.parametrize("q,expected", [
    ("Rank insulin pump makers by number of recalls.", [("Medtronic MiniMed", 2), ("Tandem", 1)]),
    ("Top 3 manufacturers by Class I recalls since 2022", [("Medtronic MiniMed", 1), ("Tandem", 1)]),
    ("What's the most recalled device in the database?", [("PumpA", 2), ("SleepBox", 2), ("PumpB", 1)]),
    ("What year had the most device recalls?", [("2025", 2), ("2021", 2), ("2024", 1)]),   # ties: newer first
    ("top product codes by recalls", [("Product code LZG", 3), ("Product code BZD", 2)]),
])
def test_recall_rankings(con, q, expected):
    out = ask(con, q)
    assert [(r["title"], r["value"]) for r in out["ranking"]["rows"]] == expected
    assert templates.RANKING_NOTES["recalls"] in out["sections"][-1]["text"]


def test_recall_counts_equal_the_recall_finder(con):
    from export.data import count_recalls
    from export.filters import Filters
    out = ask(con, "Top 3 manufacturers by Class I recalls since 2022")
    total = sum(r["value"] for r in out["ranking"]["rows"])
    assert total == count_recalls(con, Filters(classes=("I",), year_from=2022))


def test_one_is_singular(con):
    out = ask(con, "Top 3 manufacturers by Class I recalls since 2022")
    assert "- **Tandem**: 1 Class I recall" in out["sections"][0]["text"]


def test_an_unknown_scope_is_asked_about_not_guessed(con):
    out = ask(con, "which wheelchair brands have the most deaths")
    assert out["status"] == "ranking_scope" and out["ranking"] is None
    assert '"wheelchair"' in out["sections"][0]["text"]


def test_companies_within_a_company_are_not_ranked(con):
    out = ask(con, "Which Medtronic companies have the most death reports?")
    assert out["sections"][0]["text"] == templates.RANKING_UNSUPPORTED


def test_an_older_index_ranks_all_time_and_says_when_it_cannot(tmp_path):
    old = _index(tmp_path, years=False)
    out = ask(old, "Which devices have the most death reports?")
    assert titles(out)[0] == "PumpA" and out["ranking"]["problem"] is None
    for q in ("Which devices had the most death reports in 2025?", "top devices by malfunctions"):
        assert ask(old, q)["sections"][0]["text"] == templates.NEEDS_NEWER_INDEX


def test_nothing_found(con):
    out = ask(con, "Which insulin pumps had the most deaths in 2019?")
    assert out["sections"][0]["text"] == "No death reports were found in 2019 (insulin pump)."


def test_rankings_never_judge_or_advise(con):
    from tests.test_answer import _banned_in
    for q in ("Which insulin pumps had the most deaths in 2025?", "Rank insulin pump makers by number of recalls.",
              "What year had the most device recalls?", "which wheelchair brands have the most deaths"):
        for s in ask(con, q)["sections"]:
            assert not _banned_in(s["text"]), (q, _banned_in(s["text"]))


# ── in the chatbot ────────────────────────────────────────────────────────────

class IndexWith:
    """A fake device index that has the ranking tables (con) and no device search."""

    def __init__(self, con):
        self.con, self.calls = con, 0

    def resolve(self, question):
        self.calls += 1
        raise AssertionError("device search used")


def test_the_chatbot_answers_a_ranking_without_bigquery(con):
    from tests.test_answer import FakeRouter, test_query_layer, FakeClient
    client = FakeClient(rows={})
    bot = pipeline.Chatbot(FakeRouter(['counts']), IndexWith(con), test_query_layer.backend(client))
    out = bot.answer('Which insulin pumps had the most deaths in 2025?')
    assert out['status'] == 'ranking' and out['intent_used'] is True
    assert [r['title'] for r in out['ranking']['rows']] == ['Unnamed device', 'PumpA', 'PumpB']
    assert client.calls == []


def test_a_ranking_question_with_advice_is_not_ranked(con):
    from tests.test_answer import FakeRouter, test_query_layer, FakeClient
    bot = pipeline.Chatbot(FakeRouter(['out_of_scope']), IndexWith(con), test_query_layer.backend(FakeClient(rows={})))
    out = bot.answer('Which insulin pumps had the most deaths in 2025?')
    assert out['status'] != 'ranking' and out['ranking'] is None


def test_a_placeholder_brand_is_shown_as_an_unnamed_device_of_its_company(con):
    out = ask(con, "Which insulin pumps had the most deaths in 2025?")
    first = out["sections"][0]["text"].splitlines()[1]
    assert first == "- **Unnamed device** (DEPUY (IRELAND), no brand name in GUDID): 6 death reports"


def test_recall_rankings_leave_out_placeholder_and_generic_brands(con):
    out = ask(con, "What's the most recalled device in the database?")
    assert "NA" not in titles(out) and "VENTILATOR" not in titles(out)        # 3 links each
    assert titles(out)[:2] == ["PumpA", "SleepBox"]
    assert templates.RANKING_NOTES["device_recalls"] in out["sections"][-1]["text"]


@pytest.mark.parametrize("title,generic", [
    ("VENTILATOR", True), ("Instrument", True), ("INSTRUMENTS", True), ("infusion pump", True),
    ("Pedicle Screws", True), ("Extension Set", True),
    ("MEDLINE", False), ("VITROS", False), ("Impella", False), ("Expo™", False), ("DreamStation", False),
    ("", False), (None, False),
])
def test_generic_brand(title, generic):
    # every word in FDA's product code names, as written ("vitros" is not "vitro" + s)
    assert rankings.generic_brand(title) is generic, title


def test_rows_carry_what_the_website_shows_and_links_by(con):
    out = ask(con, "Which insulin pumps had the most deaths in 2025?")
    data = out["ranking"]
    assert data["heading"] == "**Devices with the most death reports in 2025** (insulin pump):"
    first = data["rows"][0]
    assert (first["kind"], first["entity_id"], first["title"], first["unit"]) == \
        ("device", "dev:na", "Unnamed device", "death reports")
    assert first["subtitle"] == "DEPUY (IRELAND), no brand name in GUDID"
    assert data["finder"] is None                                  # not a recall ranking
    one = ask(con, "Top 3 manufacturers by Class I recalls since 2022")["ranking"]["rows"][-1]
    assert one["unit"] == "Class I recall" and one["value"] == 1


@pytest.mark.parametrize("q,finder", [
    ("Top 3 manufacturers by Class I recalls since 2022", {"class": "I", "year_from": 2022}),
    ("What year had the most device recalls?", {}),
    ("which product codes had the most software recalls in 2025", {"category": "software", "year_from": 2025, "year_to": 2025}),
    ("Rank insulin pump makers by number of recalls.", None),          # four product codes: no finder
])
def test_recall_rankings_name_the_recall_finders_filters(con, q, finder):
    assert ask(con, q)["ranking"]["finder"] == finder



def test_a_company_name_ending_in_s_is_found(con):
    # "philips" is an alias of respironics (aliases.json); made singular it would be "philip"
    out = ask(con, "Which Philips CPAP devices had the most death reports?")
    assert out["status"] == "ranking" and titles(out) == ["SleepBox"]


def test_all_time_rankings_use_the_device_pages_totals(con):
    # a device with reports but no dated rows: counted all-time (as on its page), not in a year
    con.execute("INSERT INTO entities (id, kind, entity_id, title, subtitle, title_words, other_words, reports, "
                "deaths, injuries, product_codes, company_norm, data) VALUES "
                "('device|dev:old', 'device', 'dev:old', 'OldPump', 'Co', '', '', 30, 8, 0, 'LZG', 'co', '{}')")
    assert "OldPump" in titles(ask(con, "Which insulin pumps had the most death reports?"))
    assert "OldPump" not in titles(ask(con, "Which insulin pumps had the most death reports in 2025?"))



@pytest.mark.parametrize("q", [
    "What is the most recent recall for the Medtronic MiniMed 670G?",
    "What was the highest number of deaths reported for the HeartMate 3 in a single year?",
])
def test_one_devices_extremes_are_not_rankings(q):
    # Hitika's review of #78: these got "I could not tell which device type or company ..."
    assert intents.detect(q, TODAY) is None


def test_a_ranking_whose_scope_names_nothing_is_answered_as_before(con):
    from tests.test_answer import FakeRouter, test_query_layer, FakeClient, FakeIndex
    import types as _t
    class Idx(IndexWith):
        def resolve(self, question):
            self.calls += 1
            return _t.SimpleNamespace(status="none", phrase="wheelchair", matches=[])
    index = Idx(con)
    bot = pipeline.Chatbot(FakeRouter(['counts']), index, test_query_layer.backend(FakeClient(rows={})))
    out = bot.answer("which wheelchair brands have the most deaths")
    assert out["status"] != "ranking_scope" and out["intent_used"] is False and index.calls >= 1   # the device search ran
