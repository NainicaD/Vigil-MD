"""Build the exact link tables and the links view: which records in two sources describe the
same thing, by a shared identifier (no ML).

  link_enforcement_recall   enforcement action ↔ recall product, on the FDA recall number
                            (enforcement recall_number = recall product_res_number, the
                            link_key of both tables); event_id ↔ res_event_number is kept as a
                            second check (same_event)
  link_gudid_pma            GUDID device ↔ PMA decision, from gudid_premarket (kind 'pma');
  link_recall_pma           recall ↔ PMA decision, from recall_premarket (kind 'pma')
                            (build_premarket.py). right_id is the cited supplement's pma
                            record when it exists (match_kind 'supplement'), else the original
                            approval (match_kind 'original'); numbers with neither get no link
                            and are counted as unlinked
  links (view)              every link table, one row per link, in one shape
                            (schemas.LINK_COLUMNS)

Each link table is written only by its producer and rebuilt in full (CREATE OR REPLACE TABLE
... AS SELECT), so one rebuild never removes another producer's rows. The matching model's
MAUDE ↔ GUDID links are their own table (link_maude_gudid_model, written by
load_model_links.py); the view includes it once it exists.

Reads vigil_md_prod (enforcement, recall, gudid_premarket, recall_premarket, pma); writes only
the link tables and the links view in the same dataset. A link table whose input tables do not
exist yet is skipped with a warning (and left out of the view). --dataset vigil_md_dev builds them on the dev extract.

Checks after the build: no duplicate (left_id, right_id) pair, at least one link when both
sources have rows, and the share of left rows without a link under UNLINKED_FAIL_PCT (a warning
above UNLINKED_WARN_PCT). For the PMA links a left row is one (record, PMA number), so a recall
citing one known and one unknown number counts once as unlinked. PMA links also warn when more
than FALLBACK_WARN_PCT of them cite a supplement that is not found (linked to the original
instead), and when the share of supplement links falls more than SUPPLEMENT_DROP_PTS points
below the previous build (a changed supplement format). The counts are logged; right_unlinked
(PMA decisions nobody cites) is reported only.

Cost guard: each statement is dry-run first; the build stops above --max-gb, and every job has
maximum_bytes_billed. On PROD (2026-11-10) the join reads about 2 MB (40,449 enforcement and
59,703 recall rows) and writes about 40,000 rows.

--if-changed skips a link table that is newer than both of its sources (table metadata, free).

Exit codes: 0 built or skipped, 2 over budget or bad input, 3 a check failed.

Usage (from Data-Pipeline/):
    python scripts/warehouse/build_links.py --project vigil-md-1792696816 --print-only
    python scripts/warehouse/build_links.py --project vigil-md-1792696816 --estimate-only
    python scripts/warehouse/build_links.py --project vigil-md-1792696816 --if-changed
    python scripts/warehouse/build_links.py --project vigil-md-1792696816 --dataset vigil_md_dev
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.logger import get_logger  # noqa: E402
from scripts.warehouse import schemas  # noqa: E402

log = get_logger("build_links")

EXIT_OVER_BUDGET = 2
EXIT_CHECK_FAILED = 3
MAX_GB = 1.0
# Test load 2026-12-13: GUDID 0 PMA numbers unlinked, recall 31 of 3,021 (1%);
# enforcement → recall 2 unlinked (docs/WAREHOUSE_PLAN.md, docs/BIAS_REPORT.md)
UNLINKED_WARN_PCT = 2.0
UNLINKED_FAIL_PCT = 10.0
FALLBACK_WARN_PCT = 5.0
SUPPLEMENT_DROP_PTS = 10.0
ORDER = list(schemas.LINK_TABLES)


def _check_dataset(dataset: str) -> None:
    """Link tables live next to the tables they link: vigil_md_prod or a vigil_md_dev* extract,
    never RAW, staging or the ops dataset."""
    if dataset != schemas.DATASETS["prod"] and not dataset.startswith("vigil_md_dev"):
        raise ValueError(f"refusing to write link tables to {dataset}: only "
                         f"{schemas.DATASETS['prod']} or vigil_md_dev*")


def _t(project: str, dataset: str, name: str) -> str:
    return f"`{project}.{dataset}.{name}`"


def select_sql(name: str, project: str, dataset: str) -> str:
    """The SELECT that fills one link table, with exactly schemas.LINK_COLUMNS. Pure."""
    if name in PMA_LINKS:
        return _pma_select_sql(name, project, dataset)
    if name != "link_enforcement_recall":
        raise ValueError(f"no SQL for link table {name!r}")
    return f"""\
SELECT
  'enforcement_recall' AS link_type,
  'enforcement' AS left_source, e.source_record_id AS left_id,
  'recall' AS right_source, r.source_record_id AS right_id,
  'recall_number' AS link_key,
  e.event_id AS event_id,
  IFNULL(e.event_id = r.res_event_number, FALSE) AS same_event,
  'exact_id' AS method,
  CAST(NULL AS FLOAT64) AS score,
  CAST(NULL AS STRING) AS match_kind,
  CURRENT_TIMESTAMP() AS built_at
FROM {_t(project, dataset, 'enforcement')} AS e
JOIN {_t(project, dataset, 'recall')} AS r ON r.link_key = e.link_key
WHERE e.link_key IS NOT NULL"""


# PMA links: link table → (left source name in the link rows, premarket side table)
PMA_LINKS = {"link_gudid_pma": ("gudid", "gudid_premarket"),
             "link_recall_pma": ("recall", "recall_premarket")}


def _pma_select_sql(name: str, project: str, dataset: str) -> str:
    """A GUDID device or a recall ↔ the PMA decision it cites. Pure."""
    left, side = PMA_LINKS[name]
    return f"""\
WITH refs AS (
  SELECT DISTINCT source_record_id, submission_number, supplement_number
  FROM {_t(project, dataset, side)}
  WHERE kind = 'pma'
)
SELECT DISTINCT
  '{left}_pma' AS link_type,
  '{left}' AS left_source, r.source_record_id AS left_id,
  'pma' AS right_source, COALESCE(s.source_record_id, o.source_record_id) AS right_id,
  'pma_number' AS link_key,
  CAST(NULL AS STRING) AS event_id,
  CAST(NULL AS BOOL) AS same_event,
  'exact_id' AS method,
  CAST(NULL AS FLOAT64) AS score,
  IF(s.source_record_id IS NOT NULL, 'supplement', 'original') AS match_kind,
  CURRENT_TIMESTAMP() AS built_at
FROM refs AS r
LEFT JOIN {_t(project, dataset, 'pma')} AS s
  ON s.pma_number = r.submission_number AND s.supplement_number = r.supplement_number
LEFT JOIN {_t(project, dataset, 'pma')} AS o
  ON o.pma_number = r.submission_number AND o.supplement_number IS NULL
WHERE COALESCE(s.source_record_id, o.source_record_id) IS NOT NULL"""


# For the checks: link table → (left table, left key, left filter, right table, right key).
# left_unlinked / right_unlinked count rows of those tables whose key is in no link.
CHECK_SIDES = {
    "link_enforcement_recall": ("enforcement", "link_key", None, "recall", "link_key"),
    "link_gudid_pma":  ("gudid_premarket", "source_record_id", "kind = 'pma'",
                        "pma", "source_record_id"),
    "link_recall_pma": ("recall_premarket", "source_record_id", "kind = 'pma'",
                        "pma", "source_record_id"),
}


def create_sql(name: str, project: str, dataset: str) -> str:
    """CREATE OR REPLACE TABLE for one link table only. Pure."""
    _check_dataset(dataset)
    target = schemas.link_table(project, name, dataset)
    if name not in schemas.LINK_TABLES:
        raise ValueError(f"refusing to write {name}: not a link table")
    schemas.assert_not_protected(target)
    return (f"CREATE OR REPLACE TABLE `{target}`\nCLUSTER BY link_type, left_id\nAS\n"
            f"{select_sql(name, project, dataset)}")


def view_sql(project: str, dataset: str, tables: list[str] = ORDER) -> str:
    """CREATE OR REPLACE VIEW links: the given link tables (default: the exact ones), the same
    columns in the same order. Pure."""
    _check_dataset(dataset)
    target = schemas.link_table(project, schemas.LINKS_VIEW, dataset)
    schemas.assert_not_protected(target)
    cols = ", ".join(c for c, _ in schemas.LINK_COLUMNS)
    union = "\nUNION ALL\n".join(f"SELECT {cols} FROM {_t(project, dataset, n)}" for n in tables)
    return f"CREATE OR REPLACE VIEW `{target}` AS\n{union}"


def _pma_left_sql(name: str, project: str, dataset: str) -> str:
    """PMA links: side-table rows with no PMA record (the same match as _pma_select_sql), and
    rows citing a supplement that is not found (they link to the original). Pure."""
    side, pma = _t(project, dataset, PMA_LINKS[name][1]), _t(project, dataset, "pma")
    return f"""
  (SELECT COUNT(*) FROM {side} AS x WHERE x.kind = 'pma' AND NOT EXISTS (
     SELECT 1 FROM {pma} AS p WHERE p.pma_number = x.submission_number
       AND (p.supplement_number IS NULL OR p.supplement_number = x.supplement_number)))
     AS left_unlinked,
  (SELECT COUNT(*) FROM {side} AS x WHERE x.kind = 'pma' AND x.supplement_number IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM {pma} AS p WHERE p.pma_number = x.submission_number
       AND p.supplement_number = x.supplement_number)) AS supplement_fallback,
  (SELECT COUNTIF(match_kind = 'supplement') FROM {_t(project, dataset, name)})
     AS supplement_links,"""


def prior_sql(name: str, project: str, dataset: str) -> str:
    """The supplement share of a PMA link table before it is replaced. Pure."""
    return (f"SELECT COUNTIF(match_kind = 'supplement') AS supplement_links, COUNT(*) AS links "
            f"FROM {_t(project, dataset, name)}")


def check_sql(name: str, project: str, dataset: str) -> str:
    """One row of counts after a build: links, duplicates, unlinked records, other events. Pure."""
    left, lkey, lfilter, right, rkey = CHECK_SIDES[name]
    lwhere = f" WHERE {lfilter}" if lfilter else ""
    land = f" AND {lfilter}" if lfilter else ""
    left_unlinked = _pma_left_sql(name, project, dataset) if name in PMA_LINKS else f"""
  (SELECT COUNT(*) FROM {_t(project, dataset, left)} AS x
     WHERE (x.{lkey} IS NULL OR x.{lkey} NOT IN
       (SELECT left_id FROM {_t(project, dataset, name)})){land}) AS left_unlinked,"""
    return f"""\
SELECT
  (SELECT COUNT(*) FROM {_t(project, dataset, name)}) AS links,
  (SELECT COUNT(*) - COUNT(DISTINCT CONCAT(left_id, '|', right_id))
     FROM {_t(project, dataset, name)}) AS duplicates,
  (SELECT COUNT(*) FROM {_t(project, dataset, left)}{lwhere}) AS left_rows,
  (SELECT COUNT(*) FROM {_t(project, dataset, right)}) AS right_rows,{left_unlinked}
  (SELECT COUNT(*) FROM {_t(project, dataset, right)} AS x
     WHERE x.{rkey} IS NULL OR x.{rkey} NOT IN
       (SELECT right_id FROM {_t(project, dataset, name)})) AS right_unlinked,
  (SELECT COUNTIF(NOT same_event) FROM {_t(project, dataset, name)}) AS other_event"""


def check_problems(counts: dict, prior: dict | None = None) -> tuple[list[str], list[str]]:
    """(failures, warnings) for a built link table, from its check_sql counts and, for a PMA
    link table, the previous build's supplement counts (prior_sql). Pure."""
    fails, warns = [], []
    if counts["duplicates"]:
        fails.append(f"{counts['duplicates']} duplicate (left_id, right_id) pairs")
    if counts["links"] == 0 and counts["left_rows"] and counts["right_rows"]:
        fails.append("no links although both sources have rows")
    if counts["left_rows"]:
        pct = 100.0 * counts["left_unlinked"] / counts["left_rows"]
        msg = f"{counts['left_unlinked']} of {counts['left_rows']} left rows ({pct:.2f}%) unlinked"
        if pct > UNLINKED_FAIL_PCT:
            fails.append(f"{msg} (fail above {UNLINKED_FAIL_PCT}%)")
        elif pct > UNLINKED_WARN_PCT:
            warns.append(f"{msg} (warn above {UNLINKED_WARN_PCT}%)")
    if counts.get("supplement_fallback") and counts["links"]:
        pct = 100.0 * counts["supplement_fallback"] / counts["links"]
        if pct > FALLBACK_WARN_PCT:
            warns.append(f"{counts['supplement_fallback']} cited supplements not found, linked to "
                         f"the original ({pct:.2f}% of links; warn above {FALLBACK_WARN_PCT}%)")
    if prior and prior.get("links") and counts["links"] and "supplement_links" in counts:
        before = 100.0 * prior["supplement_links"] / prior["links"]
        now = 100.0 * counts["supplement_links"] / counts["links"]
        if before - now > SUPPLEMENT_DROP_PTS:
            warns.append(f"supplement links fell from {before:.1f}% to {now:.1f}% of links "
                         f"(warn on a drop above {SUPPLEMENT_DROP_PTS} points)")
    return fails, warns


def tables_to_build(source_modified: dict, link_modified: dict) -> list[str]:
    """Link tables that are missing or older than one of their sources. Pure function."""
    out = []
    for name in ORDER:
        mine = link_modified.get(name)
        inputs = [source_modified.get(s) for s in schemas.LINK_TABLES[name]]
        if mine is None or any(t is not None and t > mine for t in inputs):
            out.append(name)
    return out


# ── BigQuery ──────────────────────────────────────────────────────────────────

def _modified(client, project: str, dataset: str, names) -> dict:
    from google.api_core.exceptions import NotFound
    out = {}
    for n in names:
        try:
            out[n] = client.get_table(f"{project}.{dataset}.{n}").modified
        except NotFound:
            out[n] = None
    return out


def _prior(client, name: str, project: str, dataset: str) -> dict | None:
    from google.api_core.exceptions import NotFound
    from google.cloud import bigquery
    try:
        return dict(next(iter(client.query(prior_sql(name, project, dataset),
                                           job_config=bigquery.QueryJobConfig(
                                               maximum_bytes_billed=200_000_000)).result())))
    except NotFound:
        return None


def view_tables(client, project: str, dataset: str) -> list[str]:
    """The exact link tables that exist, plus the model link table once load_model_links.py
    created it, so a rebuild of the view never drops the model links."""
    names = ORDER + [schemas.MODEL_LINK_TABLE]
    found = _modified(client, project, dataset, names)
    return [n for n in names if found[n]]


def missing_inputs(source_modified: dict) -> list[str]:
    """Link tables with an input table that does not exist yet (e.g. the PMA links before the
    first PMA and premarket builds). Pure function."""
    return [n for n in ORDER
            if any(source_modified.get(s) is None for s in schemas.LINK_TABLES[n])]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--project", required=True)
    ap.add_argument("--dataset", default=schemas.DATASETS["prod"])
    ap.add_argument("--print-only", action="store_true", help="print the SQL; no GCP call")
    ap.add_argument("--estimate-only", action="store_true", help="dry runs only (free)")
    ap.add_argument("--if-changed", action="store_true",
                    help="skip link tables newer than both of their sources")
    ap.add_argument("--max-gb", type=float, default=MAX_GB)
    a = ap.parse_args(argv)

    if a.print_only:
        for n in ORDER:
            print(f"-- {n}\n{create_sql(n, a.project, a.dataset)};\n")
        print(f"-- {schemas.LINKS_VIEW}\n{view_sql(a.project, a.dataset)};")
        return 0

    from google.cloud import bigquery
    client = bigquery.Client(project=a.project)
    sources = sorted({s for pair in schemas.LINK_TABLES.values() for s in pair})
    source_modified = _modified(client, a.project, a.dataset, sources)
    skip = missing_inputs(source_modified)
    for n in skip:
        log.warning("%s skipped: input table missing (%s)", n, ", ".join(
            s for s in schemas.LINK_TABLES[n] if source_modified.get(s) is None))
    todo = [n for n in ORDER if n not in skip]
    if a.if_changed and not a.estimate_only:
        todo = [n for n in tables_to_build(source_modified,
                                           _modified(client, a.project, a.dataset, ORDER))
                if n not in skip]
        if not todo:
            print("=== every link table is newer than its sources: nothing to build ===")
            return 0
        print(f"sources changed: rebuilding {', '.join(todo)}")

    spent = 0.0
    for n in todo:
        gb = client.query(select_sql(n, a.project, a.dataset), job_config=bigquery.QueryJobConfig(
            dry_run=True, use_query_cache=False)).total_bytes_processed / 1e9
        if a.estimate_only:
            print(f"  {n:24} {gb:7.3f} GB")
            continue
        if spent + gb > a.max_gb:
            log.error("STOP before %s: %.2f GB so far + %.2f GB > --max-gb %.1f",
                      n, spent, gb, a.max_gb)
            return EXIT_OVER_BUDGET
        prior = _prior(client, n, a.project, a.dataset) if n in PMA_LINKS else None
        job = client.query(create_sql(n, a.project, a.dataset), job_config=bigquery.QueryJobConfig(
            maximum_bytes_billed=max(10 * 1024 * 1024, int((a.max_gb - spent) * 1e9))))
        job.result()
        spent += (job.total_bytes_billed or 0) / 1e9
        counts = dict(next(iter(client.query(
            check_sql(n, a.project, a.dataset),
            job_config=bigquery.QueryJobConfig(maximum_bytes_billed=200_000_000)).result())))
        log.info("%s: %s", n, counts)
        print(f"  {n:24} {counts['links']:>9,} links; unlinked: {counts['left_unlinked']:,} "
              f"{schemas.LINK_TABLES[n][0]}, {counts['right_unlinked']:,} "
              f"{schemas.LINK_TABLES[n][1]}; other event: {counts['other_event']:,}")
        fails, warns = check_problems(counts, prior)
        for w in warns:
            log.warning("%s: %s", n, w)
        if fails:
            log.error("%s failed its checks: %s", n, "; ".join(fails))
            return EXIT_CHECK_FAILED
    if a.estimate_only:
        return 0
    client.query(view_sql(a.project, a.dataset, view_tables(client, a.project, a.dataset))).result()
    print(f"=== {a.dataset}: {len(todo)} link table(s) built, view {schemas.LINKS_VIEW} "
          f"updated, {spent:.3f} GB billed ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
