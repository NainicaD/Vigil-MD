"""Tests for scripts/warehouse/build_summaries.py (the daily summary tables).

SQL is checked as text; BigQuery is a fake client (no GCP).
"""
import datetime as dt
import hashlib
import re
import sys
import types

import pytest

from scripts.warehouse import build_summaries as S
from scripts.warehouse import schemas
from scripts.warehouse import summary_config as cfg

P, DS = "p", "vigil_md_prod"


# ── SQL ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", list(schemas.SUMMARY_TABLES))
def test_every_table_selects_its_schema_columns(name):
    sql, _ = S.create_sql(name, P, DS)
    for col, _ in schemas.SUMMARY_TABLES[name]:
        assert re.search(rf"\b{col}\b", sql), (name, col)


@pytest.mark.parametrize("name", list(schemas.SUMMARY_TABLES))
def test_tables_are_partitioned_by_entity_bucket(name):
    sql, _ = S.create_sql(name, P, DS)
    assert f"PARTITION BY RANGE_BUCKET(bucket, GENERATE_ARRAY(0, {cfg.BUCKETS}, 1))" in sql
    expected = (cfg.bucket_sql("'device'", "device_id") if name == "device_catalog"
                else cfg.bucket_sql("entity_type", "entity_id"))
    assert f"SELECT *, {expected} AS bucket" in sql


def test_bucket_matches_bigquery():
    # values computed by BigQuery with bucket_sql() on 2026-11-07
    keys = [("device", "dev:f0cdc15b4d63"), ("product_code", "LZG"), ("manufacturer", "respironics"),
            ("manufacturer", "medtronic minimed"), ("product_code", "ZZZ")]
    assert [cfg.entity_bucket(t, i) for t, i in keys] == [428, 627, 574, 407, 712]
    assert all(0 <= cfg.entity_bucket("device", f"dev:{n}") < cfg.BUCKETS for n in range(200))


@pytest.mark.parametrize("name", list(schemas.SUMMARY_TABLES))
def test_create_writes_only_its_summary_table_in_the_dataset(name):
    sql, _ = S.create_sql(name, P, DS)
    assert sql.startswith(f"CREATE OR REPLACE TABLE `{P}.{DS}.{name}`")
    assert sql.count("CREATE") == 1 and "INSERT" not in sql and "DELETE" not in sql
    for src in schemas.SUMMARY_SOURCES:                 # sources are only read
        assert f"CREATE OR REPLACE TABLE `{P}.{DS}.{src}`" not in sql


# Reserved words BigQuery refuses as names (a CTE "rows" broke the first dev build)
RESERVED = {"rows", "range", "groups", "rollup", "window", "lookup", "hash", "within",
            "contains", "partition", "proto", "struct", "array", "default"}


@pytest.mark.parametrize("name", list(schemas.SUMMARY_TABLES))
def test_no_reserved_word_is_used_as_a_name(name):
    sql, _ = S.select_sql(name, P, DS)
    names = re.findall(r"(?:WITH|,)\s*(\w+)\s+AS\s*\(", sql) + re.findall(r"\bAS\s+(\w+)\b(?!\s*<)", sql)   # not CAST(... AS ARRAY<...>)
    assert not {n.lower() for n in names} & RESERVED, (name, names)


def test_unknown_or_protected_targets_are_refused():
    with pytest.raises(ValueError):
        S.create_sql("maude", P, DS)
    with pytest.raises(ValueError):
        S.create_sql("device_catalog", P, "vigil_md_processed")


def test_build_order_respects_what_each_table_reads():
    for name, needs in S.NEEDS.items():
        assert all(S.ORDER.index(d) < S.ORDER.index(name) for d in needs), name
        sql, _ = S.select_sql(name, P, DS)
        for other in schemas.SUMMARY_TABLES:
            if f"`{P}.{DS}.{other}`" in sql:
                assert other in needs, (name, other)


def test_device_id_matches_the_chatbot_search_index():
    # chatbot device_search: "dev:" + sha1(f"{company_norm}|{brand_key}").hexdigest()[:12]
    sql, _ = S.select_sql("device_catalog", P, DS)
    assert "CONCAT('dev:', SUBSTR(TO_HEX(SHA1(CONCAT(n.company_norm, '|', n.brand_key))), 1, 12))" in sql
    assert "dev:" + hashlib.sha1(b"respironics|dreamstation").hexdigest()[:12] == "dev:f0cdc15b4d63"


def test_brand_key_uses_the_search_index_normalization():
    sql, _ = S.select_sql("device_catalog", P, DS)
    assert "TRIM(REGEXP_REPLACE(LOWER(device_name_raw), r'[^a-z0-9]+', ' ')) AS brand_key" in sql


def test_reports_count_once_per_entity():
    sql, _ = S.select_sql("entity_reports", P, DS, model_links=True)
    assert "GROUP BY source_record_id" in sql                          # one row per report
    assert "FROM links GROUP BY entity_type, entity_id, source_record_id" in sql    # one per entity
    counts, _ = S.select_sql("entity_counts", P, DS)
    assert "COUNTIF(NOT possible) AS reports" in counts and "IFNULL(event_type, '(none)')" in counts


def test_model_links_add_device_reports_marked_model():
    sql, _ = S.select_sql("entity_reports", P, DS, model_links=True)
    assert f"FROM `{P}.{DS}.link_maude_gudid_model` AS m JOIN udi_device AS d ON d.udi = m.right_id" in sql
    assert "SPLIT(m.left_id, '|')[OFFSET(0)] AS source_record_id" in sql   # report = source_record_id
    assert "IF(LOGICAL_OR(link_method = 'udi'), 'udi', ANY_VALUE(link_method)) AS link_method" in sql
    counts, _ = S.select_sql("entity_counts", P, DS)
    assert "COUNTIF(link_method = 'model') AS model_reports" in counts


def test_only_reported_devices_under_one_site_device_are_confident_model_links():
    sql, _ = S.select_sql("entity_reports", P, DS, model_links=True)
    assert "ARRAY_AGG(DISTINCT device_id ORDER BY device_id) AS devices\n  FROM model_device GROUP BY left_id" in sql
    assert ("SELECT 'device', devices[OFFSET(0)], source_record_id, 'model'\n"
            "  FROM model_left WHERE ARRAY_LENGTH(devices) = 1") in sql


def test_possible_matches_are_reported_devices_under_two_or_more_site_devices():
    sql, _ = S.select_sql("entity_possible_reports", P, DS, model_links=True)
    assert "FROM model_left AS l, UNNEST(l.devices) AS device_id\n  WHERE ARRAY_LENGTH(l.devices) >= 2" in sql
    # the other devices, without the row's own device
    assert "ARRAY(SELECT o FROM UNNEST(l.devices) AS o WHERE o != device_id) AS others" in sql
    assert "ARRAY(SELECT DISTINCT o FROM UNNEST(p.others) AS o ORDER BY o) AS other_device_ids" in sql
    assert "GROUP BY device_id, source_record_id" in sql             # one row per device and report


def test_a_possible_match_already_confident_on_that_device_is_left_out():
    # e.g. a report with two device rows: one has the device's UDI, the other is a possible match
    sql, _ = S.select_sql("entity_possible_reports", P, DS, model_links=True)
    confident = sql[sql.index("confident AS ("):sql.index("pairs AS (")]
    assert "JOIN udi_device AS d ON d.udi = r.udi_di" in confident
    assert "FROM model_left WHERE ARRAY_LENGTH(devices) = 1" in confident
    assert ("LEFT JOIN confident AS c ON c.device_id = p.device_id AND c.source_record_id = p.source_record_id\n"
            "WHERE c.device_id IS NULL") in sql


def test_without_model_links_the_possible_table_is_empty_with_the_same_columns():
    sql, _ = S.select_sql("entity_possible_reports", P, DS)
    assert "FROM UNNEST(CAST([] AS ARRAY<INT64>))" in sql and "link_maude_gudid_model" not in sql
    for col, _ in schemas.SUMMARY_TABLES["entity_possible_reports"]:
        if col != "bucket":
            assert f"AS {col}" in sql, col


def test_counts_keep_possible_matches_out_of_the_headline():
    sql, _ = S.select_sql("entity_counts", P, DS)
    assert f"FROM `{P}.{DS}.entity_possible_reports`" in sql
    assert "COUNTIF(NOT possible) AS reports" in sql and "COUNTIF(possible) AS possible_reports" in sql
    # catalog totals (search index, rankings) come from reports, so they stay confident-only
    catalog, _ = S.select_sql("entity_catalog", P, DS)
    assert "SUM(reports) AS reports" in catalog and "possible" not in catalog


def test_without_a_model_link_table_there_is_no_model_part():
    sql, _ = S.select_sql("entity_reports", P, DS)
    assert "link_maude_gudid_model" not in sql and "'model'" not in sql
    assert "'udi'" in sql                                               # the method is still recorded


def test_device_reports_come_from_exact_udi_links():
    sql, _ = S.select_sql("entity_reports", P, DS)
    assert "UNNEST(udi_dis) AS udi" in sql and "ON d.udi = r.udi_di" in sql


def test_problem_terms_are_parameters_and_ranked():
    sql, params = S.select_sql("entity_problems", P, DS)
    assert params["no_information"] == ("ARRAY<STRING>", list(cfg.NO_INFORMATION))
    assert params["no_harm"] == ("ARRAY<STRING>", list(cfg.NO_HARM))
    assert params["top_terms"] == ("INT64", cfg.TOP_TERMS)
    assert "QUALIFY rank <= @top_terms" in sql and "'no_harm' AS problem_type" in sql
    for term in cfg.NO_INFORMATION + cfg.NO_HARM:      # lists are bound, not pasted
        assert term not in sql


def test_device_recalls_need_a_shared_product_code_and_the_name_in_the_text():
    sql, params = S.select_sql("entity_recalls", P, DS)
    assert "JOIN r ON r.product_code = pc" in sql
    assert "STRPOS(r.words, CONCAT(' ', d.brand_key, ' ')) > 0" in sql
    assert params["min_brand_chars"] == ("INT64", cfg.MIN_BRAND_CHARS)
    assert {"'product_code'", "'manufacturer'", "'device_name'"} <= set(re.findall(r"'[a-z_]+'", sql))


def test_reports_and_recalls_carry_when_they_first_reached_prod():
    # The weekly digest selects rows first loaded in the last 7 days.
    reports, _ = S.select_sql("entity_reports", P, DS)
    assert "MIN(first_loaded_at) AS first_loaded_at" in reports and "r.first_loaded_at" in reports
    recalls, _ = S.select_sql("entity_recalls", P, DS)
    assert "r.first_loaded_at" in recalls.split("FROM links", 1)[0]


def test_catalog_totals_come_from_entity_counts():
    sql, _ = S.select_sql("entity_catalog", P, DS)
    assert f"FROM `{P}.{DS}.entity_counts`" in sql
    for et in schemas.ENTITY_TYPES:
        assert f"'{et}'" in sql


# ── staleness ─────────────────────────────────────────────────────────────────

T0 = dt.datetime(2026, 11, 7, 6, 0)


FRESH = {n: T0 + dt.timedelta(hours=1) for n in S.ORDER}
SOURCES0 = {n: T0 for n in schemas.SUMMARY_SOURCES}
LATER = T0 + dt.timedelta(hours=2)


def test_every_source_feeds_some_summary_table():
    used = {s for srcs in S.SOURCES.values() for s in srcs}
    assert used == set(schemas.SUMMARY_SOURCES) | {schemas.MODEL_LINK_TABLE} and set(S.SOURCES) == set(S.ORDER)


def test_a_new_load_of_model_links_rebuilds_the_report_tables():
    assert S.tables_to_build({**SOURCES0, schemas.MODEL_LINK_TABLE: LATER}, FRESH) == \
        ["entity_reports", "entity_possible_reports", "entity_counts", "entity_problems", "entity_catalog"]
    assert S.tables_to_build({**SOURCES0, schemas.MODEL_LINK_TABLE: None}, FRESH) == []   # no table yet


@pytest.mark.parametrize("changed, expected", [
    ({}, []),
    ({"recall": LATER}, ["entity_recalls"]),                         # the usual day
    ({"enforcement": LATER}, ["entity_recalls"]),
    ({"maude_problems": LATER}, ["entity_problems"]),
    ({"maude": LATER}, ["entity_reports", "entity_possible_reports", "entity_counts", "entity_problems", "entity_catalog"]),
    ({"gudid": LATER}, S.ORDER),                                     # new GUDID: everything
    ({"pma": LATER}, ["entity_premarket"]),                          # a PMA-only day
    ({"gudid_premarket": LATER}, ["entity_premarket"]),
])
def test_only_tables_whose_inputs_changed_are_rebuilt(changed, expected):
    assert S.tables_to_build({**SOURCES0, **changed}, FRESH) == expected


def test_missing_summary_tables_and_their_dependents_are_built():
    assert S.tables_to_build(SOURCES0, {**FRESH, "entity_reports": None}) == \
        ["entity_reports", "entity_counts", "entity_problems", "entity_catalog"]
    assert S.tables_to_build(SOURCES0, {}) == S.ORDER


def test_sources_listed_match_the_sql():
    for name in S.ORDER:
        sql, _ = S.select_sql(name, P, DS, model_links=True)
        read = {src for src in list(schemas.SUMMARY_SOURCES) + [schemas.MODEL_LINK_TABLE]
                if f"`{P}.{DS}.{src}`" in sql}
        assert read == set(S.SOURCES[name]), (name, read)


# ── main (fake BigQuery) ──────────────────────────────────────────────────────

class FakeClient:
    def __init__(self, modified=None, dry_gb=0.1, duplicates=0, bad_dry=None):
        self.modified = modified or {}
        self.dry_gb, self.duplicates = dry_gb, duplicates
        self.bad_dry = bad_dry          # sql -> True: the dry run fails like a SELECT that does not compile
        self.created, self.dropped = [], []

    def get_table(self, table_id):
        from google.api_core.exceptions import NotFound
        name = table_id.rsplit(".", 1)[-1]
        if name in S.ORDER and name in self.created:
            return types.SimpleNamespace(modified=T0, num_rows=10, num_bytes=1000)
        if self.modified.get(name) is None:
            raise NotFound(name)
        return types.SimpleNamespace(modified=self.modified[name], num_rows=10, num_bytes=1000)

    def query(self, sql, job_config=None):
        if job_config is not None and job_config.dry_run:
            if self.bad_dry and self.bad_dry(sql):
                from google.api_core.exceptions import BadRequest
                raise BadRequest("Unrecognized name: link_method at [5:16]")
            return types.SimpleNamespace(total_bytes_processed=int(self.dry_gb * 1e9))
        if sql.startswith("DROP TABLE IF EXISTS"):
            self.dropped.append(sql.rsplit(".", 1)[-1].rstrip("`"))
            return types.SimpleNamespace(result=lambda: None)
        if sql.startswith("SELECT COUNT(*) - COUNT(DISTINCT device_id)"):
            return types.SimpleNamespace(result=lambda: iter([types.SimpleNamespace(duplicates=self.duplicates)]))
        name = re.search(r"TABLE `[^`]*\.(\w+)`", sql).group(1)
        self.created.append(name)
        return types.SimpleNamespace(result=lambda: None, total_bytes_billed=int(self.dry_gb * 1e9),
                                     cap=job_config.maximum_bytes_billed)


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
    return S.main(["--project", P, *extra])


def test_build_reads_model_links_only_when_their_table_exists(client, monkeypatch):
    seen = []
    real = S.create_sql
    monkeypatch.setattr(S, "create_sql", lambda n, p, d, model_links=False: seen.append(model_links) or real(n, p, d, model_links))
    client(modified={s: T0 for s in schemas.SUMMARY_SOURCES})
    assert run("--model-links") == 0 and set(seen) == {False}
    seen.clear()
    client(modified={**{s: T0 for s in schemas.SUMMARY_SOURCES}, schemas.MODEL_LINK_TABLE: T0})
    assert run("--model-links") == 0 and set(seen) == {True}


def test_without_the_flag_model_links_are_ignored_even_when_their_table_exists(client, monkeypatch,
                                                                                capsys):
    # The live chatbot may not label model links yet: the switch keeps prod device counts UDI-only.
    seen = []
    real = S.create_sql
    monkeypatch.setattr(S, "create_sql", lambda n, p, d, model_links=False: seen.append(model_links) or real(n, p, d, model_links))
    client(modified={**{s: T0 for s in schemas.SUMMARY_SOURCES}, schemas.MODEL_LINK_TABLE: T0})
    assert run() == 0 and set(seen) == {False}
    assert "model links: off" in capsys.readouterr().out


def test_without_the_flag_a_new_load_of_model_links_rebuilds_nothing(client):
    newer = T0 + dt.timedelta(hours=1)
    modified = {**{s: T0 for s in schemas.SUMMARY_SOURCES}, **{n: newer for n in S.ORDER},
                schemas.MODEL_LINK_TABLE: newer + dt.timedelta(hours=1)}
    c = client(modified=modified)
    assert run("--if-changed") == 0 and c.created == []
    c = client(modified=modified)
    assert run("--if-changed", "--model-links") == 0 and \
        c.created == ["entity_reports", "entity_possible_reports", "entity_counts", "entity_problems", "entity_catalog"]


def test_print_only_shows_the_model_link_part_only_with_the_flag(capsys):
    assert run("--print-only") == 0 and schemas.MODEL_LINK_TABLE not in capsys.readouterr().out
    assert run("--print-only", "--model-links") == 0
    assert f"`{P}.vigil_md_prod.{schemas.MODEL_LINK_TABLE}`" in capsys.readouterr().out


def test_build_creates_every_table_in_order(client, capsys):
    c = client(modified={s: T0 for s in schemas.SUMMARY_SOURCES})
    assert run() == 0
    assert c.created == S.ORDER
    assert f"{len(schemas.SUMMARY_TABLES)} summary tables built" in capsys.readouterr().out


def test_if_changed_skips_when_summaries_are_newer(client, capsys):
    newer = T0 + dt.timedelta(hours=1)
    c = client(modified={**{s: T0 for s in schemas.SUMMARY_SOURCES}, **{n: newer for n in S.ORDER}})
    assert run("--if-changed") == 0 and c.created == []
    assert "nothing to build" in capsys.readouterr().out


def test_if_changed_builds_when_a_source_is_newer(client):
    old = T0 - dt.timedelta(days=1)
    c = client(modified={**{s: T0 for s in schemas.SUMMARY_SOURCES}, **{n: old for n in S.ORDER}})
    assert run("--if-changed") == 0 and c.created == S.ORDER


def test_if_changed_on_a_recall_only_day_rebuilds_entity_recalls_only(client, capsys):
    newer = T0 + dt.timedelta(hours=1)
    c = client(modified={**{s: T0 for s in schemas.SUMMARY_SOURCES}, **{n: newer for n in S.ORDER},
                         "recall": newer + dt.timedelta(hours=1)})
    assert run("--if-changed") == 0 and c.created == ["entity_recalls"]
    assert "rebuilding entity_recalls" in capsys.readouterr().out


def test_stops_before_passing_the_budget(client):
    c = client(modified={s: T0 for s in schemas.SUMMARY_SOURCES}, dry_gb=4.0)
    assert run("--max-gb", "10") == S.EXIT_OVER_BUDGET
    assert c.created == ["device_catalog", "entity_reports"]       # 8 GB built, 12 would pass 10


def test_duplicate_device_ids_stop_the_build(client):
    c = client(modified={s: T0 for s in schemas.SUMMARY_SOURCES}, duplicates=2)
    assert run() == S.EXIT_CHECK_FAILED and c.created == ["device_catalog"]


def test_pricing_reads_only_the_select():
    sql, _ = S.create_sql("entity_counts", P, DS)
    priced = S.priced_sql(sql)
    assert priced.startswith("SELECT *, MOD(") and "CREATE" not in priced and "PARTITION BY" not in priced.split("FROM (", 1)[0]


def test_drop_only_summary_tables():
    assert S.drop_sql("entity_reports", P, DS) == f"DROP TABLE IF EXISTS `{P}.{DS}.entity_reports`"
    for name in ("maude", "recall", "gudid", "load_log"):
        with pytest.raises(ValueError):
            S.drop_sql(name, P, DS)


def test_recreate_needs_confirmation(client, capsys):
    c = client(modified={s: T0 for s in schemas.SUMMARY_SOURCES})
    assert run("--recreate") == S.EXIT_OVER_BUDGET and c.created == [] and c.dropped == []
    assert "--yes-recreate" in capsys.readouterr().out


def test_recreate_drops_each_summary_table_before_building_it(client):
    c = client(modified={s: T0 for s in schemas.SUMMARY_SOURCES})
    assert run("--recreate", "--yes-recreate") == 0
    assert c.dropped == S.ORDER and c.created == S.ORDER


def test_estimate_only_creates_nothing(client, capsys):
    c = client(modified={s: T0 for s in schemas.SUMMARY_SOURCES})
    assert run("--estimate-only") == 0 and c.created == []
    assert "priced once device_catalog exist" in capsys.readouterr().out


def test_estimate_marks_a_table_whose_input_has_an_old_layout_and_goes_on(client, capsys):
    # entity_reports built before link_method existed: entity_counts' SELECT does not compile
    # against it. The real build rebuilds entity_reports first, so only the estimate is affected.
    newer = T0 + dt.timedelta(hours=1)
    c = client(modified={**{s: T0 for s in schemas.SUMMARY_SOURCES}, **{n: newer for n in S.ORDER}},
               bad_dry=lambda sql: "model_reports" in sql)
    assert run("--estimate-only") == 0 and c.created == []
    out = capsys.readouterr().out
    assert "entity_counts      n/a      (priced after entity_reports, entity_possible_reports is rebuilt" in out
    assert "entity_catalog" in out and "GB" in out.split("entity_catalog", 1)[1].splitlines()[0]


def test_a_dry_run_error_still_stops_a_real_build(client):
    from google.api_core.exceptions import BadRequest
    c = client(modified={s: T0 for s in schemas.SUMMARY_SOURCES}, bad_dry=lambda sql: "model_reports" in sql)
    with pytest.raises(BadRequest):
        run()
    assert c.created == ["device_catalog", "entity_reports", "entity_possible_reports"]


def test_a_dry_run_error_without_an_input_rebuilt_first_still_stops_the_estimate(client):
    from google.api_core.exceptions import BadRequest
    client(modified={s: T0 for s in schemas.SUMMARY_SOURCES}, bad_dry=lambda sql: "device_id" in sql)
    with pytest.raises(BadRequest):              # device_catalog has no input summary table
        run("--estimate-only")


# ── entity_premarket ──────────────────────────────────────────────────────────

def test_premarket_device_rows_come_from_the_gudid_records_of_the_device():
    sql, params = S.select_sql("entity_premarket", P, DS)
    assert params == {}
    assert f"FROM `{P}.{DS}.device_catalog` AS d, UNNEST(d.udi_dis) AS u" in sql
    assert f"JOIN `{P}.{DS}.gudid_premarket` AS p ON p.udi_di = u" in sql
    assert "'device' AS entity_type, device_id AS entity_id, 'udi' AS matched_by" in sql
    assert "GROUP BY device_id, kind, submission_number" in sql      # one row per device and number


def test_premarket_pma_rows_take_the_original_approval_and_count_supplements():
    sql, _ = S.select_sql("entity_premarket", P, DS)
    assert "ORDER BY IFNULL(supplement_number, ''), record_date LIMIT 1)[OFFSET(0)] AS orig" in sql
    assert "COUNTIF(supplement_number IS NOT NULL) AS supplements" in sql
    # only PMA numbers are joined to the PMA table; 510(k) and other numbers keep NULL details
    assert "LEFT JOIN approvals AS a ON r.kind = 'pma' AND a.pma_number = r.submission_number" in sql
    assert "IF(r.kind = 'pma', a.pma_number IS NOT NULL, NULL) AS in_fda_data" in sql
    for et in schemas.ENTITY_TYPES:
        assert f"'{et}'" in sql


NO_PREMARKET = {s: T0 for s in schemas.SUMMARY_SOURCES if s not in ("pma", "gudid_premarket")}


def test_premarket_is_skipped_until_its_inputs_exist(client, capsys):
    # before the PMA rollout (and on vigil_md_dev): every other table builds, no failure
    c = client(modified=NO_PREMARKET)
    assert run() == 0
    assert c.created == [n for n in S.ORDER if n != "entity_premarket"]
    out = capsys.readouterr().out
    assert "entity_premarket   skipped  (pma, gudid_premarket not loaded yet)" in out


def test_premarket_is_skipped_by_if_changed_and_estimate_too(client, capsys):
    newer = T0 + dt.timedelta(hours=1)
    c = client(modified={**NO_PREMARKET,
                         **{n: newer for n in S.ORDER if n != "entity_premarket"}})
    assert run("--if-changed") == 0 and c.created == []
    assert "skipped" in capsys.readouterr().out
    c = client(modified=NO_PREMARKET)
    assert run("--estimate-only") == 0 and c.created == []
    assert "entity_premarket   skipped" in capsys.readouterr().out


def test_premarket_is_built_once_its_inputs_exist(client):
    newer = T0 + dt.timedelta(hours=1)
    c = client(modified={**{s: T0 for s in schemas.SUMMARY_SOURCES},
                         **{n: newer for n in S.ORDER if n != "entity_premarket"}})
    assert run("--if-changed") == 0 and c.created == ["entity_premarket"]


def test_print_only_makes_no_gcp_call(monkeypatch, capsys):
    for mod in [m for m in sys.modules if m.startswith("google.cloud")]:
        monkeypatch.delitem(sys.modules, mod)
    assert run("--print-only") == 0
    assert capsys.readouterr().out.count("CREATE OR REPLACE TABLE") == len(schemas.SUMMARY_TABLES) == 8
    assert not any(m.startswith("google.cloud") for m in sys.modules)
