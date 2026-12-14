"""Tests for scripts/warehouse/build_premarket.py (gudid_premarket, recall_premarket).

SQL is checked as text; BigQuery is a fake client (no GCP). The cleaning rules run in
BigQuery; their results on the real data are checked in the test load (TEST_CASES.md).
"""
import re
import sys
import types

import pytest

from scripts.warehouse import build_premarket as B
from scripts.warehouse import schemas

P = "p"


def sql(source):
    return B.build_sql(source, schemas.raw_table(P, source), schemas.premarket_table(P, source))


# ── SQL ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("source", B.SOURCES)
def test_select_has_exactly_the_premarket_columns_in_order(source):
    body = B.select_sql(source, schemas.raw_table(P, source))
    outer = body[body.rindex("\nSELECT DISTINCT"):].split("\nFROM refs")[0]
    lines = [ln.strip() for ln in outer.splitlines()[2:] if ln.strip()]   # one column per line
    assert [re.search(r"(\w+),?$", ln).group(1) for ln in lines] == B.COLUMNS


@pytest.mark.parametrize("source", B.SOURCES)
def test_reads_one_raw_partition_and_replaces_only_its_table(source):
    s = sql(source)
    assert f"FROM `p.vigil_md_raw.{source}_raw`" in s
    assert "WHERE _ingest_date = @ingest_date" in s
    assert re.findall(r"TABLE `([^`]+)`", s) == [f"p.vigil_md_prod.{source}_premarket"]
    assert "DELETE" not in s and "MERGE" not in s and "INSERT" not in s
    assert "CLUSTER BY submission_number" in s


@pytest.mark.parametrize("source", B.SOURCES)
def test_newest_row_per_record_and_no_null_keys(source):
    s = sql(source)
    assert "QUALIFY ROW_NUMBER() OVER" in s and "ORDER BY _loaded_at DESC) = 1" in s
    assert "WHERE source_record_id IS NOT NULL AND num_raw IS NOT NULL" in s
    assert "SELECT DISTINCT" in s


def test_gudid_reads_premarket_submissions_and_the_primary_di():
    s = sql("gudid")
    assert "JSON_QUERY_ARRAY(payload, '$.premarketSubmissions.premarketSubmission')" in s
    assert "JSON_VALUE(s, '$.submissionNumber')" in s and "JSON_VALUE(s, '$.supplementNumber')" in s
    assert "TRIM(JSON_VALUE(i, '$.deviceIdType')) = 'Primary'" in s
    # GUDID writes the supplement as "055": S + 3 digits
    assert r"supp(REGEXP_EXTRACT(UPPER(supp_raw), r'^S?(\d{1,4})$'))" in s


def test_recall_reads_pma_and_510k_numbers():
    s = sql("recall")
    assert "JSON_VALUE_ARRAY(payload, '$.pma_numbers')" in s
    assert "JSON_VALUE_ARRAY(payload, '$.k_numbers')" in s
    assert "CAST(NULL AS STRING) AS udi_di" in s
    # P123456S084, P123456/S9 and P123456 S9 all give a supplement
    assert r"r'^[A-Z]{1,3}\d{4,7}\s*[/-]?\s*S(\d{1,4})\b'" in s


def test_cleaning_functions():
    """The SQL rules, mirrored in Python on the formats seen in the FDA data."""
    num = re.compile(r"^([A-Z]{1,3}\d{4,7})")
    clean = lambda v: re.sub(r"^PMA\s+", "", v.upper().strip())   # noqa: E731
    supp_recall = re.compile(r"^[A-Z]{1,3}\d{4,7}\s*[/-]?\s*S(\d{1,4})\b")
    assert "r'^([A-Z]{1,3}\\d{4,7})'" in B.FUNCTIONS
    cases = {   # FDA value → (submission_number, supplement digits)
        "P830055S084": ("P830055", "084"), "P020018": ("P020018", None),
        "P123456/S9": ("P123456", "9"), "P123456-Rene": ("P123456", None),
        "K123456": ("K123456", None), "DEN123456": ("DEN123456", None),
        "p123456 s12": ("P123456", "12"), "PMA P123456": ("P123456", None),
        "PMA P123456/S0055": ("P123456", "0055"),
    }
    for value, (n, d) in cases.items():
        v = clean(value)
        assert num.match(v).group(1) == n
        m = supp_recall.match(v)
        assert (m.group(1) if m else None) == d, value
    for kind, pattern in [("pma", "^P\\d{6}$"), ("510k", "^K\\d{6}$"), ("hde", "^H\\d{6}$"),
                          ("de_novo", "^DEN\\d{6}$")]:
        assert f"r'{pattern}')" in B.FUNCTIONS and f"'{kind}'" in B.FUNCTIONS
    assert "REGEXP_REPLACE(UPPER(TRIM(v)), r'^PMA\\s+', '')" in B.FUNCTIONS
    assert "CONCAT('S', FORMAT('%03d', CAST(digits AS INT64)))" in B.FUNCTIONS
    supp = lambda d: None if re.fullmatch("0+", d) else "S%03d" % int(d)   # noqa: E731
    assert [supp(d) for d in ["5", "055", "0055", "1234", "000"]] == [
        "S005", "S055", "S055", "S1234", None]
    # GUDID "000" (no supplement) → NULL, i.e. the original approval (2026-12-13 test load:
    # 1.85M 510(k) rows had "000")
    assert "IF(digits IS NULL OR REGEXP_CONTAINS(digits, r'^0+$'), NULL," in B.FUNCTIONS


def test_kinds_match_schemas():
    assert set(re.findall(r"THEN '(\w+)'", B.FUNCTIONS)) | {"other"} == set(schemas.PREMARKET_KINDS)


def test_writes_only_to_the_prod_dataset():
    with pytest.raises(ValueError, match="premarket tables live in"):
        B.build_sql("gudid", schemas.raw_table(P, "gudid"), "p.vigil_md_staging.gudid_premarket")
    with pytest.raises(ValueError):
        schemas.premarket_table(P, "maude")


@pytest.mark.parametrize("counts,fail,warn", [
    (dict(rows_total=1000, other=0), False, False),
    (dict(rows_total=1000, other=20), False, True),      # 2%: warn
    (dict(rows_total=1000, other=60), True, False),      # 6%: fail
    (dict(rows_total=0, other=0), True, False),           # RAW had rows, nothing extracted
])
def test_check_problems(counts, fail, warn):
    fails, warns = B.check_problems(counts)
    assert bool(fails) == fail and bool(warns) == warn


# ── main (fake BigQuery) ──────────────────────────────────────────────────────

class FakeClient:
    def __init__(self, n_raw=100, dry_gb=0.9, counts=None, prior=None):
        self.n_raw, self.dry_gb, self.prior = n_raw, dry_gb, prior
        self.counts = counts or dict(rows_total=3000, records=2800, pma=2900, k510=90, hde=5,
                                     de_novo=0, other=5, with_supplement=400)
        self.built, self.caps = [], []

    def query(self, sql, job_config=None):
        if job_config is not None and job_config.dry_run:
            return types.SimpleNamespace(total_bytes_processed=int(self.dry_gb * 1e9))
        if sql.startswith("SELECT COUNT(*) AS n FROM"):
            return types.SimpleNamespace(result=lambda: iter([types.SimpleNamespace(n=self.n_raw)]))
        if sql.startswith("SELECT MAX(_ingest_date)"):
            if self.prior is None:
                from google.api_core.exceptions import NotFound
                raise NotFound("no table")
            return types.SimpleNamespace(result=lambda: iter([types.SimpleNamespace(
                newest=self.prior[0], rows_total=self.prior[1])]))
        if "CREATE OR REPLACE TABLE" in sql:
            self.built.append(re.search(r"TABLE `([^`]+)`", sql).group(1))
            self.caps.append(job_config.maximum_bytes_billed)
            return types.SimpleNamespace(result=lambda: None)
        assert sql.startswith("SELECT\n  COUNT(*) AS rows_total"), sql[:60]
        return types.SimpleNamespace(result=lambda: iter([self.counts]))


@pytest.fixture
def client(monkeypatch):
    holder = {}

    def make(**kw):
        holder["c"] = FakeClient(**kw)
        return holder["c"]
    from google.cloud import bigquery
    monkeypatch.setattr(bigquery, "Client", lambda project: holder["c"])
    return make


def run(source="recall", *extra):
    return B.main(["--project", P, "--source", source, "--ingest-date", "2026-12-09", *extra])


def test_builds_and_reports(client, capsys):
    c = client()
    assert run() == 0
    assert c.built == ["p.vigil_md_prod.recall_premarket"]
    assert c.caps == [int(B.DEFAULT_MAX_GB["recall"] * 1e9)]
    assert "3,000 numbers on 2,800 records" in capsys.readouterr().out


def test_empty_raw_partition_leaves_the_table_unchanged(client):
    c = client(n_raw=0)
    assert run() == 0 and c.built == []


def test_over_budget_runs_nothing(client):
    c = client(dry_gb=3.0)
    assert run() == B.EXIT_OVER_BUDGET and c.built == []


def test_estimate_only_builds_nothing(client, capsys):
    c = client()
    assert run("gudid", "--estimate-only") == 0 and c.built == []
    assert "gudid: dry run 0.90 GB (cap 10.0 GB)" in capsys.readouterr().out


def test_a_failed_check_exits_3(client):
    client(counts=dict(rows_total=100, records=90, pma=50, k510=0, hde=0, de_novo=0,
                       other=50, with_supplement=0))
    assert run() == B.EXIT_CHECK_FAILED


def test_an_older_ingest_date_than_the_table_is_refused(client):
    from datetime import date
    c = client(prior=(date(2026, 12, 10), 3000))
    assert run() == B.EXIT_CHECK_FAILED and c.built == []
    assert run("recall", "--force") == 0 and c.built == ["p.vigil_md_prod.recall_premarket"]


def test_the_same_or_a_newer_date_rebuilds(client):
    from datetime import date
    c = client(prior=(date(2026, 12, 9), 3000))
    assert run() == 0 and len(c.built) == 1


def test_a_row_drop_against_the_previous_build_warns(client, caplog):
    from datetime import date
    client(prior=(date(2026, 12, 1), 4000))           # 3000 now: a 25% drop
    assert run() == 0
    assert "against 4000 in the previous build" in caplog.text


@pytest.mark.parametrize("prior,warn", [(None, False), (3100, False), (3200, True)])
def test_check_problems_row_drop(prior, warn):
    _, warns = B.check_problems(dict(rows_total=3000, other=0), prior)
    assert bool(warns) == warn


def test_print_only_makes_no_gcp_call(monkeypatch, capsys):
    for mod in [m for m in sys.modules if m.startswith("google.cloud.bigquery")]:
        monkeypatch.delitem(sys.modules, mod)
    monkeypatch.setitem(sys.modules, "google.cloud.bigquery", None)
    assert run("gudid", "--print-only") == 0
    assert "CREATE OR REPLACE TABLE `p.vigil_md_prod.gudid_premarket`" in capsys.readouterr().out
