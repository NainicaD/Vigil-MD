"""Tests for device_search/device_types.py, its two data files, the snapshot script and the
index tables built from them (entity_years, product_codes)."""
import importlib.util
import json
import pathlib
import sqlite3

import pytest

from device_search import build_index as bi
from device_search import device_types as T

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _fetch_module():
    spec = importlib.util.spec_from_file_location("fetch_product_codes", ROOT / "scripts" / "fetch_product_codes.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ── the data files ────────────────────────────────────────────────────────────

def test_the_snapshot_has_fda_names_for_thousands_of_codes():
    codes = T.product_codes()
    assert len(codes) > 6000
    assert codes["LZG"][0] == "Pump, Infusion, Insulin"
    assert all(len(c) == 3 and c == c.upper() and n for c, (n, _) in codes.items())
    meta = json.loads(T.PRODUCT_CODES_FILE.read_text())
    assert meta["source"].startswith("https://download.open.fda.gov/") and meta["last_updated"]


def test_every_device_type_code_exists_and_every_name_rule_matches():
    codes = T.product_codes()
    raw = json.loads(T.DEVICE_TYPES_FILE.read_text())["types"]
    for t in raw:
        assert t["names"], t
        for c in t.get("codes", []):
            assert c in codes, (t["names"], c)
        for prefix in t.get("name_starts_with", []):
            assert any(n.lower().startswith(prefix.lower()) for n, _ in codes.values()), prefix
    assert all(cs for _, cs in T.aliases())                          # no type without codes
    names = [n for t in raw for n in t["names"]]
    assert len(names) == len(set(names)), "a device type name is listed twice"


# ── matching ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("phrase,how,codes,rest", [
    ("insulin pump", "alias", ("LZG", "QFG", "OYC", "OPP"), ""),
    ("insulin pumps", "alias", ("LZG", "QFG", "OYC", "OPP"), ""),
    ("medtronic insulin pump", "alias", ("LZG", "QFG", "OYC", "OPP"), "medtronic"),
    ("CPAP machines", "alias", ("BZD",), ""),
    ("cgm", "alias", None, ""),                       # not the FDA code CGM (an immunology test)
    ("icd", "alias", ("LWS", "MRM", "NIK"), ""),      # not the FDA code ICD (a stain)
    ("LZG", "code", ("LZG",), ""),
    ("product code BZD", "code", ("BZD",), ""),
    ("abbott product code QBJ", "code", ("QBJ",), "abbott"),
    ("dental implant", "alias", ("DZE", "NRQ", "NHA"), ""),
    ("breast pump", "fda_name", None, ""),
])
def test_match(phrase, how, codes, rest):
    m = T.match(phrase)
    assert m is not None and m.how == how and m.rest == rest, (phrase, m)
    if codes:
        assert m.codes == codes
    if phrase == "cgm":
        assert "QBJ" in m.codes and "CGM" not in m.codes


def test_a_name_rule_covers_the_whole_family():
    hips = T.match("hip implants").codes
    assert len(hips) > 20 and all(T.name_of(c).startswith("Prosthesis, Hip") for c in hips)


@pytest.mark.parametrize("phrase", ["medtronic", "pump", "implant", "catheter", "", None, "the devices"])
def test_no_device_type_is_no_match(phrase):
    # a company, or a word too broad to stand for one device type
    assert T.match(phrase) is None, phrase


def test_fda_name_matches_need_every_word_and_a_small_set():
    m = T.match("breast pump")
    assert m.how == "fda_name" and all({"breast", "pump"} <= set(T.words(T.name_of(c))) for c in m.codes)
    assert len(m.codes) <= T.MAX_FDA_NAME_CODES


# ── the snapshot script ───────────────────────────────────────────────────────

def test_snapshot_keeps_the_name_and_specialty_of_valid_codes():
    f = _fetch_module()
    raw = {"meta": {"last_updated": "2026-11-30"}, "results": [
        {"product_code": "lzg", "device_name": "Pump,  Infusion, Insulin", "medical_specialty_description": "General Hospital"},
        {"product_code": "LZG", "device_name": "Second name is ignored"},
        {"product_code": "TOOLONG", "device_name": "x"}, {"product_code": "ABC", "device_name": ""},
        {"product_code": "BZD", "device_name": "Ventilator, Non-Continuous (Respirator)"}]}
    snap = f.snapshot(raw)
    assert snap["last_updated"] == "2026-11-30"
    assert snap["codes"] == {"BZD": ["Ventilator, Non-Continuous (Respirator)", None],
                             "LZG": ["Pump, Infusion, Insulin", "General Hospital"]}
    assert json.loads(f.dumps(snap)) == snap                         # the file format round-trips
    with pytest.raises(ValueError):
        f.snapshot({"results": []})


def test_the_committed_snapshot_is_in_the_scripts_format():
    f = _fetch_module()
    snap = json.loads(T.PRODUCT_CODES_FILE.read_text())
    assert f.dumps(snap) == T.PRODUCT_CODES_FILE.read_text()


# ── index tables ──────────────────────────────────────────────────────────────

def test_year_rows_and_code_rows():
    rows = bi.year_rows([{"entity_type": "device", "entity_id": "dev:1", "year": 2025, "reports": 7,
                          "deaths": 1, "injuries": 2, "malfunctions": 4},
                         {"entity_type": "device", "entity_id": "dev:1", "year": None, "reports": 3,
                          "deaths": 0, "injuries": 0, "malfunctions": 3}])
    assert rows == [("device|dev:1", "device", 2025, 7, 1, 2, 4)]
    assert bi.code_rows({"LZG": ("Pump, Infusion, Insulin", "General Hospital")}) == \
        [("LZG", "Pump, Infusion, Insulin", "General Hospital")]


def test_years_sql_reads_entity_counts_by_year_and_event_type():
    sql = bi.years_sql("vigil_md_prod")
    assert "FROM `vigil-md-1792696816.vigil_md_prod.entity_counts`" in sql and "WHERE year IS NOT NULL" in sql
    assert "SUM(IF(event_type = 'Malfunction', reports, 0)) AS malfunctions" in sql


def test_the_index_holds_entity_years_and_product_codes(tmp_path):
    path = tmp_path / "i.sqlite"
    bi.write_index(path, [], [], {"dataset": "test"},
                   years=[("device|dev:1", "device", 2025, 7, 1, 2, 4)],
                   codes=bi.code_rows({"LZG": ("Pump, Infusion, Insulin", None)}))
    con = sqlite3.connect(path)
    assert con.execute("SELECT * FROM entity_years").fetchall() == [("device|dev:1", "device", 2025, 7, 1, 2, 4)]
    assert con.execute("SELECT * FROM product_codes").fetchall() == [("LZG", "Pump, Infusion, Insulin", None)]
    assert bi.INDEX_VERSION == 5



@pytest.mark.parametrize("phrase,rest", [
    ("philips cpap", "philips"), ("edwards heart valve", "edwards"),
    ("smiths medical infusion pump", "smiths medical"), ("abbott product code QBJ", "abbott"),
])
def test_the_words_left_keep_their_spelling(phrase, rest):
    # a company name: "philips" made singular is "philip", another company
    assert T.match(phrase).rest == rest
