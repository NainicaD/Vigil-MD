"""Tests for scripts/warehouse/build_links.py (the exact link tables and the links view).

SQL is checked as text; BigQuery is a fake client (no GCP).
"""
import datetime as dt
import re
import sys
import types

import pytest

from scripts.warehouse import build_links as L
from scripts.warehouse import schemas

P, DS = "p", "vigil_md_prod"
T0 = dt.datetime(2026, 11, 10, 6, 0, tzinfo=dt.timezone.utc)
T1 = T0 + dt.timedelta(hours=1)


# ── SQL ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", L.ORDER)
def test_select_has_exactly_the_link_columns_in_order(name):
    sql = L.select_sql(name, P, DS)
    outer = sql[max(sql.rfind("\nSELECT"), 0):]          # the PMA links start with a CTE
    aliases = re.findall(r"\bAS (\w+)(?:,|\n)", outer.split("FROM")[0])
    assert aliases == [c for c, _ in schemas.LINK_COLUMNS]


def test_enforcement_recall_joins_on_the_recall_number_only():
    sql = L.select_sql("link_enforcement_recall", P, DS)
    assert "JOIN `p.vigil_md_prod.recall` AS r ON r.link_key = e.link_key" in sql
    assert "WHERE e.link_key IS NOT NULL" in sql
    assert "'exact_id' AS method" in sql and "CAST(NULL AS FLOAT64) AS score" in sql
    # the event match is a second check, never a join condition
    assert "same_event" in sql and "res_event_number" not in sql.split("JOIN")[1]


def test_create_writes_only_its_link_table_in_the_dataset():
    sql = L.create_sql("link_enforcement_recall", P, "vigil_md_dev")
    assert sql.startswith("CREATE OR REPLACE TABLE `p.vigil_md_dev.link_enforcement_recall`")
    assert re.findall(r"TABLE `([^`]+)`", sql) == ["p.vigil_md_dev.link_enforcement_recall"]
    assert "DELETE" not in sql and "INSERT" not in sql and "MERGE" not in sql


def test_unknown_or_protected_targets_are_refused():
    with pytest.raises(ValueError):
        L.create_sql("enforcement", P, DS)                 # a source table, not a link table
    for ds in (schemas.DATASETS["raw"], schemas.DATASETS["staging"], schemas.DATASETS["ops"]):
        with pytest.raises(ValueError, match="only vigil_md_prod or vigil_md_dev"):
            L.create_sql("link_enforcement_recall", P, ds)
        with pytest.raises(ValueError):
            L.view_sql(P, ds)
    with pytest.raises(ValueError):
        L.select_sql("link_maude_gudid", P, DS)            # not built by the pipeline


def test_view_shows_every_link_table_with_the_same_columns():
    sql = L.view_sql(P, DS)
    assert sql.startswith("CREATE OR REPLACE VIEW `p.vigil_md_prod.links` AS")
    cols = ", ".join(c for c, _ in schemas.LINK_COLUMNS)
    for name in schemas.LINK_TABLES:
        assert f"SELECT {cols} FROM `p.vigil_md_prod.{name}`" in sql
    assert sql.count("SELECT") == len(schemas.LINK_TABLES)


def test_check_counts_both_sides_and_duplicates():
    sql = L.check_sql("link_enforcement_recall", P, DS)
    for col in ("links", "duplicates", "left_rows", "right_rows", "left_unlinked",
                "right_unlinked", "other_event"):
        assert f"AS {col}" in sql
    assert "`p.vigil_md_prod.enforcement`" in sql and "`p.vigil_md_prod.recall`" in sql


@pytest.mark.parametrize("counts,problem", [
    (dict(links=10, duplicates=0, left_rows=10, right_rows=12, left_unlinked=0), None),
    (dict(links=10, duplicates=2, left_rows=10, right_rows=12, left_unlinked=0), "duplicate"),
    (dict(links=0, duplicates=0, left_rows=10, right_rows=12, left_unlinked=10), "no links"),
    (dict(links=0, duplicates=0, left_rows=0, right_rows=0, left_unlinked=0), None),  # empty dev
    (dict(links=80, duplicates=0, left_rows=100, right_rows=12, left_unlinked=20), "unlinked"),
])
def test_check_problems(counts, problem):
    fails, _ = L.check_problems(counts)
    assert (problem is None and not fails) or (problem and problem in " ".join(fails))


@pytest.mark.parametrize("counts,prior,warning", [
    # recall test load: 31 of 3,021 unlinked (1%): fine
    (dict(links=2988, left_rows=3021, left_unlinked=31), None, None),
    (dict(links=95, left_rows=100, left_unlinked=5), None, "unlinked"),          # 5%: warn
    (dict(links=100, left_rows=100, left_unlinked=0, supplement_fallback=10), None, "not found"),
    (dict(links=100, left_rows=100, left_unlinked=0, supplement_links=50),
     dict(links=100, supplement_links=81), "fell from 81.0% to 50.0%"),
    (dict(links=100, left_rows=100, left_unlinked=0, supplement_links=78),
     dict(links=100, supplement_links=81), None),
])
def test_check_warnings(counts, prior, warning):
    fails, warns = L.check_problems(dict(duplicates=0, right_rows=1, **counts), prior)
    assert not fails
    assert (warning is None and not warns) or (warning and warning in " ".join(warns))


@pytest.mark.parametrize("sources,links,expected", [
    ({"enforcement": T0, "recall": T0}, {"link_enforcement_recall": T1}, []),
    ({"enforcement": T1, "recall": T0}, {"link_enforcement_recall": T0}, ["link_enforcement_recall"]),
    ({"enforcement": T0, "recall": T1}, {"link_enforcement_recall": T0}, ["link_enforcement_recall"]),
    ({"enforcement": T0, "recall": T0}, {"link_enforcement_recall": None}, ["link_enforcement_recall"]),
])
def test_only_link_tables_older_than_a_source_are_rebuilt(sources, links, expected):
    built = L.tables_to_build(sources, links)
    assert [n for n in built if n == "link_enforcement_recall"] == expected


def test_link_tables_with_a_missing_input_are_skipped():
    """Before the first PMA load and premarket builds, the PMA links have no inputs."""
    have = {"enforcement": T0, "recall": T0}
    assert L.missing_inputs(have) == ["link_gudid_pma", "link_recall_pma"]
    have |= {"gudid_premarket": T0, "pma": T0}
    assert L.missing_inputs(have) == ["link_recall_pma"]
    have["recall_premarket"] = T0
    assert L.missing_inputs(have) == []


@pytest.mark.parametrize("name,side,left", [("link_gudid_pma", "gudid_premarket", "gudid"),
                                            ("link_recall_pma", "recall_premarket", "recall")])
def test_pma_links_prefer_the_cited_supplement_then_the_original(name, side, left):
    sql = L.select_sql(name, P, DS)
    assert f"FROM `p.vigil_md_prod.{side}`" in sql and "WHERE kind = 'pma'" in sql
    assert ("ON s.pma_number = r.submission_number AND s.supplement_number = "
            "r.supplement_number") in sql
    assert "ON o.pma_number = r.submission_number AND o.supplement_number IS NULL" in sql
    assert "COALESCE(s.source_record_id, o.source_record_id) AS right_id" in sql
    assert "IF(s.source_record_id IS NOT NULL, 'supplement', 'original') AS match_kind" in sql
    assert f"'{left}_pma' AS link_type" in sql and f"'{left}' AS left_source" in sql
    assert "SELECT DISTINCT\n  '" in sql                  # one row per (left, right) pair
    # numbers that match no pma record get no link
    assert sql.rstrip().endswith("WHERE COALESCE(s.source_record_id, o.source_record_id) IS NOT NULL")


def test_pma_link_check_counts_only_pma_numbers_on_the_left():
    sql = L.check_sql("link_gudid_pma", P, DS)
    assert "FROM `p.vigil_md_prod.gudid_premarket` WHERE kind = 'pma') AS left_rows" in sql
    # unlinked per (record, number), with the same match as the link SQL
    assert "WHERE x.kind = 'pma' AND NOT EXISTS" in sql
    assert ("p.pma_number = x.submission_number\n       AND (p.supplement_number IS NULL OR "
            "p.supplement_number = x.supplement_number)))\n     AS left_unlinked") in sql
    assert "AS supplement_fallback" in sql and "AS supplement_links" in sql
    assert "x.link_key" not in sql
    # the enforcement ↔ recall check is unchanged
    old = L.check_sql("link_enforcement_recall", P, DS)
    assert "x.link_key IS NULL OR x.link_key NOT IN" in old and "kind" not in old


# ── main (fake BigQuery) ──────────────────────────────────────────────────────

class FakeClient:
    def __init__(self, modified=None, dry_gb=0.002, counts=None, prior=None):
        self.prior = prior or dict(supplement_links=0, links=0)
        # enforcement and recall exist unless a test says otherwise; the PMA inputs do not
        self.modified = {"enforcement": T0, "recall": T0} if modified is None else modified
        self.dry_gb = dry_gb
        self.counts = counts or dict(links=40447, duplicates=0, left_rows=40449, right_rows=59703,
                                     left_unlinked=2, right_unlinked=19256, other_event=0)
        self.created, self.views, self.caps = [], [], []

    def get_table(self, table_id):
        from google.api_core.exceptions import NotFound
        name = table_id.rsplit(".", 1)[-1]
        if self.modified.get(name) is None:
            raise NotFound(name)
        return types.SimpleNamespace(modified=self.modified[name])

    def query(self, sql, job_config=None):
        if job_config is not None and job_config.dry_run:
            return types.SimpleNamespace(total_bytes_processed=int(self.dry_gb * 1e9))
        if sql.startswith("CREATE OR REPLACE VIEW"):
            self.views.append(sql)
            return types.SimpleNamespace(result=lambda: None)
        if sql.startswith("CREATE OR REPLACE TABLE"):
            self.created.append(re.search(r"TABLE `[^`]*\.(\w+)`", sql).group(1))
            self.modified[self.created[-1]] = T1
            self.caps.append(job_config.maximum_bytes_billed)
            return types.SimpleNamespace(result=lambda: None, total_bytes_billed=int(self.dry_gb * 1e9))
        if sql.startswith("SELECT COUNTIF(match_kind"):                     # PMA prior
            return types.SimpleNamespace(result=lambda: iter([self.prior]))
        assert sql.startswith("SELECT\n  (SELECT COUNT(*)"), sql[:60]          # the check
        return types.SimpleNamespace(result=lambda: iter([self.counts]))


@pytest.fixture
def client(monkeypatch):
    holder = {}

    def make(**kw):
        c = FakeClient(**kw)
        holder["c"] = c
        return c
    from google.cloud import bigquery
    monkeypatch.setattr(bigquery, "Client", lambda project: holder["c"])
    return make


def run(*extra):
    return L.main(["--project", P, *extra])


def test_build_creates_the_table_then_the_view(client, capsys):
    c = client()
    assert run() == 0
    assert c.created == ["link_enforcement_recall"] and len(c.views) == 1
    out = capsys.readouterr().out
    assert "40,447 links" in out and "19,256 recall" in out and "view links updated" in out


def test_if_changed_skips_when_links_are_newer(client, capsys):
    c = client(modified={"enforcement": T0, "recall": T0, "link_enforcement_recall": T1})
    assert run("--if-changed") == 0
    assert c.created == [] and c.views == []
    assert "nothing to build" in capsys.readouterr().out


def test_if_changed_builds_when_recall_is_newer(client):
    c = client(modified={"enforcement": T0, "recall": T1, "link_enforcement_recall": T0})
    assert run("--if-changed") == 0 and c.created == ["link_enforcement_recall"]


def test_stops_before_passing_the_budget(client):
    c = client(dry_gb=2.0)
    assert run("--max-gb", "1") == L.EXIT_OVER_BUDGET
    assert c.created == [] and c.views == []


def test_every_job_has_a_billing_cap(client):
    c = client()
    run("--max-gb", "0.5")
    assert c.caps and all(0 < cap <= 0.5e9 for cap in c.caps)


def test_a_failed_check_stops_before_the_view(client):
    c = client(counts=dict(links=10, duplicates=3, left_rows=10, right_rows=12,
                           left_unlinked=0, right_unlinked=2, other_event=0))
    assert run() == L.EXIT_CHECK_FAILED
    assert c.views == []


def test_estimate_only_creates_nothing(client, capsys):
    c = client()
    assert run("--estimate-only") == 0
    assert c.created == [] and c.views == []
    assert "link_enforcement_recall" in capsys.readouterr().out


def test_print_only_makes_no_gcp_call(monkeypatch, capsys):
    for mod in [m for m in sys.modules if m.startswith("google.cloud.bigquery")]:
        monkeypatch.delitem(sys.modules, mod)
    monkeypatch.setitem(sys.modules, "google.cloud.bigquery", None)       # import would fail
    assert run("--print-only") == 0
    out = capsys.readouterr().out
    assert "CREATE OR REPLACE TABLE" in out and "CREATE OR REPLACE VIEW" in out


def test_view_keeps_the_model_links_once_their_table_exists(client):
    c = client(modified={"enforcement": T0, "recall": T0, schemas.MODEL_LINK_TABLE: T0})
    assert run() == 0
    assert f"FROM `p.vigil_md_prod.{schemas.MODEL_LINK_TABLE}`" in c.views[0]
    assert "FROM `p.vigil_md_prod.link_enforcement_recall`" in c.views[0]


def test_view_has_only_the_exact_links_before_any_model_run(client):
    c = client()
    assert run() == 0
    assert schemas.MODEL_LINK_TABLE not in c.views[0]


def test_link_columns_and_tables_are_declared_once():
    names = [c for c, _ in schemas.LINK_COLUMNS]
    assert len(names) == len(set(names))
    assert schemas.link_table(P, "links") == "p.vigil_md_prod.links"
    with pytest.raises(ValueError):
        schemas.link_table(P, "maude")


def test_pma_links_wait_for_their_inputs_and_stay_out_of_the_view(client, caplog):
    """The day after merging, before PMA and the premarket tables exist: no failure."""
    c = client()
    assert run("--if-changed") == 0
    assert c.created == ["link_enforcement_recall"]
    assert "link_gudid_pma" not in c.views[0] and "link_recall_pma" not in c.views[0]
    assert "link_gudid_pma skipped: input table missing (gudid_premarket, pma)" in caplog.text


def test_all_link_tables_are_built_once_their_inputs_exist(client):
    have = {s: T0 for pair in schemas.LINK_TABLES.values() for s in pair}
    c = client(modified=have)
    assert run() == 0
    assert c.created == ["link_enforcement_recall", "link_gudid_pma", "link_recall_pma"]
    for name in c.created:
        assert f"FROM `p.vigil_md_prod.{name}`" in c.views[0]
