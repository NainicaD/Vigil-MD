"""Tests for answer/recall_lists.py: recall counts with the recall finder's filters (no BigQuery)."""
import datetime as dt
import types

import pytest

from answer import intents, pipeline, recall_lists as RL, suggestions as SG, templates
from export.data import count_recalls
from export.filters import Filters
from tests import test_answer as ta
from tests import test_rankings as tr

TODAY = dt.date(2026, 12, 2)


@pytest.fixture
def con(tmp_path):
    return tr._index(tmp_path)


class Search:
    """A device search that finds one device for one phrase."""

    def __init__(self, con, phrase=None, hit=None):
        self.con, self.phrase, self.hit = con, phrase, hit

    def resolve(self, text):
        if text == self.phrase:
            return types.SimpleNamespace(status="resolved", matches=[self.hit])
        return types.SimpleNamespace(status="none", matches=[])


def ask(con, q, index=None):
    i = intents.detect(q, TODAY)
    assert i is not None and i.kind == intents.RECALL_LIST, (q, i)
    return RL.answer(i, con, index, TODAY)


def test_a_count_without_a_device_equals_the_recall_finder(con):
    out = ask(con, "How many Class I recalls were there in 2025?")
    assert out["status"] == "recall_list"
    assert out["recall_list"]["total"] == count_recalls(con, Filters(classes=("I",), year_from=2025, year_to=2025)) == 1
    assert out["recall_list"]["finder"] == {"class": "I", "year_from": 2025, "year_to": 2025}
    text = out["sections"][0]["text"]
    assert text.startswith("**1 Class I recall in 2025**.")            # singular
    assert "Most by company: Tandem (1)." in text
    assert templates.RANKING_NOTES["recalls"] in out["sections"][1]["text"]


def test_a_company_keeps_the_years_asked(con):
    out = ask(con, "how many recalls has Medtronic had since 2025")
    assert out["recall_list"]["total"] == 1                              # Z-2 only; Z-1 is 2024
    assert out["recall_list"]["finder"] == {"year_from": 2025, "manufacturer": "medtronic minimed"}
    assert "Most by company" not in out["sections"][0]["text"]           # one company: no list


def test_a_device_type_counts_its_product_codes(con):
    out = ask(con, "how many class I insulin pump recalls since 2020")
    assert out["recall_list"]["total"] == 2                             # Z-1, Z-3 (LZG); not the BZD ones
    assert "FDA product codes counted: LZG" in out["sections"][1]["text"]


def test_a_device_found_by_the_search_counts_its_page_recalls(con):
    hit = types.SimpleNamespace(kind="device", entity_id="dev:cpap", title="SleepBox")
    out = ask(con, "Which SleepBox recalls were Class I?", Search(con, "sleepbox", hit))
    assert out["recall_list"]["total"] == 2 and out["recall_list"]["device"]["entity_id"] == "dev:cpap"
    assert out["recall_list"]["finder"] is None                         # the finder has no device filter
    assert "(SleepBox)" in out["sections"][0]["text"]
    assert templates.RECALL_LIST_DEVICE_NOTE in out["sections"][1]["text"]


def test_words_that_name_nothing_are_answered_as_before(con):
    assert ask(con, "how many recalls has zzzz had since 2020", Search(con)) is None


def test_nothing_found(con):
    out = ask(con, "How many Class III recalls were there in 2019?")
    assert out["sections"][0]["text"] == "No Class III recalls were found in 2019."


def test_categories_and_classes_are_listed_when_not_asked(con):
    text = ask(con, "how many recalls were there since 2021")["sections"][0]["text"]
    assert "By category:" in text and "By class: Class I (4), Class II (1)." in text
    assert text.count("\n- ") == 3                                      # the three newest


def test_recall_lists_never_judge_or_advise(con):
    for q in ("How many Class I recalls were there in 2025?", "how many recalls were there since 2021"):
        for s in ask(con, q)["sections"]:
            assert not ta._banned_in(s["text"]), s["text"]


def test_the_chatbot_answers_a_recall_count_instead_of_asking_which_device(con):
    from tests.test_rankings import IndexWith
    client = ta.FakeClient(rows={})
    bot = pipeline.Chatbot(ta.FakeRouter(['recalls']), IndexWith(con), ta.test_query_layer.backend(client))
    out = bot.answer("How many Class I recalls were there in 2025?")
    assert out["status"] == "recall_list" and out["intent_used"] is True and client.calls == []
    assert out["recall_list"]["total"] == 1


def test_after_a_recall_count_the_companies_with_the_most_and_the_class():
    out = {"status": "recall_list", "recall_list": {"recall_class": "Class I", "category": None,
                                                    "year_from": 2024, "year_to": 2024, "device": None}}
    got = SG.follow_ups(out, None, None, TODAY)
    assert [s["text"] for s in got] == ["Which companies had the most Class I recalls in 2024?", "What is a Class I recall?"]
    assert intents.detect(got[0]["text"], TODAY).kind == intents.RANKING



def test_on_a_device_page_a_recall_count_is_for_that_device(con):
    from tests.test_rankings import IndexWith
    bot = pipeline.Chatbot(ta.FakeRouter(['recalls']), IndexWith(con), ta.test_query_layer.backend(ta.FakeClient(rows={})))
    out = bot.answer("How many Class I recalls since 2020?", entity=("device", "dev:cpap"))
    assert out["status"] == "recall_list" and out["recall_list"]["total"] == 2      # not all 4 Class I
    assert out["recall_list"]["device"]["title"] == "SleepBox"
    company = bot.answer("How many Class I recalls since 2020?", entity=("manufacturer", "medtronic minimed"))
    assert company["recall_list"]["total"] == 1
    assert company["recall_list"]["finder"] == {"class": "I", "year_from": 2020, "manufacturer": "medtronic minimed"}


def test_a_follow_up_counts_the_previous_entry_only_when_it_refers_back(con):
    from tests.test_rankings import IndexWith
    bot = pipeline.Chatbot(ta.FakeRouter(['recalls']), IndexWith(con), ta.test_query_layer.backend(ta.FakeClient(rows={})))
    ctx = {"previous_question": "Has SleepBox been recalled?", "previous_status": "answered",
           "entity": ("device", "dev:cpap")}
    plain = bot.answer("How many Class I recalls since 2020?", context=ctx)
    assert plain["recall_list"]["total"] == 4 and plain["context_used"] is None       # FDA-wide
    back = bot.answer("How many of its recalls since 2020 were Class I?", context=ctx)
    assert back["recall_list"]["total"] == 2 and back["context_used"] == pipeline.CONTEXT_ENTITY
