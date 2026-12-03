"""Load the matching model's MAUDE ↔ GUDID links (s12_score_pairs.py output) into a link table.

  link_maude_gudid_model   the model's MATCH links, columns schemas.LINK_COLUMNS, method 'model':
                           one per reported device (left_id) and site device (see below)
  links (view)             rebuilt with the exact link tables plus this one

Default --dataset is vigil_md_dev (the test extract). vigil_md_prod is written only when it is
named explicitly. Only vigil_md_prod and vigil_md_dev* are allowed (build_links._check_dataset).

Site devices: a "device" on the website is a group of GUDID records with the same company and
brand (<dataset>.device_catalog, built by build_summaries.py). s12 writes every MATCH pair, and a
reported device can match several GUDID records. The table keeps the best link per reported
device AND site device: one link when every match falls under one site device, one link per site
device when they fall under several. build_summaries.py counts a reported device with links to
two or more site devices as a possible match on each of them, not in the headline counts. A DI
that is in no site device counts as its own group (it shows on no device page). Without
device_catalog (a dataset whose summaries were never built) the old rule applies, one link per
reported device, with a warning.

Steps:
  1. create the link table if it does not exist (CLUSTER BY link_type, left_id)
  2. load the parquet into vigil_md_staging.link_maude_gudid_model_load_<dataset> (load job, free)
  3. one transaction: delete the links of every MAUDE row that s13 selected again
     (vigil_md_model.match_candidates_<dataset>; --full: every link), insert the new links,
     ROLLBACK + RAISE if a (left_id, right_id) pair occurs twice
  4. checks: no duplicate pair, method 'model' on every row, every score in [0, 1]; also counts
     the reported devices (links minus reported devices = extra links of possible matches)
  5. rebuild the links view
  6. ELK records: one "matching_chunk_scored" per line of s12's chunks.jsonl (--chunks), and one
     "matching_run_metrics": the s12 report (--report), link counts, run_id, and storage sizes
     (link and candidate table bytes from table metadata, no query cost; run folder bytes)

--reuse-load-table skips step 2 and rebuilds the links of the reported devices in the load table
(as left by the last load) from its MATCH pairs: delete their links, insert again with the rule
above. Only the reported devices in the load table are touched, so this is safe after a full or
an incremental load. Use it once after a change of the rule, before the next matching run
replaces the load table.

shortcut: the incremental delete only reaches MAUDE rows that s13 selected again, so a link whose
MAUDE row later lost every candidate (or got an exact UDI link) stays until the next --full run.
Run --full after each new model version.

Cost guard: every job has maximum_bytes_billed (--max-gb). A transaction script cannot be
dry-run, so the cap is the guard; it reads the link table, the candidates, the load table and
device_catalog's DIs.

Exit codes: 0 loaded, 2 bad input, 3 a check failed (no retry in Airflow).

Usage (from Data-Pipeline/):
    python scripts/warehouse/load_model_links.py --project vigil-md-1792696816 --print-only
    python scripts/warehouse/load_model_links.py --project vigil-md-1792696816 \
        --links /tmp/links.parquet --report /tmp/report.json
    python scripts/warehouse/load_model_links.py --project vigil-md-1792696816 \
        --dataset vigil_md_prod --reuse-load-table
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.logger import get_logger  # noqa: E402
from scripts.warehouse import schemas  # noqa: E402
from scripts.warehouse.build_links import ORDER, _check_dataset, view_sql  # noqa: E402

log = get_logger("load_model_links")

EXIT_BAD_INPUT = 2
EXIT_CHECK_FAILED = 3
MAX_GB = 5.0
TABLE = schemas.MODEL_LINK_TABLE


# ── Table names and SQL (pure) ────────────────────────────────────────────────

def target(project: str, dataset: str) -> str:
    _check_dataset(dataset)
    t = schemas.link_table(project, TABLE, dataset)
    schemas.assert_not_protected(t)
    return t


def load_table(project: str, dataset: str) -> str:
    return f"{project}.{schemas.DATASETS['staging']}.{TABLE}_load_{dataset}"


def candidates_table(project: str, dataset: str) -> str:
    """Written by Model-Development/matching/scripts/s13_build_candidates.py."""
    return f"{project}.vigil_md_model.match_candidates_{dataset}"


def catalog_table(project: str, dataset: str) -> str:
    """The site devices (company + brand groups of GUDID records), built by build_summaries.py."""
    return schemas.summary_table(project, "device_catalog", dataset)


def create_sql(project: str, dataset: str) -> str:
    cols = ",\n  ".join(f"{c} {t}" for c, t in schemas.LINK_COLUMNS)
    return (f"CREATE TABLE IF NOT EXISTS `{target(project, dataset)}` (\n  {cols}\n)\n"
            f"CLUSTER BY link_type, left_id")


# s12 writes every MATCH pair. A reported device's model number and its catalog number can each
# equal a different GUDID record, and the model (pairs scored alone) says MATCH to both. The table
# keeps one link per reported device and site device (module docstring): strongest kind, then
# highest score, then smallest right_id. A report that lists several devices (device_seq) is
# handled per device. Same order as Model-Development/matching s12_score_pairs.LINK_KIND_ORDER
# (the UDI check picks one link per reported device with it): change both together.
LINK_KIND_ORDER = ["same_model_key", "maude_model_eq_gudid_catalog", "maude_catalog_eq_gudid_model",
                   "catalog_eq_catalog"]


def kind_rank_sql() -> str:
    """LINK_KIND_ORDER as a SQL rank: 0 = strongest, other kinds last. Pure."""
    whens = " ".join(f"WHEN '{k}' THEN {i}" for i, k in enumerate(LINK_KIND_ORDER))
    return f"CASE match_kind {whens} ELSE {len(LINK_KIND_ORDER)} END"


def merge_sql(project: str, dataset: str, full: bool, site_devices: bool = True,
              reuse: bool = False) -> str:
    """One transaction: delete the re-scored rows' links, insert the best link per reported device
    and site device, dup check.

    site_devices: device_catalog exists, so links are kept per site device; False: one link per
      reported device (the rule before site devices).
    reuse: --reuse-load-table: the scope is the reported devices in the load table, not s13's
      candidates (full is then ignored)."""
    t = target(project, dataset)
    load = load_table(project, dataset)
    cols = ", ".join(c for c, _ in schemas.LINK_COLUMNS)
    if reuse:
        scope = f"left_id IN (SELECT DISTINCT left_id FROM `{load}`)"
    else:
        scope = "TRUE" if full else f"left_id IN (SELECT maude_id FROM `{candidates_table(project, dataset)}`)"
    if site_devices:
        # A DI listed in two GUDID records can belong to two devices: it is grouped under the
        # smallest device_id here, so each MATCH pair is kept at most once (the duplicate-pair
        # check would roll the load back). build_summaries maps the DI to both devices, so its
        # report is a possible match on both.
        source = f"""(
  -- site_device: the device page a GUDID DI belongs to (NULL: on none)
  SELECT l.*, d.device_id AS site_device
  FROM `{load}` AS l
  LEFT JOIN (SELECT udi, MIN(device_id) AS device_id
             FROM `{catalog_table(project, dataset)}`, UNNEST(udi_dis) AS udi GROUP BY udi) AS d
    ON d.udi = l.right_id
)"""
        insert_comment = ("-- one inferred link per reported device (left_id = report|device_seq) and site device;\n"
                          "-- see LINK_KIND_ORDER")
        partition = "left_id, IFNULL(site_device, '')"
    else:
        source = f"`{load}`"
        insert_comment = ("-- one inferred link per reported device (left_id = report|device_seq): no device_catalog;\n"
                          "-- see LINK_KIND_ORDER")
        partition = "left_id"
    return f"""\
DECLARE dup_keys INT64;
DECLARE n_deleted INT64;
DECLARE n_inserted INT64;

BEGIN TRANSACTION;

DELETE FROM `{t}` WHERE {scope};
SET n_deleted = @@row_count;

{insert_comment}
INSERT INTO `{t}` ({cols})
SELECT {cols} FROM {source}
WHERE TRUE
QUALIFY ROW_NUMBER() OVER (PARTITION BY {partition} ORDER BY {kind_rank_sql()}, score DESC, right_id) = 1;
SET n_inserted = @@row_count;

SET dup_keys = (
  SELECT COUNT(*) - COUNT(DISTINCT TO_JSON_STRING(STRUCT(left_id, right_id)))
  FROM `{t}`);
IF dup_keys > 0 THEN
  ROLLBACK TRANSACTION;
  RAISE USING MESSAGE = FORMAT('{t}: %d duplicate (left_id, right_id) pairs. Rolled back.', dup_keys);
END IF;

COMMIT TRANSACTION;

SELECT n_deleted, n_inserted;
"""


def possible_count_sql(project: str, dataset: str) -> str:
    """Read-only: of the reported devices in the load table, how many have MATCH pairs under two or
    more site devices (possible matches), and the links the site-device rule keeps for them."""
    return f"""\
WITH m AS (
  SELECT l.left_id, d.device_id
  FROM `{load_table(project, dataset)}` AS l
  LEFT JOIN (SELECT device_id, udi FROM `{catalog_table(project, dataset)}`, UNNEST(udi_dis) AS udi) AS d
    ON d.udi = l.right_id
),
per AS (
  SELECT left_id, COUNT(DISTINCT device_id) AS site_devices FROM m GROUP BY left_id
)
SELECT
  COUNT(*) AS reported_devices,
  COUNTIF(site_devices = 0) AS on_no_site_device,
  COUNTIF(site_devices = 1) AS one_site_device,
  COUNTIF(site_devices >= 2) AS possible_matches,
  SUM(IF(site_devices >= 2, site_devices, 0)) AS possible_links
FROM per"""


def check_sql(project: str, dataset: str) -> str:
    return f"""\
SELECT
  COUNT(*) AS links,
  COUNT(DISTINCT left_id) AS reported_devices,
  COUNT(*) - COUNT(DISTINCT CONCAT(left_id, '|', right_id)) AS duplicates,
  COUNTIF(method IS NULL OR method != 'model') AS not_model,
  COUNTIF(score IS NULL OR score < 0 OR score > 1) AS bad_score
FROM `{target(project, dataset)}`"""


def model_label(model_version: str) -> str:
    """A BigQuery label value (lowercase letters, digits, - and _; at most 63 characters).
    Same rule as Model-Development/matching s13_build_candidates.model_label: change both together."""
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in model_version.lower())[:63]


def label_sql(project: str, dataset: str, model_version: str) -> str:
    """Stamp the link table with the bundle + gate that made its links (table metadata, no cost).
    s13 --since auto compares it with the next run's version: a difference means a full rescore."""
    return (f"ALTER TABLE `{target(project, dataset)}` "
            f"SET OPTIONS (labels = [('model_version', '{model_label(model_version)}')])")


def check_problems(counts: dict) -> list[str]:
    """What is wrong with the model link table, from its check_sql counts. Pure."""
    problems = []
    if counts["duplicates"]:
        problems.append(f"{counts['duplicates']} duplicate (left_id, right_id) pairs")
    if counts["not_model"]:
        problems.append(f"{counts['not_model']} rows with method other than 'model'")
    if counts["bad_score"]:
        problems.append(f"{counts['bad_score']} rows with a score outside [0, 1]")
    return problems


def run_metrics(report: dict, counts: dict, loaded: dict, dataset: str, full: bool,
                run_id: str | None, storage: dict | None = None) -> dict:
    """The fields of the ELK record matching_run_metrics. Pure."""
    return {**report, "dataset": dataset, "full": full, "run_id": run_id,
            "links_deleted": loaded["n_deleted"], "links_inserted": loaded["n_inserted"],
            "links_total": counts["links"], "links_reported_devices": counts.get("reported_devices"),
            **(storage or {})}


def read_chunks(path: Path | None) -> list[dict]:
    """s12's chunks.jsonl (one JSON object per scored chunk), or [] without a file."""
    if path is None or not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def dir_bytes(path: Path) -> int:
    """Bytes of every file under a run folder (candidates, checkpoints, links, report)."""
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def storage_sizes(client, project: str, dataset: str, run_dir: Path | None) -> dict:
    """Table sizes from table metadata (no query cost) and the run folder's size on disk
    (None with --reuse-load-table: no run folder)."""
    links = client.get_table(target(project, dataset))
    cands = client.get_table(candidates_table(project, dataset))
    return {"link_table_bytes": int(links.num_bytes or 0), "link_table_rows": int(links.num_rows or 0),
            "candidates_table_bytes": int(cands.num_bytes or 0),
            "run_dir_bytes": dir_bytes(run_dir) if run_dir is not None else None}


def has_table(client, table_id: str) -> bool:
    """Whether a table exists (table metadata, no query cost)."""
    from google.api_core.exceptions import NotFound
    try:
        client.get_table(table_id)
    except NotFound:
        return False
    return True


# ── BigQuery ──────────────────────────────────────────────────────────────────

def count_possible(a) -> int:
    """--count-possible: print the possible-match counts of the load table (one read-only SELECT,
    dry-run first; --print-only prints it)."""
    try:
        sql = possible_count_sql(a.project, a.dataset)
        target(a.project, a.dataset)                       # the same dataset rule as a load
    except ValueError as e:
        log.error("%s", e)
        return EXIT_BAD_INPUT
    if a.print_only:
        print(sql + ";")
        return 0
    from google.cloud import bigquery
    client = bigquery.Client(project=a.project)
    gb = client.query(sql, job_config=bigquery.QueryJobConfig(dry_run=True)).total_bytes_processed / 1e9
    print(f"estimate: {gb:.3f} GB")
    if gb > a.max_gb:
        log.error("%.2f GB > --max-gb %.1f: not run", gb, a.max_gb)
        return EXIT_BAD_INPUT
    row = dict(next(iter(client.query(sql, job_config=bigquery.QueryJobConfig(
        maximum_bytes_billed=int(a.max_gb * 1e9))).result())))
    for k, v in row.items():
        print(f"  {k:20} {v or 0:>12,}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--project", required=True)
    ap.add_argument("--dataset", default="vigil_md_dev")
    ap.add_argument("--links", type=Path, help="s12 output (parquet)")
    ap.add_argument("--report", type=Path, help="s12 --report (JSON), sent to ELK")
    ap.add_argument("--chunks", type=Path, help="s12 chunks.jsonl: one ELK record per chunk")
    ap.add_argument("--full", action="store_true", help="replace every model link")
    ap.add_argument("--run-id", help="Airflow run_id, for the ELK record")
    ap.add_argument("--model-version",
                    help="bundle version + gate that made these links; written as the table label "
                         "model_version (s13 --since auto reads it)")
    ap.add_argument("--reuse-load-table", action="store_true",
                    help="no new links: rebuild the links of the reported devices in the load table "
                         "from its MATCH pairs (after a change of the link rule)")
    ap.add_argument("--count-possible", action="store_true",
                    help="read-only: count the possible matches in the load table; writes nothing")
    ap.add_argument("--max-gb", type=float, default=MAX_GB)
    ap.add_argument("--print-only", action="store_true",
                    help="print the SQL (as on a dataset with device_catalog); no GCP call")
    a = ap.parse_args(argv)
    if a.reuse_load_table and (a.links or a.full):
        log.error("--reuse-load-table uses the load table as it is: no --links, no --full")
        return EXIT_BAD_INPUT
    if a.count_possible:
        return count_possible(a)

    try:
        sqls = [create_sql(a.project, a.dataset),
                merge_sql(a.project, a.dataset, a.full, reuse=a.reuse_load_table),
                check_sql(a.project, a.dataset),
                view_sql(a.project, a.dataset, ORDER + [TABLE])]
    except ValueError as e:
        log.error("%s", e)
        return EXIT_BAD_INPUT
    if a.print_only:
        print(";\n\n".join(sqls) + ";")
        return 0
    if not a.reuse_load_table and (a.links is None or not a.links.exists()):
        log.error("--links %s not found", a.links)
        return EXIT_BAD_INPUT
    create, merge, check, view = sqls

    from google.cloud import bigquery
    client = bigquery.Client(project=a.project)
    cap = int(a.max_gb * 1e9)

    if a.reuse_load_table and not has_table(client, load_table(a.project, a.dataset)):
        log.error("--reuse-load-table: %s does not exist", load_table(a.project, a.dataset))
        return EXIT_BAD_INPUT
    if not has_table(client, catalog_table(a.project, a.dataset)):
        log.warning("%s does not exist (summaries never built): one link per reported device, "
                    "not per site device", catalog_table(a.project, a.dataset))
        merge = merge_sql(a.project, a.dataset, a.full, site_devices=False, reuse=a.reuse_load_table)

    client.query(create).result()
    if not a.reuse_load_table:
        schema = [bigquery.SchemaField(c, t) for c, t in schemas.LINK_COLUMNS]
        with open(a.links, "rb") as f:
            client.load_table_from_file(f, load_table(a.project, a.dataset), job_config=bigquery.LoadJobConfig(
                source_format=bigquery.SourceFormat.PARQUET, schema=schema,
                write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE)).result()

    try:
        loaded = dict(next(iter(client.query(merge, job_config=bigquery.QueryJobConfig(
            maximum_bytes_billed=cap)).result())))
    except Exception as e:                      # the RAISE inside the transaction
        if "duplicate" in str(e):
            log.error("%s", e)
            return EXIT_CHECK_FAILED
        raise
    counts = dict(next(iter(client.query(check, job_config=bigquery.QueryJobConfig(
        maximum_bytes_billed=cap)).result())))  # the check scans the whole link table: same cap as the load
    problems = check_problems(counts)
    if problems:
        log.error("%s failed its checks: %s", TABLE, "; ".join(problems))
        return EXIT_CHECK_FAILED
    client.query(view).result()
    if a.model_version:       # only after a clean load: a failed run keeps the old stamp
        client.query(label_sql(a.project, a.dataset, a.model_version)).result()

    report = json.loads(a.report.read_text()) if a.report else {}
    for chunk in read_chunks(a.chunks):
        log.info("matching_chunk_scored", extra={**chunk, "dataset": a.dataset, "run_id": a.run_id})
    storage = storage_sizes(client, a.project, a.dataset,
                            None if a.reuse_load_table else a.links.parent)
    log.info("matching_run_metrics", extra={**run_metrics(report, counts, loaded, a.dataset, a.full,
                                                          a.run_id, storage),
                                            "model_version": a.model_version,
                                            "reuse_load_table": a.reuse_load_table})
    print(f"=== {a.dataset}.{TABLE}: {loaded['n_deleted']:,} links deleted, "
          f"{loaded['n_inserted']:,} inserted, {counts['links']:,} in total for "
          f"{counts['reported_devices']:,} reported devices; view links updated ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
