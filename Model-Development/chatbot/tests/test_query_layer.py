"""Tests for query_layer on the summary tables: SQL safety, partition lookups, the cost guard,
and result shaping.

BigQuery is a fake client (no network, no credentials, no cost). Which query a call is for
is recognised by the table it reads.
"""
import datetime as dt
import re
import types

import pytest
from google.cloud import bigquery

from query_layer import config, queries, summary
from query_layer.backend import BigQueryBackend, Budget, QueryBudgetExceeded
from query_layer.estimate import plan

INJECTION = "x'; DROP TABLE maude; --"
TABLE_TO_QUERY = {"entity_catalog": "catalog", "entity_counts": "counts",
                  "entity_problems": "problems", "entity_recalls": "recalls",
                  "entity_reports": "narrative_candidates", "maude_text": "narrative_texts",
                  "device_catalog": "device_details", "entity_possible_reports": "possible_devices",
                  "entity_premarket": "premarket"}


def name_of(sql):
    table = re.search(r"FROM `[^`]*\.(\w+)`", sql).group(1)
    return TABLE_TO_QUERY[table]


class FakeClient:
    """Dry runs return estimates[name] bytes; real runs return rows[name] and bill billed[name]."""
    def __init__(self, estimates=None, rows=None, billed=None):
        self.estimates, self.rows, self.billed = estimates or {}, rows or {}, billed or {}
        self.calls = []          # (name, job_config)

    def query(self, sql, job_config):
        name = name_of(sql)
        self.calls.append((name, job_config))
        if job_config.dry_run:
            return types.SimpleNamespace(total_bytes_processed=self.estimates.get(name, 100_000))
        rows = self.rows.get(name, [])
        return types.SimpleNamespace(result=lambda: iter(rows),
                                     total_bytes_billed=self.billed.get(name, 10_485_760))

    def get_table(self, table_id):
        return types.SimpleNamespace(modified=dt.datetime(2026, 11, 7, 6, 0))

    def real_runs(self):
        return [(n, c) for n, c in self.calls if not c.dry_run]


def backend(client, dataset="vigil_md_test"):
    return BigQueryBackend(project="p", dataset=dataset, client=client)


T = backend(FakeClient()).table


def entity_queries(entity_type="device", entity_id="dev:f0cdc15b4d63"):
    qs = [queries.counts(T, entity_type, entity_id), queries.problems(T, entity_type, entity_id),
          queries.recalls(T, entity_type, entity_id), queries.catalog(T, entity_type, entity_id),
          queries.narrative_candidates(T, entity_type, entity_id)]
    if entity_type == "device":
        qs.append(queries.device_details(T, entity_id))
    return qs


# ── buckets and keys ─────────────────────────────────────────────────────────

def test_bucket_matches_bigquery_and_the_pipeline():
    # the same values as Data-Pipeline/tests/test_build_summaries.py, computed by BigQuery
    keys = [("device", "dev:f0cdc15b4d63"), ("product_code", "LZG"), ("manufacturer", "respironics"),
            ("manufacturer", "medtronic minimed"), ("product_code", "ZZZ")]
    assert [config.entity_bucket(t, i) for t, i in keys] == [428, 627, 574, 407, 712]


def test_entity_params():
    assert queries.entity_params("product_code", " LZG ") == {
        "bucket": ("INT64", 627), "entity_type": ("STRING", "product_code"),
        "entity_id": ("STRING", "LZG")}
    with pytest.raises(ValueError):
        queries.entity_params("brand", "DreamStation")       # not an entity type
    with pytest.raises(ValueError):
        queries.entity_params("device", "  ")


# ── SQL safety and partition pruning ──────────────────────────────────────────

@pytest.mark.parametrize("entity_type", config.ENTITY_TYPES)
def test_every_query_is_read_only_binds_the_id_and_reads_one_partition(entity_type):
    for q in entity_queries(entity_type, INJECTION):
        queries.assert_read_only(q.sql)
        assert INJECTION not in q.sql and "DROP TABLE" not in q.sql
        assert "bucket = @bucket" in q.sql, q.name               # partition filter
        assert q.params["bucket"] == ("INT64", config.entity_bucket(entity_type, INJECTION.strip()))
        assert q.params["entity_id"] == ("STRING", INJECTION.strip())


@pytest.mark.parametrize("sql", [
    "DELETE FROM t WHERE TRUE", "SELECT 1; DROP TABLE t", "UPDATE t SET a = 1",
    "WITH a AS (SELECT 1) INSERT INTO t SELECT * FROM a", "MERGE t USING s ON TRUE",
    "CREATE TABLE t AS SELECT 1", "EXPORT DATA OPTIONS() AS SELECT 1"])
def test_read_only_check_refuses_writes(sql):
    with pytest.raises(ValueError):
        queries.assert_read_only(sql)


def test_read_only_check_allows_column_names_that_contain_write_words():
    queries.assert_read_only("SELECT last_updated_at, 'drop it' AS note FROM t -- update later")


def test_backend_refuses_a_write_statement_before_calling_bigquery():
    client = FakeClient()
    bad = queries.Query("counts", "DELETE FROM `p.d.entity_counts` WHERE TRUE")
    with pytest.raises(ValueError):
        backend(client).run([bad], Budget())
    assert client.calls == []


def test_tables_come_from_the_configured_dataset():
    q = queries.problems(backend(FakeClient(), "vigil_md_dev").table, "product_code", "LZG")
    assert "`p.vigil_md_dev.entity_problems`" in q.sql and "vigil_md_prod" not in q.sql


def test_problems_keep_the_no_harm_row_and_the_top_n():
    q = queries.problems(T, "product_code", "LZG", top_n=7)
    assert "problem_type = 'no_harm' OR rank <= @top_n" in q.sql and q.params["top_n"] == ("INT64", 7)


def test_device_details_reads_device_catalog_by_bucket():
    q = queries.device_details(T, "dev:f0cdc15b4d63")
    assert "bucket = @bucket AND device_id = @entity_id" in q.sql
    assert q.params == {"bucket": ("INT64", 428), "entity_id": ("STRING", "dev:f0cdc15b4d63")}


def test_narrative_texts_prune_by_month_and_report():
    q = queries.narrative_texts(T, ["11", "12"], ["2026-09-30"], max_chars=300, min_chars=40)
    assert "t._part_date IN UNNEST(@dates)" in q.sql and "IN UNNEST(@report_keys)" in q.sql
    assert q.params["dates"] == ("ARRAY<DATE>", ["2026-09-30"])
    assert q.params["max_chars"] == ("INT64", 300) and q.params["min_chars"] == ("INT64", 40)


def test_parameters_become_bigquery_parameters():
    q = queries.narrative_candidates(T, "device", "dev:1")
    params = {p.name: p for p in BigQueryBackend._bq_params(q)}
    assert isinstance(params["event_types"], bigquery.ArrayQueryParameter)
    assert params["bucket"].type_ == "INT64" and params["entity_id"].value == "dev:1"


# ── cost guard ────────────────────────────────────────────────────────────────

def test_default_cap_is_half_a_gigabyte():
    assert config.MAX_GB_PER_QUESTION == 0.5


def test_over_budget_runs_nothing():
    client = FakeClient(estimates={"counts": 0.3e9, "problems": 0.3e9})
    with pytest.raises(QueryBudgetExceeded, match="0.60 GB"):
        backend(client).run([queries.counts(T, "device", "dev:1"),
                             queries.problems(T, "device", "dev:1")], Budget(max_gb=0.5))
    assert client.real_runs() == []


def test_under_budget_runs_with_maximum_bytes_billed_and_tracks_spend():
    client = FakeClient(billed={"counts": 10_485_760},
                        rows={"counts": [{"year": 2025, "event_type": "Injury", "reports": 3}]})
    budget = Budget(max_gb=0.5)
    (rows,), (rec,) = backend(client).run([queries.counts(T, "device", "dev:1")], budget)
    (_, cfg), = client.real_runs()
    assert cfg.maximum_bytes_billed == 500_000_000
    assert rows == [{"year": 2025, "event_type": "Injury", "reports": 3}]
    assert budget.spent_gb == pytest.approx(0.0105, abs=1e-4) and rec.params["entity_id"] == "dev:1"


def test_budget_is_shared_across_steps_of_one_question():
    client = FakeClient(estimates={"counts": 0.3e9, "catalog": 0.3e9}, billed={"counts": 300_000_000})
    b, budget = backend(client), Budget(max_gb=0.5)
    b.run([queries.counts(T, "device", "dev:1")], budget)
    with pytest.raises(QueryBudgetExceeded):
        b.run([queries.catalog(T, "device", "dev:1")], budget)


def test_dates_come_back_as_iso_strings():
    client = FakeClient(rows={"catalog": [{"title": "X", "d": dt.date(2026, 9, 30)}]})
    (rows,), _ = backend(client).run([queries.catalog(T, "device", "dev:1")], Budget())
    assert rows[0]["d"] == "2026-09-30"


# ── shaping ───────────────────────────────────────────────────────────────────

def test_summarize_counts():
    rows = [{"year": 2024, "event_type": "Injury", "reports": 3},
            {"year": 2025, "event_type": "Injury", "reports": 2},
            {"year": 2025, "event_type": "Death", "reports": 1},
            {"year": None, "event_type": "(none)", "reports": 4}]
    out = summary.summarize_counts(rows)
    assert out["total_reports"] == 10
    assert out["by_event_type"] == {"Injury": 5, "(none)": 4, "Death": 1}
    assert out["by_year"] == {2024: {"Injury": 3}, 2025: {"Injury": 2, "Death": 1}}
    assert out["model_reports"] == 0                       # a table built before model links


def test_summarize_counts_adds_up_the_model_linked_reports():
    rows = [{"year": 2024, "event_type": "Injury", "reports": 3, "model_reports": 1},
            {"year": 2025, "event_type": "Death", "reports": 2, "model_reports": 2},
            {"year": 2025, "event_type": "Injury", "reports": 4, "model_reports": None}]
    out = summary.summarize_counts(rows)
    assert (out["total_reports"], out["model_reports"]) == (9, 3)
    assert out["model_by_event_type"] == {"Injury": 1, "Death": 2}


def test_counts_note_shows_the_split_for_devices_only():
    note = summary.counts_note("device", {"total_reports": 1240, "model_reports": 190})
    assert note.startswith("1,050 reports carry this device's UDI and 190 were matched to it by "
                           "device details")
    assert "can be wrong" in note
    all_matched = summary.counts_note("device", {"total_reports": 190, "model_reports": 190})
    assert all_matched == summary.MODEL_LINK_NOTE_ALL and "None of these reports has a UDI" in all_matched
    assert summary.counts_note("device", {"total_reports": 5, "model_reports": 0}) == summary.LINK_NOTE["device"]
    assert summary.counts_note("manufacturer", {"total_reports": 5, "model_reports": 4}) == \
        summary.LINK_NOTE["manufacturer"]


def test_possible_matches_are_counted_apart_and_never_in_the_totals():
    rows = [{"year": 2024, "event_type": "Injury", "reports": 3, "model_reports": 1, "possible_reports": 2},
            # only possible matches for this year and type: no year or event type in the totals
            {"year": 2023, "event_type": "Death", "reports": 0, "model_reports": 0, "possible_reports": 4},
            {"year": 2025, "event_type": "Injury", "reports": 2, "model_reports": 0, "possible_reports": None}]
    out = summary.summarize_counts(rows)
    assert (out["total_reports"], out["model_reports"], out["possible_reports"]) == (5, 1, 6)
    assert out["by_event_type"] == {"Injury": 5} and out["by_year"] == {2024: {"Injury": 3}, 2025: {"Injury": 2}}
    assert out["possible_by_event_type"] == {"Injury": 2, "Death": 4}
    # a table built before possible matches existed
    assert summary.summarize_counts([{"year": 2024, "event_type": "Injury", "reports": 3}])["possible_reports"] == 0


def test_counts_note_names_possible_matches_last_for_devices_only():
    note = summary.counts_note("device", {"total_reports": 1240, "model_reports": 190, "possible_reports": 42})
    assert note.startswith("1,050 reports carry this device's UDI")
    assert note.endswith("Possible matches: 42 more reports may be about this device, but their details "
                         "also match another device. They are not counted above.")
    one = summary.counts_note("device", {"total_reports": 5, "model_reports": 0, "possible_reports": 1})
    assert one == (summary.LINK_NOTE["device"] + " Possible matches: 1 more report may be about this "
                   "device, but its details also match another device. It is not counted above.")
    # a device with possible matches only still says so next to its 0
    assert "Possible matches: 3 more" in summary.counts_note("device", {"total_reports": 0, "possible_reports": 3})
    assert summary.counts_note("manufacturer", {"total_reports": 5, "possible_reports": 4}) == \
        summary.LINK_NOTE["manufacturer"]
    assert summary.counts_note("product_code", {"total_reports": 5, "possible_reports": 4}) is None


def test_counts_query_works_with_and_without_the_model_column():
    q = queries.counts(T, "device", "dev:1")
    assert "SELECT * EXCEPT (bucket, entity_type, entity_id)" in q.sql   # no fixed column list
    queries.assert_read_only(q.sql)


def test_summarize_problems():
    rows = [{"problem_type": "device", "problem_term": "Break", "reports": 2},
            {"problem_type": "device", "problem_term": "Leak", "reports": 5},
            {"problem_type": "patient", "problem_term": "Pain", "reports": 1},
            {"problem_type": "no_harm", "problem_term": None, "reports": 9}]
    out = summary.summarize_problems(rows)
    assert [t["term"] for t in out["device"]] == ["Leak", "Break"]
    assert out["patient"] == [{"term": "Pain", "reports": 1}] and out["no_harm_reports"] == 9


@pytest.mark.parametrize("text, length, expected", [
    ("short text", 10, "short text"),
    ("word " * 200, 1000, ("word " * 120).rstrip() + "…"),
    ("abc " * 100 + "x" * 600, 1000, ("abc " * 100).rstrip() + "…"),
])
def test_excerpt(text, length, expected):
    assert summary.excerpt(text, length, 600) == expected


def text_row(key, et, date, text_key="1", text="t" * 80):
    return {"mdr_report_key": key, "mdr_text_key": text_key, "event_type": et,
            "date_received": date, "text_length": len(text), "text": text}


def test_pick_narratives_takes_event_types_in_turn_newest_first():
    rows = [text_row("1", "Malfunction", "2026-09-01"), text_row("2", "Malfunction", "2026-09-05"),
            text_row("3", "Injury", "2026-08-01"), text_row("4", "Death", "2026-01-01"),
            text_row("5", "Injury", "2026-09-09"), text_row("5", "Injury", "2026-09-09", "2")]
    picked = summary.pick_narratives(rows, n=4)
    assert [r["mdr_report_key"] for r in picked] == ["4", "5", "2", "3"]
    assert len({r["mdr_report_key"] for r in picked}) == 4


# ── end to end on the fake client ────────────────────────────────────────────

def test_device_summary():
    client = FakeClient(rows={
        "catalog": [{"title": "DreamStation", "subtitle": "Respironics, Inc.", "product_codes": ["BZD"]}],
        "counts": [{"year": 2025, "event_type": "Death", "reports": 1},
                   {"year": 2025, "event_type": "Malfunction", "reports": 4}],
        "problems": [{"problem_type": "device", "problem_term": "Battery Problem", "reports": 3},
                     {"problem_type": "no_harm", "problem_term": None, "reports": 2}],
        "recalls": [{"recall_number": "Z-1", "recall_class": "Class I", "total_recalls": 1}]})
    out = summary.device_summary(backend(client), "device", "dev:f0cdc15b4d63", Budget())
    assert out["entity"] == {"type": "device", "id": "dev:f0cdc15b4d63", "found": True,
                             "title": "DreamStation", "subtitle": "Respironics, Inc.",
                             "product_codes": ["BZD"]}
    assert out["counts"]["total_reports"] == 5 and "UDI" in out["counts_note"]
    assert out["problems"]["device"] == [{"term": "Battery Problem", "reports": 3}]
    assert out["recalls"]["total"] == 1 and "total_recalls" not in out["recalls"]["shown"][0]
    assert [s["query"] for s in out["sources"]] == ["catalog", "counts", "problems", "recalls"]
    assert set(out["data_as_of"]) == {"entity_catalog", "entity_counts", "entity_problems",
                                      "entity_recalls"}


# ── status box (recall status and reports, over all of an entity's records) ──────

STATUS_ROW = {"recall_number": "Z-2", "recall_class": "Class II", "record_date": "2025-03-14",
              "recall_status": "Open, Classified", "total_recalls": 3, "status_open": 1,
              "status_completed": 0, "status_terminated": 2, "status_open_class": "Class II",
              "status_open_first": dt.date(2025, 3, 14), "status_open_latest": dt.date(2025, 3, 14),
              "status_past_class": "Class I", "status_past_first": "2019-05-02",
              "status_past_latest": "2021-08-30"}


def test_the_recall_query_counts_status_over_all_recalls_without_more_tables():
    q = queries.recalls(T, "device", "dev:1")
    queries.assert_read_only(q.sql)
    assert q.tables == ("entity_recalls",)
    for col in queries.RECALL_WINDOW_COLUMNS:
        assert f"AS {col}" in q.sql
    # past = completed or terminated only: a recall without a status is neither open nor past
    assert "IF(recall_status IN ('Completed', 'Terminated'), recall_class, NULL)" in q.sql


def test_recall_status_reads_the_window_columns():
    s = summary.recall_status([STATUS_ROW, {**STATUS_ROW, "recall_number": "Z-1"}])
    assert s == {"total": 3, "open": 1, "completed": 0, "terminated": 2, "open_class": "Class II",
                 "open_first": "2025-03-14", "open_latest": "2025-03-14", "past_class": "Class I",
                 "past_first": "2019-05-02", "past_latest": "2021-08-30"}
    assert summary.recall_status([])["total"] == 0 and summary.recall_status([])["open"] == 0
    assert summary.recall_status([{"recall_number": "Z-1", "total_recalls": 1}]) is None  # older rows


def test_report_status_is_taken_before_filters():
    counts = summary.summarize_counts([{"year": 2019, "event_type": "Death", "reports": 1},
                                       {"year": 2024, "event_type": "Malfunction", "reports": 6}])
    assert summary.report_status(counts) == {"total": 7, "deaths": 1, "injuries": 0,
                                             "malfunctions": 6, "first_year": 2019,
                                             "last_year": 2024}
    assert summary.report_status(summary.summarize_counts([]))["last_year"] is None


def test_the_device_summary_has_a_status_and_no_status_columns_in_the_recalls():
    client = FakeClient(rows={
        "catalog": [{"title": "DreamStation", "subtitle": "Respironics, Inc.", "product_codes": ["BZD"]}],
        "counts": [{"year": 2025, "event_type": "Malfunction", "reports": 4}],
        "recalls": [STATUS_ROW]})
    out = summary.device_summary(backend(client), "device", "dev:f0cdc15b4d63", Budget())
    assert out["status"]["recalls"]["open"] == 1 and out["status"]["reports"]["total"] == 4
    assert not set(out["recalls"]["shown"][0]) & set(queries.RECALL_WINDOW_COLUMNS)


def test_possible_devices_query_reads_one_partition_and_counts_every_other_device():
    q = queries.possible_devices(T, "device", "dev:1")
    queries.assert_read_only(q.sql)
    assert "FROM `p.vigil_md_test.entity_possible_reports`, UNNEST(other_device_ids) AS other" in q.sql
    assert queries.ENTITY_FILTER in q.sql and "COUNT(*) OVER () AS total_devices" in q.sql
    assert q.params["limit"] == ("INT64", config.POSSIBLE_OTHERS) and q.tables == ("entity_possible_reports",)


POSSIBLE_COUNTS = [{"year": 2025, "event_type": "Malfunction", "reports": 4, "model_reports": 1,
                    "possible_reports": 7}]


def test_a_device_with_possible_matches_names_the_other_devices():
    client = FakeClient(rows={
        "catalog": [{"title": "PENTAX Medical", "subtitle": "PENTAX MEDICAL CORPORATION", "product_codes": []}],
        "counts": POSSIBLE_COUNTS,
        "possible_devices": [{"device_id": "dev:a", "reports": 5, "total_devices": 4},
                             {"device_id": "dev:b", "reports": 2, "total_devices": 4}]})
    names = {"dev:a": ("PENTAX", "HOYA CORPORATION")}            # dev:b is not in the index
    out = summary.device_summary(backend(client), "device", "dev:x", Budget(), names=lambda ids: names)
    assert out["possible_others"] == [
        {"id": "dev:a", "title": "PENTAX", "subtitle": "HOYA CORPORATION", "reports": 5},
        {"id": "dev:b", "title": None, "subtitle": None, "reports": 2}]
    assert out["possible_others_total"] == 4
    assert out["counts_note"].endswith(
        "Possible matches: 7 more reports may be about this device, but their details also match "
        "PENTAX (HOYA CORPORATION) or 3 other devices. They are not counted above.")
    assert [s["query"] for s in out["sources"]][-1] == "possible_devices"
    assert "entity_possible_reports" in out["data_as_of"]


def test_the_other_devices_are_read_only_when_there_are_possible_matches():
    for counts, kind in ((POSSIBLE_COUNTS, "manufacturer"),
                         ([{"year": 2025, "event_type": "Malfunction", "reports": 4}], "device")):
        client = FakeClient(rows={"counts": counts})
        out = summary.device_summary(backend(client), kind, "x", Budget())
        assert "possible_devices" not in [n for n, _ in client.calls]
        assert out["possible_others"] == [] and out["possible_others_total"] == 0


def test_without_names_the_note_says_another_device():
    client = FakeClient(rows={"counts": POSSIBLE_COUNTS,
                              "possible_devices": [{"device_id": "dev:a", "reports": 7, "total_devices": 1}]})
    out = summary.device_summary(backend(client), "device", "dev:x", Budget())
    assert "also match another device. They are not counted above." in out["counts_note"]


@pytest.mark.parametrize("others,total,text", [
    ([], 0, "another device"),
    ([{"title": "A", "subtitle": "Acme"}], 1, "A (Acme)"),
    ([{"title": "A", "subtitle": "A"}], 1, "A"),                         # company = title: once
    ([{"title": "A", "subtitle": ""}, {"title": "B", "subtitle": "Beta"}], 2, "A or B (Beta)"),
    ([{"title": "A", "subtitle": ""}, {"title": "B", "subtitle": ""}, {"title": "C", "subtitle": ""}], 3,
     "A, B or C"),
    ([{"title": "A", "subtitle": ""}, {"title": "B", "subtitle": ""}, {"title": "C", "subtitle": ""}], 5,
     "A, B, C or 2 other devices"),
    ([{"title": "A", "subtitle": ""}, {"title": None, "subtitle": None}], 2, "A or 1 other device"),
    ([{"title": None, "subtitle": None}], 1, "another device"),
])
def test_other_devices_text(others, total, text):
    assert summary.other_devices_text(others, total) == text


def test_unknown_entity_is_reported_not_found():
    out = summary.device_summary(backend(FakeClient()), "product_code", "ZZZ", Budget())
    assert out["entity"]["found"] is False and out["counts"]["total_reports"] == 0


def test_narratives_reads_texts_only_for_the_candidate_reports():
    client = FakeClient(rows={
        "narrative_candidates": [{"mdr_report_key": "7", "event_type": "Injury", "record_date": "2026-09-30"},
                                 {"mdr_report_key": "8", "event_type": "Death", "record_date": "2026-08-02"}],
        "narrative_texts": [text_row("7", "Injury", "2026-09-30", text="a " * 400),
                            text_row("8", "Death", "2026-08-02")]})
    out = summary.narratives(backend(client), "device", "dev:1", n=5, max_chars=100, budget=Budget())
    (_, cfg), = [c for c in client.real_runs() if c[0] == "narrative_texts"]
    params = {p.name: p for p in cfg.query_parameters}
    assert sorted(params["report_keys"].values) == ["7", "8"]
    assert [str(d) for d in params["dates"].values] == ["2026-08-02", "2026-09-30"]
    assert [e["event_type"] for e in out["excerpts"]] == ["Death", "Injury"]
    assert out["excerpts"][1]["shortened"] and out["excerpts"][1]["text"].endswith("…")


def test_narratives_without_candidates_runs_no_text_query():
    client = FakeClient()
    out = summary.narratives(backend(client), "device", "dev:1", budget=Budget())
    assert out["excerpts"] == [] and [n for n, _ in client.real_runs()] == ["narrative_candidates"]


def test_identity_for_a_device_and_for_a_product_code():
    client = FakeClient(rows={"device_details": [{"name": "DreamStation", "company": "Respironics"}],
                              "catalog": [{"title": "Product code LZG", "top_names": ["OMNIPOD"]}]})
    dev = summary.identity(backend(client), "device", "dev:1", Budget())
    assert dev["details"] == {"name": "DreamStation", "company": "Respironics"}
    pc = summary.identity(backend(client), "product_code", "LZG", Budget())
    assert pc["details"]["top_names"] == ["OMNIPOD"]
    assert summary.identity(backend(FakeClient()), "device", "dev:none", Budget())["entity"]["found"] is False


def test_estimate_plan_covers_every_query():
    names = [q.name for q in plan(backend(FakeClient()), "device", "dev:1", months=2)]
    assert names == ["catalog", "counts", "problems", "recalls", "narrative_candidates",
                     "narrative_texts", "device_details"]
    assert "device_details" not in [q.name for q in plan(backend(FakeClient()), "product_code", "LZG", 2)]


# ── parallel runs and remembered table dates (API speed) ──────────────────────

def test_parallel_runs_keep_the_order_and_add_up_the_bill():
    rows = {"counts": [{"year": 2024, "event_type": "Death", "reports": 1}],
            "catalog": [{"entity_type": "device", "entity_id": "dev:f0cdc15b4d63", "title": "X"}]}
    client = FakeClient(rows=rows, billed={"counts": 20_000_000, "catalog": 10_485_760})
    b, budget = backend(client), Budget(max_gb=0.5)
    qs = [queries.counts(b.table, "device", "dev:f0cdc15b4d63"),
          queries.catalog(b.table, "device", "dev:f0cdc15b4d63")]
    (cnt, cat), records = b.run(qs, budget)
    assert cnt == rows["counts"] and cat == rows["catalog"]
    assert [r.name for r in records] == ["counts", "catalog"]
    assert budget.spent_gb == pytest.approx((20_000_000 + 10_485_760) / 1e9)


def test_each_parallel_job_is_capped_so_together_they_fit_the_budget():
    client = FakeClient(estimates={"counts": 100_000_000, "catalog": 50_000_000})
    b, budget = backend(client), Budget(max_gb=0.5)
    qs = [queries.counts(b.table, "device", "dev:f0cdc15b4d63"),
          queries.catalog(b.table, "device", "dev:f0cdc15b4d63")]
    b.run(qs, budget)
    caps = {n: c.maximum_bytes_billed for n, c in client.real_runs()}
    # each job: what is left minus the other job's estimate
    assert caps == {"counts": 500_000_000 - 50_000_000, "catalog": 500_000_000 - 100_000_000}
    est = {"counts": 100_000_000, "catalog": 50_000_000}
    # any one job billing up to its cap, the others their estimates: still within the budget
    for name, cap in caps.items():
        assert cap + sum(v for k, v in est.items() if k != name) <= 500_000_000


def test_table_dates_are_remembered_then_refreshed():
    now = [0.0]

    class Counting(FakeClient):
        def __init__(self):
            super().__init__()
            self.table_calls = 0

        def get_table(self, table_id):
            self.table_calls += 1
            return super().get_table(table_id)

    client = Counting()
    b = BigQueryBackend(project="p", dataset="d", client=client, clock=lambda: now[0])
    first = b.data_as_of(["entity_counts", "entity_catalog"])
    b.data_as_of(["entity_counts", "entity_catalog"])
    assert client.table_calls == 2 and first["entity_counts"].startswith("2026-11-07")
    now[0] = 299.0
    b.data_as_of(["entity_counts"])
    assert client.table_calls == 2                  # still within 5 minutes
    now[0] = 300.0
    b.data_as_of(["entity_counts"])
    assert client.table_calls == 3                  # refreshed


# ── premarket submissions (website pages only) ──────────────────────────────

PREMARKET_ROWS = [
    {"matched_by": "udi", "kind": "pma", "submission_number": "P970003", "cited_supplements": ["S050"],
     "udis": 3, "in_fda_data": True, "device_name": "PACEMAKER", "decision_code": "APPR",
     "decision_date": dt.date(1997, 6, 1), "supplements": 120, "total": 2, "pma_total": 1},
    {"matched_by": "udi", "kind": "510k", "submission_number": "K123456", "cited_supplements": [],
     "udis": 1, "in_fda_data": None, "device_name": None, "decision_code": None,
     "decision_date": None, "supplements": None, "total": 2, "pma_total": 1},
]


def test_premarket_query_reads_one_partition_pmas_first():
    q = queries.premarket(T, "device", "dev:1")
    queries.assert_read_only(q.sql)
    assert "FROM `p.vigil_md_test.entity_premarket`" in q.sql and queries.ENTITY_FILTER in q.sql
    assert "ORDER BY kind != 'pma', decision_date DESC" in q.sql
    assert q.params["limit"] == ("INT64", config.MAX_PREMARKET) and q.tables == ("entity_premarket",)


def test_premarket_query_binds_the_entity_never_pastes_it():
    q = queries.premarket(T, "manufacturer", INJECTION)
    assert INJECTION not in q.sql and q.params["entity_id"] == ("STRING", INJECTION.strip())


def test_device_page_has_premarket_when_asked():
    client = FakeClient(rows={"catalog": [{"title": "X", "subtitle": "Y", "product_codes": []}],
                              "premarket": PREMARKET_ROWS})
    out = summary.device_summary(backend(client), "device", "dev:1", Budget(), premarket=True)
    pre = out["premarket"]
    assert pre["total"] == 2 and pre["pma_total"] == 1 and len(pre["shown"]) == 2
    assert "total" not in pre["shown"][0] and "pma_total" not in pre["shown"][0]
    assert "510(k)" in pre["note"] and "does not" in pre["note"]       # no PMA is not "unapproved"
    assert "premarket" in [s["query"] for s in out["sources"]]


def test_premarket_is_left_out_for_the_chatbot():
    client = FakeClient()
    out = summary.device_summary(backend(client), "device", "dev:1", Budget())
    assert "premarket" not in out and "premarket" not in [n for n, _ in client.calls]


class NoPremarketTable(FakeClient):
    """A dataset without entity_premarket (before the PMA rollout, or vigil_md_dev)."""
    def get_table(self, table_id):
        if table_id.endswith(".entity_premarket"):
            from google.api_core.exceptions import NotFound
            raise NotFound(table_id)
        return super().get_table(table_id)


def test_a_dataset_without_the_table_still_shows_the_page():
    client = NoPremarketTable()
    out = summary.device_summary(backend(client), "product_code", "LZG", Budget(), premarket=True)
    assert out["premarket"] is None and out["entity"]["found"] is False
    assert "premarket" not in [n for n, _ in client.calls]


def test_has_table_is_remembered():
    class Counting(NoPremarketTable):
        n = 0

        def get_table(self, table_id):
            Counting.n += 1
            return super().get_table(table_id)
    now = [0.0]
    b = BigQueryBackend(project="p", dataset="d", client=Counting(), clock=lambda: now[0])
    assert b.has_table("entity_premarket") is False and b.has_table("entity_premarket") is False
    assert b.has_table("entity_counts") is True and Counting.n == 2
    now[0] += 10_000                                          # after the TTL: asked again
    assert b.has_table("entity_premarket") is False and Counting.n == 3


@pytest.mark.parametrize("kind", config.ENTITY_TYPES)
def test_every_entity_type_has_a_premarket_note(kind):
    assert summary.summarize_premarket(kind, [])["note"]
    assert summary.summarize_premarket(kind, [])["total"] == 0
