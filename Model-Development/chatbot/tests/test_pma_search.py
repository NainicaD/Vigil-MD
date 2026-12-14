"""Tests for the FDA premarket approvals (PMA) in the search index: build_index.pma_rows, the
index tables, DeviceIndex.search_pma / pma_record, and the API's /api/search "pma" list and
/api/pma/<number>. A small index on disk; no BigQuery.
"""
import datetime as dt
import sqlite3

import pytest

from device_search import build_index as bi
from device_search.search import DeviceIndex
from tests import test_api

D = dt.date
DECISIONS = [   # as pma_sql() returns them
    {"pma_number": "P970003", "supplement_number": None, "device_name": "DreamPace Pacemaker",
     "generic_name": "Implantable pacemaker pulse generator", "applicant": "Acme Cardiac, Inc.",
     "product_code": "LWP", "advisory_committee": "CV", "supplement_type": None,
     "supplement_reason": None, "decision_code": "APPR", "decision_date": D(1997, 6, 1),
     "date_received": D(1996, 12, 2), "expedited_review": "N"},
    {"pma_number": "P970003", "supplement_number": "S001", "device_name": "DreamPace Pacemaker",
     "generic_name": "Implantable pacemaker pulse generator", "applicant": "Acme Cardiac, Inc.",
     "product_code": "LWP", "advisory_committee": "CV", "supplement_type": "30-Day Notice",
     "supplement_reason": "Process change", "decision_code": "OK30", "decision_date": D(1998, 1, 5),
     "date_received": D(1997, 12, 1), "expedited_review": "N"},
    {"pma_number": "P970003", "supplement_number": "S002", "device_name": "DreamPace Pacemaker II",
     "generic_name": "Implantable pacemaker pulse generator", "applicant": "Acme Cardiac, Inc.",
     "product_code": "LWP", "advisory_committee": "CV", "supplement_type": "Panel Track",
     "supplement_reason": "Design change", "decision_code": "APPR", "decision_date": D(2003, 3, 9),
     "date_received": D(2002, 9, 1), "expedited_review": "N"},
    # no original in openFDA: the first supplement stands for it
    {"pma_number": "P870023", "supplement_number": "S004", "device_name": "Lumen Intraocular Lens",
     "generic_name": "Intraocular lens", "applicant": "Clearview Optics",
     "product_code": "HQL", "advisory_committee": "OP", "supplement_type": "Normal 180 Day Track",
     "supplement_reason": "Labeling", "decision_code": "APPR", "decision_date": D(1990, 2, 1),
     "date_received": None, "expedited_review": None},
]
LINKS = [{"pma_number": "P970003", "entity_id": "dev:1"}, {"pma_number": "P970003", "entity_id": "dev:2"},
         {"pma_number": "P970003", "entity_id": "dev:1"}]
ENTITIES = [
    {"id": "device|dev:1", "kind": "device", "entity_id": "dev:1", "title": "DreamPace",
     "subtitle": "Acme Cardiac", "title_words": "dreampace", "other_words": "acme cardiac",
     "reports": 40, "deaths": 1, "injuries": 3, "product_codes": "LWP", "company_norm": "acme cardiac",
     "data": "{}", "recalls": 2},
    {"id": "device|dev:2", "kind": "device", "entity_id": "dev:2", "title": "DreamPace II",
     "subtitle": "Acme Cardiac", "title_words": "dreampace ii", "other_words": "acme cardiac",
     "reports": 90, "deaths": 0, "injuries": 1, "product_codes": "LWP", "company_norm": "acme cardiac",
     "data": "{}"},
]


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    path = tmp_path_factory.mktemp("pma") / "i.sqlite"
    bi.write_index(path, ENTITIES, [], {"dataset": "test"}, pma=bi.pma_rows(DECISIONS, LINKS))
    return DeviceIndex(path)


# ── build_index ───────────────────────────────────────────────────────────────

def test_pma_rows_make_one_entry_per_number_from_the_original():
    rows, entries, links = bi.pma_rows(DECISIONS, LINKS)
    assert len(rows) == 4 and rows[0]["decision_date"] == "1997-06-01"       # dates as text
    by = {e["pma_number"]: e for e in entries}
    p = by["P970003"]
    assert p["device_name"] == "DreamPace Pacemaker" and p["decision_code"] == "APPR"
    assert p["supplements"] == 2 and p["latest_supplement_date"] == "2003-03-09"
    assert p["devices"] == 2 and links == [("P970003", "dev:1"), ("P970003", "dev:2")]   # duplicates once
    assert p["title_words"].startswith("p970003 dreampace pacemaker")
    assert "acme cardiac" in p["other_words"] and "lwp" in p["other_words"]
    q = by["P870023"]                                   # no original: the first supplement
    assert q["decision_date"] == "1990-02-01" and q["supplements"] == 1 and q["devices"] == 0


def test_pma_rows_read_windows_1252_characters():
    """openFDA sends ™ as \\x99 (P210027)."""
    rows, entries, _ = bi.pma_rows([{**DECISIONS[0], "device_name": "QDOT MICRO\x99 System",
                                     "applicant": "Acme\x81 Inc"}], [])
    assert rows[0]["device_name"] == "QDOT MICRO™ System" == entries[0]["device_name"]
    assert rows[0]["applicant"] == "Acme Inc"                        # undefined in cp1252: dropped


def test_pma_queries_leave_out_the_long_statement_text():
    assert "ao_statement" not in bi.pma_sql("vigil_md_prod")
    assert "FROM `vigil-md-1792696816.vigil_md_prod.pma`" in bi.pma_sql("vigil_md_prod")
    sql = bi.pma_devices_sql("vigil_md_prod")
    assert "entity_type = 'device' AND kind = 'pma'" in sql and "entity_premarket" in sql


def test_an_index_without_pma_data_has_empty_pma_tables(tmp_path):
    path = tmp_path / "i.sqlite"
    bi.write_index(path, ENTITIES, [], {"dataset": "test"})
    idx = DeviceIndex(path)
    assert idx.has_pma and idx.search_pma("P970003") == [] and idx.pma_record("P970003") is None


def test_an_older_index_has_no_pma(tmp_path):
    path = tmp_path / "i.sqlite"
    bi.write_index(path, ENTITIES, [], {"dataset": "test"})
    con = sqlite3.connect(path)
    for t in ("pma_fts", "pma_entries", "pma", "pma_devices"):
        con.execute(f"DROP TABLE {t}")
    con.commit()
    con.close()
    idx = DeviceIndex(path)
    assert not idx.has_pma and idx.search_pma("pacemaker") == [] and idx.pma_record("P970003") is None


# ── search ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, number", [
    ("P970003", "P970003"), ("p970003", "P970003"), ("P970003/S002", "P970003"),
    ("P970003 S002", "P970003"), ("p970003s002", "P970003"), ("N18286", "N18286"),
    ("pacemaker", None), ("K123456", None), ("P97", None), ("", None),
    ("P970003/S002/A001", "P970003"), ("P970003 supplement 2", "P970003"),
    ("PMA P970003", "P970003"), ("P9700", None),                  # a P number has 6 digits
])
def test_pma_number_is_read_from_the_search_text(text, number):
    assert DeviceIndex.pma_number(text) == number


def test_search_finds_a_pma_by_its_number(index):
    hits = index.search_pma("p970003/s002")
    assert [h["pma_number"] for h in hits] == ["P970003"] and hits[0]["score"] == 1.0
    assert index.search_pma("P999999") == []


def test_search_finds_pmas_by_name_applicant_and_typos(index):
    assert [h["pma_number"] for h in index.search_pma("dreampace")] == ["P970003"]
    assert [h["pma_number"] for h in index.search_pma("intraocular lens")] == ["P870023"]
    assert [h["pma_number"] for h in index.search_pma("clearview optics")] == ["P870023"]
    assert [h["pma_number"] for h in index.search_pma("pacemakr")] == ["P970003"]      # typo
    assert index.search_pma("insulin pump") == [] and index.search_pma("ab") == []


def test_search_hits_carry_no_index_words(index):
    hit = index.search_pma("dreampace")[0]
    assert "title_words" not in hit and "other_words" not in hit
    assert hit["devices"] == 2 and hit["supplements"] == 2


# ── PMA page ──────────────────────────────────────────────────────────────────

def test_pma_record_lists_the_original_first_then_newest_supplements(index):
    rec = index.pma_record("p970003")
    assert rec["pma"]["pma_number"] == "P970003" and "title_words" not in rec["pma"]
    assert [d["supplement_number"] for d in rec["decisions"]] == [None, "S002", "S001"]
    assert rec["decisions_total"] == 3


def test_pma_record_lists_the_devices_that_cite_it_most_reports_first(index):
    rec = index.pma_record("P970003")
    assert [d["entity_id"] for d in rec["devices"]] == ["dev:2", "dev:1"] and rec["devices_total"] == 2
    assert rec["devices"][1]["recalls"] == 2


def test_pma_record_limits_and_unknown_numbers(index):
    rec = index.pma_record("P970003", max_decisions=1, max_devices=1)
    assert len(rec["decisions"]) == 1 and rec["decisions_total"] == 3
    assert len(rec["devices"]) == 1 and rec["devices_total"] == 2
    assert index.pma_record("P999999") is None and index.pma_record("dreampace") is None


# ── API ───────────────────────────────────────────────────────────────────────

@pytest.fixture
def api(index, monkeypatch):
    monkeypatch.setattr(test_api.FakeSearchIndex, "search_pma",
                        lambda self, text, limit=5: index.search_pma(text, limit), raising=False)
    monkeypatch.setattr(test_api.FakeSearchIndex, "pma_record",
                        lambda self, number: index.pma_record(number), raising=False)
    return test_api.client()


def test_search_returns_pmas_beside_the_hits(api):
    c, bq = api
    body = c.get("/api/search", params={"q": "P970003"}).json()
    assert [p["pma_number"] for p in body["pma"]] == ["P970003"]
    assert body["hits"] == []                 # a PMA number lists no fuzzy-matched devices
    assert not bq.calls                                   # local index, no BigQuery
    words = c.get("/api/search", params={"q": "pacemaker"}).json()
    assert words["hits"]                                  # words still search the devices


def test_pma_page_and_unknown_numbers(api):
    c, bq = api
    r = c.get("/api/pma/P970003")
    assert r.status_code == 200 and r.json()["pma"]["device_name"] == "DreamPace Pacemaker"
    r = c.get("/api/pma/P999999")
    assert r.status_code == 404 and r.json()["status"] == "not_found"
    assert c.get("/api/pma/" + "P" * 30).status_code == 404
    assert not bq.calls


def test_search_without_pma_support_returns_an_empty_list():
    c, _ = test_api.client()                              # FakeSearchIndex: no search_pma
    assert c.get("/api/search", params={"q": "dreamstation"}).json()["pma"] == []
    assert c.get("/api/pma/P970003").status_code == 404
