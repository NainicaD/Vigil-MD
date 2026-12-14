"""Build a premarket side table (gudid_premarket or recall_premarket) for one ingest date.

The premarket submission numbers (PMA, 510(k), HDE, De Novo) that GUDID devices and recalls
cite, one row per record and number. Runs after the source's merge, in both warehouse DAGs.
build_links.py links them to the pma table (link_gudid_pma, link_recall_pma).

  --source gudid    RAW gudid_raw @ingest_date: premarketSubmissions.premarketSubmission[]
                    {submissionNumber, supplementNumber}  →  vigil_md_prod.gudid_premarket
  --source recall   RAW recall_raw @ingest_date: pma_numbers[] and k_numbers[]
                                                          →  vigil_md_prod.recall_premarket

The table is replaced in full (CREATE OR REPLACE TABLE ... AS): a GUDID or recall load holds
the whole FDA file, so that day's RAW partition is the current list. A day whose RAW
partition is empty (no new file) changes nothing.

Cleaning (the same rules for both sources; FDA writes recall numbers in several forms,
e.g. P123456, P123456S084, P123456/S9, P123456-Rene):
  submission_number  the leading letters + digits, upper case (P123456, K123456, DEN123456);
                     a leading "PMA " is dropped first ("PMA P123456" → P123456)
  supplement_number  S + at least 3 digits (S009, S084); GUDID writes "055", recalls "S9";
                     all zeros (GUDID "000" = the original approval) → NULL
  kind               pma (P###### or N####–N######), 510k (K######), hde (H######),
                     de_novo (DEN######), other (anything else: unreadable values, and the
                     BK / BP / BH numbers of FDA's biologics centre, CBER, which openFDA's
                     PMA data does not hold)
submission_raw keeps FDA's value, so nothing is lost.

Before the build: an --ingest-date older than the one the table was built from is refused
(exit 3; --force to rebuild from an old day on purpose).

Checks after the build: rows exist when the RAW partition has rows; the share of values
whose kind is 'other' stays under OTHER_FAIL_PCT (exit 3 above it, a warning above
OTHER_WARN_PCT); a drop of more than DROP_WARN_PCT rows against the previous build is a
warning.

Cost guard: the build is dry-run first (free); above --max-gb nothing runs (exit 2), and the
job gets maximum_bytes_billed. One scan of the payload column of the day's RAW partition:
GUDID about 6.3 GB per release, recall about 0.9 GB per recall file.

Exit codes: 0 built or nothing to do, 2 over budget, 3 a check failed.

Usage (from Data-Pipeline/):
    python scripts/warehouse/build_premarket.py --project vigil-md-1792696816 \\
        --source recall --ingest-date 2026-12-09
    python scripts/warehouse/build_premarket.py ... --print-only      # SQL only, no GCP call
    python scripts/warehouse/build_premarket.py ... --estimate-only   # dry run only (free)
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.logger import get_logger  # noqa: E402
from scripts.warehouse import schemas  # noqa: E402
from scripts.warehouse.build_staging import render_raw_count_sql  # noqa: E402

log = get_logger("build_premarket")

SOURCES = list(schemas.PREMARKET_TABLES)            # gudid, recall
DEFAULT_MAX_GB = {"gudid": 10.0, "recall": 2.0}     # measured: 6.3 GB / 0.9 GB (2026-12)
OTHER_WARN_PCT = 1.0
OTHER_FAIL_PCT = 5.0
DROP_WARN_PCT = 5.0
EXIT_OVER_BUDGET = 2
EXIT_CHECK_FAILED = 3
COLUMNS = [n for n, _ in schemas.PREMARKET_COLUMNS]

# Cleaning rules, shared by both sources (see the module docstring).
FUNCTIONS = r"""
CREATE TEMP FUNCTION clean_num(v STRING) AS (
  -- recalls sometimes write "PMA P123456"
  REGEXP_REPLACE(UPPER(TRIM(v)), r'^PMA\s+', '')
);
CREATE TEMP FUNCTION sub_num(v STRING) AS (
  REGEXP_EXTRACT(clean_num(v), r'^([A-Z]{1,3}\d{4,7})')
);
CREATE TEMP FUNCTION sub_kind(n STRING) AS (
  CASE
    WHEN REGEXP_CONTAINS(n, r'^P\d{6}$') OR REGEXP_CONTAINS(n, r'^N\d{4,6}$') THEN 'pma'
    WHEN REGEXP_CONTAINS(n, r'^K\d{6}$')   THEN '510k'
    WHEN REGEXP_CONTAINS(n, r'^H\d{6}$')   THEN 'hde'
    WHEN REGEXP_CONTAINS(n, r'^DEN\d{6}$') THEN 'de_novo'
    ELSE 'other'
  END
);
CREATE TEMP FUNCTION supp(digits STRING) AS (
  -- GUDID writes 000 for "no supplement" (the original approval); PMA supplements start at S001.
  -- Not LPAD: it cuts strings longer than 3 ("0055" would become S005, not S055).
  IF(digits IS NULL OR REGEXP_CONTAINS(digits, r'^0+$'), NULL, CONCAT('S', FORMAT('%03d', CAST(digits AS INT64))))
);
"""

# One row per (record, submission value), from the newest row of each record in the partition.
SELECT_SQL = {
    "gudid": r"""
WITH base AS (
  SELECT payload
  FROM `{raw}`
  WHERE _ingest_date = @ingest_date
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY JSON_VALUE(payload, '$.publicDeviceRecordKey') ORDER BY _loaded_at DESC) = 1
), refs AS (
  SELECT
    NULLIF(TRIM(JSON_VALUE(payload, '$.publicDeviceRecordKey')), '') AS source_record_id,
    -- Primary DI, as in staging_gudid.sql
    (SELECT NULLIF(TRIM(JSON_VALUE(i, '$.deviceId')), '')
     FROM UNNEST(JSON_QUERY_ARRAY(payload, '$.identifiers.identifier')) AS i
     WHERE TRIM(JSON_VALUE(i, '$.deviceIdType')) = 'Primary'
     LIMIT 1) AS udi_di,
    NULLIF(TRIM(JSON_VALUE(s, '$.submissionNumber')), '') AS num_raw,
    NULLIF(TRIM(JSON_VALUE(s, '$.supplementNumber')), '') AS supp_raw
  FROM base,
    UNNEST(JSON_QUERY_ARRAY(payload, '$.premarketSubmissions.premarketSubmission')) AS s
)
SELECT DISTINCT
  source_record_id,
  udi_di,
  CONCAT(num_raw, IFNULL(CONCAT('/', supp_raw), '')) AS submission_raw,
  sub_num(num_raw) AS submission_number,
  supp(REGEXP_EXTRACT(UPPER(supp_raw), r'^S?(\d{{1,4}})$')) AS supplement_number,
  sub_kind(sub_num(num_raw)) AS kind,
  @ingest_date AS _ingest_date,
  CURRENT_TIMESTAMP() AS built_at
FROM refs
WHERE source_record_id IS NOT NULL AND num_raw IS NOT NULL""",
    "recall": r"""
WITH base AS (
  SELECT payload
  FROM `{raw}`
  WHERE _ingest_date = @ingest_date
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY JSON_VALUE(payload, '$.product_res_number') ORDER BY _loaded_at DESC) = 1
), refs AS (
  SELECT
    NULLIF(TRIM(JSON_VALUE(payload, '$.product_res_number')), '') AS source_record_id,
    NULLIF(TRIM(v), '') AS num_raw
  FROM base,
    UNNEST(ARRAY_CONCAT(IFNULL(JSON_VALUE_ARRAY(payload, '$.pma_numbers'), []),
                        IFNULL(JSON_VALUE_ARRAY(payload, '$.k_numbers'), []))) AS v
)
SELECT DISTINCT
  source_record_id,
  CAST(NULL AS STRING) AS udi_di,
  num_raw AS submission_raw,
  sub_num(num_raw) AS submission_number,
  supp(REGEXP_EXTRACT(clean_num(num_raw), r'^[A-Z]{{1,3}}\d{{4,7}}\s*[/-]?\s*S(\d{{1,4}})\b')) AS supplement_number,
  sub_kind(sub_num(num_raw)) AS kind,
  @ingest_date AS _ingest_date,
  CURRENT_TIMESTAMP() AS built_at
FROM refs
WHERE source_record_id IS NOT NULL AND num_raw IS NOT NULL""",
}


# ── SQL (pure) ────────────────────────────────────────────────────────────────

def select_sql(source: str, raw: str) -> str:
    """The SELECT that fills one premarket table, with exactly schemas.PREMARKET_COLUMNS."""
    if source not in SELECT_SQL:
        raise ValueError(f"no premarket SQL for {source!r}")
    return SELECT_SQL[source].format(raw=raw).strip()


def build_sql(source: str, raw: str, target: str) -> str:
    """The script: cleaning functions, then CREATE OR REPLACE TABLE ... AS SELECT. Pure."""
    if target.split(".")[1] != schemas.DATASETS["prod"]:
        raise ValueError(f"refusing to write {target}: premarket tables live in "
                         f"{schemas.DATASETS['prod']}")
    schemas.assert_not_protected(target)
    return (f"{FUNCTIONS}\nCREATE OR REPLACE TABLE `{target}`\nCLUSTER BY submission_number\n"
            f"AS\n{select_sql(source, raw)};")


def counts_sql(target: str) -> str:
    return f"""\
SELECT
  COUNT(*) AS rows_total,
  COUNT(DISTINCT source_record_id) AS records,
  COUNTIF(kind = 'pma') AS pma,
  COUNTIF(kind = '510k') AS k510,
  COUNTIF(kind = 'hde') AS hde,
  COUNTIF(kind = 'de_novo') AS de_novo,
  COUNTIF(kind = 'other') AS other,
  COUNTIF(supplement_number IS NOT NULL) AS with_supplement
FROM `{target}`"""


def prior_sql(target: str) -> str:
    return f"SELECT MAX(_ingest_date) AS newest, COUNT(*) AS rows_total FROM `{target}`"


def check_problems(counts: dict, prior_rows: int | None = None) -> tuple[list[str], list[str]]:
    """(failures, warnings) for a built premarket table, from its counts. Pure."""
    fails, warns = [], []
    rows = counts["rows_total"]
    if rows == 0:
        fails.append("no submission numbers although the RAW partition has rows")
        return fails, warns
    if prior_rows and rows < prior_rows * (1 - DROP_WARN_PCT / 100):
        warns.append(f"{rows} rows against {prior_rows} in the previous build "
                     f"(warn on a drop above {DROP_WARN_PCT}%)")
    other_pct = 100.0 * counts["other"] / rows
    msg = f"{counts['other']} of {rows} values ({other_pct:.2f}%) are not a known kind"
    if other_pct > OTHER_FAIL_PCT:
        fails.append(f"{msg} (fail above {OTHER_FAIL_PCT}%)")
    elif other_pct > OTHER_WARN_PCT:
        warns.append(f"{msg} (warn above {OTHER_WARN_PCT}%)")
    return fails, warns


# ── Main ──────────────────────────────────────────────────────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--project", required=True)
    ap.add_argument("--source", required=True, choices=SOURCES)
    ap.add_argument("--ingest-date", required=True,
                    type=lambda s: date.fromisoformat(s).isoformat())
    ap.add_argument("--max-gb", type=float, default=None,
                    help=f"Refuse to run above this scan size. Defaults: {DEFAULT_MAX_GB}")
    ap.add_argument("--print-only", action="store_true", help="Print the SQL. No GCP calls.")
    ap.add_argument("--estimate-only", action="store_true", help="Dry run only (free).")
    ap.add_argument("--force", action="store_true",
                    help="Build even if the table was built from a newer ingest date.")
    a = ap.parse_args(argv)
    max_gb = a.max_gb if a.max_gb is not None else DEFAULT_MAX_GB[a.source]

    raw = schemas.raw_table(a.project, a.source)
    target = schemas.premarket_table(a.project, a.source)
    sql = build_sql(a.source, raw, target)

    if a.print_only:
        print(f"-- build_premarket: {a.source}, @ingest_date = {a.ingest_date}")
        print(f"-- 1. {render_raw_count_sql(raw)}   (0 rows → exit 0, table unchanged)")
        print(f"-- 2. build:\n{sql}\n")
        print(f"-- 3. counts:\n{counts_sql(target)}")
        return 0

    from google.cloud import bigquery
    client = bigquery.Client(project=a.project)
    params = [bigquery.ScalarQueryParameter("ingest_date", "DATE", a.ingest_date)]

    gb = client.query(sql, job_config=bigquery.QueryJobConfig(
        dry_run=True, use_query_cache=False, query_parameters=params)).total_bytes_processed / 1e9
    if a.estimate_only:
        print(f"{a.source}: dry run {gb:.2f} GB (cap {max_gb} GB)")
        return 0

    n_raw = next(iter(client.query(render_raw_count_sql(raw), job_config=bigquery.QueryJobConfig(
        query_parameters=params)).result())).n
    if n_raw == 0:
        log.info("%s raw partition %s has no rows (no new file): %s unchanged",
                 a.source, a.ingest_date, target)
        return 0
    prior = _prior(client, target)
    if prior and prior.newest and str(prior.newest) > a.ingest_date and not a.force:
        log.error("REFUSING: %s was built from %s, newer than --ingest-date %s "
                  "(--force to rebuild from the old day)", target, prior.newest, a.ingest_date)
        return EXIT_CHECK_FAILED
    if gb > max_gb:
        log.error("STOP: dry run %.2f GB is above --max-gb %.1f; nothing ran", gb, max_gb)
        return EXIT_OVER_BUDGET
    log.info("%s: %d raw rows, dry run %.2f GB (cap %.1f GB)", a.source, n_raw, gb, max_gb)
    client.query(sql, job_config=bigquery.QueryJobConfig(
        query_parameters=params, maximum_bytes_billed=int(max_gb * 1e9))).result()

    counts = dict(next(iter(client.query(counts_sql(target), job_config=bigquery.QueryJobConfig(
        maximum_bytes_billed=500_000_000)).result())))
    print(f"\n=== {target} ({a.source} {a.ingest_date}): {counts['rows_total']:,} numbers on "
          f"{counts['records']:,} records — pma {counts['pma']:,}, 510k {counts['k510']:,}, "
          f"hde {counts['hde']:,}, de_novo {counts['de_novo']:,}, other {counts['other']:,}; "
          f"{counts['with_supplement']:,} with a supplement ===")
    fails, warns = check_problems(counts, prior.rows_total if prior else None)
    for w in warns:
        log.warning("%s: %s", a.source, w)
    if fails:
        log.error("%s failed its checks: %s", a.source, "; ".join(fails))
        return EXIT_CHECK_FAILED
    return 0


def _prior(client, target):
    """The current table's newest ingest date and row count; None before the first build."""
    from google.api_core.exceptions import NotFound
    from google.cloud import bigquery
    try:
        return next(iter(client.query(prior_sql(target), job_config=bigquery.QueryJobConfig(
            maximum_bytes_billed=500_000_000)).result()))
    except NotFound:
        return None


if __name__ == "__main__":
    raise SystemExit(main())
