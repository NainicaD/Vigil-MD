"""Vigil MD — Daily acquisition DAG: FDA + GUDID → GCS

Runs daily. Fetches only sources that changed, then starts the loading DAG
(vigil_md_load.py: GCS → RAW → STAGING → PROD). See docs/WAREHOUSE_PLAN.md.

Tasks:
  1. check_manifest    — branch: changed sources' fetch tasks + trigger_load,
                         or trigger_load alone (pending files from an earlier
                         failed load), or no_update
  2. fetch.*           — fetch_sources.py --mode incremental per changed source
                         (fingerprint + SHA-256 checks, pending manifests;
                         GUDID converts XML → NDJSON during the fetch)
  3. validate_gcs      — confirm expected files landed in GCS
  4. log_summary       — log file counts and sizes to Airflow
  5. trigger_load      — start vigil_md_load with conf {"ingest_date": ds},
                         only after acquisition is done
  6. alert_on_failure  — triggered only if any task fails

The full load / backfill is a separate manual DAG (vigil_md_full_load.py).
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

from airflow import DAG
from airflow.sdk import TaskGroup
from airflow.providers.standard.operators.python import PythonOperator, BranchPythonOperator
from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.providers.standard.operators.trigger_dagrun import TriggerDagRunOperator
from airflow.task.trigger_rule import TriggerRule

log = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────
REPO       = Path(__file__).resolve().parents[1]
PYTHON     = sys.executable
BUCKET     = "vigil-md-raw-nd"
START_YEAR = 2016
END_YEAR   = 2026
LOAD_DAG_ID = "vigil_md_load"          # started by trigger_load

if str(REPO) not in sys.path:          # for scripts.acquisition.gudid_release
    sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))   # dags/ (shared modules)
from vigil_helpers import alert_on_failure, run_script, send_email  # noqa: E402,F401  (shared, issue #14)

default_args = {
    "owner":            "nainica",
    "retries":          2,
    "retry_delay":      timedelta(minutes=5),
    "email_on_failure": False,
}

# ── Helpers ───────────────────────────────────────────────────────────────────

def run_pytest(test_path: str, marker: str, env: dict[str, str] | None = None) -> None:
    """Run a pytest file as a subprocess. Raises on failure, skips, or no tests.

    A skipped test means a check did not run (e.g. a missing library), so it
    counts as a failure here.
    """
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.xml"
        cmd = [PYTHON, "-m", "pytest", test_path, "-m", marker,
               "-v", "-p", "no:cacheprovider", f"--junitxml={report}"]
        log.info("Running: %s", " ".join(cmd))
        result = subprocess.run(
            cmd, cwd=str(REPO),
            capture_output=True, text=True,
            env={**os.environ, **(env or {})},
        )
        if result.stdout:
            log.info(result.stdout)
        if result.stderr:
            log.warning(result.stderr)
        if result.returncode != 0:
            raise RuntimeError(
                f"pytest {test_path} failed (exit {result.returncode})\n"
                f"{result.stdout[-3000:]}"
            )
        suite = ET.parse(report).getroot()
        if suite.tag == "testsuites":
            suite = suite[0]
        tests = int(suite.get("tests", 0))
        skipped = int(suite.get("skipped", 0))
    if tests == 0 or skipped:
        raise RuntimeError(
            f"pytest {test_path}: {tests} tests, {skipped} skipped. "
            "Every check must run."
        )
    log.info("pytest %s: %d tests passed", test_path, tests)


# ── Task 1 — Check manifest ───────────────────────────────────────────────────

def check_manifest(**context):
    """
    Hit openFDA download.json and compare export_dates to last run.

    Returns:
      changed sources' fetch.* task IDs + "trigger_load"   (something changed)
      "trigger_load"      (nothing changed, but pending files wait to load)
      "no_update"         (nothing to do; no loading run)

    trigger_load is listed with the fetch tasks on purpose: a branch skips
    every direct downstream task it does not return, and trigger_load is one.
    It still waits for log_summary before it runs.
    """
    import requests
    from google.cloud import storage

    manifest = requests.get(
        "https://api.fda.gov/download.json", timeout=30
    ).json()
    device = manifest["results"]["device"]

    # Load saved state from GCS
    client = storage.Client()
    bucket = client.bucket(BUCKET)
    state_blob = bucket.blob("manifests/manifest_state.json")
    state = (
        json.loads(state_blob.download_as_text())
        if state_blob.exists() else {}
    )

    changed: list[str] = []
    for endpoint, source in [("enforcement", "enforcement"),
                             ("recall", "recall"), ("event", "maude")]:
        new_date = device[endpoint]["export_date"]
        old_date = state.get(f"openfda_{endpoint}_export_date")
        if new_date != old_date:
            log.info("%s changed: %s → %s", endpoint, old_date, new_date)
            changed.append(source)
        else:
            log.info("%s unchanged: %s", endpoint, new_date)

    # PMA is checked only after its first full load (vigil_md_full_load, sources ["pma"],
    # refetch on) is complete: the export date is saved at the fetch, the partition state only
    # after the RAW load commits. Without both the incremental fetch would fail every day, so
    # PMA is skipped, and an e-mail says so every run until the full load is done.
    pma = device.get("pma")
    has_date = "openfda_pma_export_date" in state
    loaded = has_date and bucket.blob("manifests/partitions/pma.json").exists()
    if not pma:
        log.warning("openFDA's download index lists no device.pma: PMA not checked this run")
    elif loaded:
        if pma["export_date"] != state["openfda_pma_export_date"]:
            log.info("pma changed: %s → %s", state["openfda_pma_export_date"], pma["export_date"])
            changed.append("pma")
        else:
            log.info("pma unchanged: %s", pma["export_date"])
    else:
        why = ("its export date is saved but its RAW load never finished (no "
               "manifests/partitions/pma.json)" if has_date
               else "no openfda_pma_export_date in the manifest state")
        msg = (f"PMA is not loaded ({why}): skipped. Run vigil_md_full_load with sources "
               f"[\"pma\"] and refetch on once.")
        log.warning(msg)
        send_email("Vigil MD: PMA not loaded", f"<p>{msg}</p>")

    # Also check GUDID via NLM's RSS feed (same picker as the fetch). If NLM cannot be reached
    # (timeout, connection error, HTTP error such as 504), GUDID counts as unchanged for this run
    # and the openFDA sources still load; the state is not touched, so the next run checks again.
    # A feed that answers but has no dated release still raises (no guessed snapshot, issue #6).
    from scripts.acquisition.gudid_release import RSS_URL, pick_latest_gudid
    try:
        resp = requests.get(RSS_URL, timeout=30)
        problem = None if getattr(resp, "status_code", 200) == 200 else f"HTTP {resp.status_code}"
    except Exception as e:  # pylint: disable=broad-except
        resp, problem = None, type(e).__name__
    if problem:
        log.warning("GUDID feed unreachable (%s): GUDID treated as unchanged this run "
                    "(last snapshot %s); it is checked again next run", problem, state.get("gudid_snapshot"))
    else:
        _, snapshot = pick_latest_gudid(resp.content)
        if snapshot != state.get("gudid_snapshot"):
            log.info("GUDID changed: %s → %s", state.get("gudid_snapshot"), snapshot)
            changed.append("gudid")
        else:
            log.info("GUDID unchanged: %s", snapshot)

    if changed:
        log.info("Changes detected — fetching: %s", ", ".join(changed))
        return [f"fetch.fetch_{s}" for s in changed] + ["trigger_load"]

    # Nothing new upstream, but an earlier load may have left files to load
    pending = list(client.list_blobs(BUCKET, prefix="manifests/pending/", max_results=1))
    if pending:
        log.info("No changes, but pending manifests exist (%s) — triggering the load",
                 pending[0].name)
        return "trigger_load"
    log.info("No changes — skipping fetch")
    return "no_update"


    


# ── Task 2 — Fetch all sources ────────────────────────────────────────────────

def fetch_one_source(source: str, **context):
    """Run fetch_sources.py for a single source (incremental mode)."""
    run_script(
        "scripts/acquisition/fetch_sources.py",
        "--bucket",     BUCKET,
        "--source",     source,
        "--start-year", str(START_YEAR),
        "--end-year",   str(END_YEAR),
        "--mode",       "incremental",
    )
    log.info("%s fetch completed successfully", source)


# ── Task 3 — Validate GCS ────────────────────────────────────────────────────

def validate_gcs(**context):
    """
    Test that expected files landed in GCS correctly.
    Runs tests/test_raw_data_integration.py (the single source for these
    checks): enforcement, recall, MAUDE per year in range, GUDID, manifest.
    Raises on any failure so Airflow marks the task red.
    """
    run_pytest(
        "tests/test_raw_data_integration.py", "integration",
        env={"VIGIL_START_YEAR": str(START_YEAR),
             "VIGIL_END_YEAR": str(END_YEAR)},
    )


# ── Task 4 — Log summary ──────────────────────────────────────────────────────

def log_summary(**context):
    """Log zip count and size of the newest export folder per source, and the total.

    Older export folders hold older versions of the same files, so they are not counted
    (same rule as scripts/warehouse/common.pick_latest).
    """
    from google.cloud import storage
    client = storage.Client()
    bucket = client.bucket(BUCKET)

    sources = {
        "enforcement": "raw/enforcement/",
        "recall":      "raw/recall/",
        "maude_event": "raw/event/",
        "gudid":       "raw/gudid/",
        "pma":         "raw/pma/",
    }

    total_files = 0
    total_bytes = 0

    log.info("=" * 50)
    log.info("GCS BUCKET SUMMARY: gs://%s/raw/ (newest export per source)", BUCKET)
    log.info("=" * 50)

    for source, prefix in sources.items():
        zips = [b for b in client.list_blobs(BUCKET, prefix=prefix) if b.name.endswith(".zip")]
        # raw/{endpoint}/{export_date or snapshot}/...: keep the newest folder only
        newest = max((b.name.split("/")[2] for b in zips), default="-")
        zips = [b for b in zips if b.name.split("/")[2] == newest]
        size = sum(b.size for b in zips)
        total_files += len(zips)
        total_bytes += size
        log.info(
            "%-15s %-10s %3d zip files   %8.1f MB",
            source, newest, len(zips), size / 1e6
        )

    log.info("-" * 50)
    log.info(
        "%-15s %-10s %3d zip files   %8.1f MB",
        "TOTAL", "", total_files, total_bytes / 1e6
    )
    log.info("=" * 50)


# ── DAG ───────────────────────────────────────────────────────────────────────

with DAG(
    dag_id="vigil_md_acquisition",
    description="Vigil MD — Incremental FDA + GUDID pull into GCS, then starts vigil_md_load",
    default_args=default_args,
    start_date=datetime(2026, 10, 1),
    schedule="0 6 * * *",   # daily at 6am
    catchup=False,
    max_active_runs=1,
    tags=["vigil-md", "acquisition", "fda"],
) as dag:

    # ── Check for updates ─────────────────────────────────────────────────────
    check = BranchPythonOperator(
        task_id="check_manifest",
        python_callable=check_manifest,
    )

    no_update = EmptyOperator(task_id="no_update")

    # ── Fetch ─────────────────────────────────────────────────────────────────
    #from airflow.utils.task_group import TaskGroup

        # ── Fetch (5 parallel tasks) ──────────────────────────────────────────────
    with TaskGroup("fetch", dag=dag) as fetch_group:
        fetch_enforcement = PythonOperator(
            task_id="fetch_enforcement",
            python_callable=fetch_one_source,
            op_kwargs={"source": "enforcement"},
            retries=3,
        )
        fetch_recall = PythonOperator(
            task_id="fetch_recall",
            python_callable=fetch_one_source,
            op_kwargs={"source": "recall"},
            retries=3,
        )
        fetch_maude = PythonOperator(
            task_id="fetch_maude",
            python_callable=fetch_one_source,
            op_kwargs={"source": "maude"},
            retries=5,
        )
        fetch_gudid = PythonOperator(
            task_id="fetch_gudid",
            python_callable=fetch_one_source,
            op_kwargs={"source": "gudid"},
            retries=5,
        )
        fetch_pma = PythonOperator(
            task_id="fetch_pma",
            python_callable=fetch_one_source,
            op_kwargs={"source": "pma"},
            retries=3,
        )

    # ── Validate ──────────────────────────────────────────────────────────────
    validate = PythonOperator(
        task_id="validate_gcs",
        python_callable=validate_gcs,
        # Only changed sources are fetched; the others are skipped by the branch
        trigger_rule=TriggerRule.NONE_FAILED_MIN_ONE_SUCCESS,
    )

    # ── Log summary ───────────────────────────────────────────────────────────
    summary = PythonOperator(
        task_id="log_summary",
        python_callable=log_summary,
    )

    # ── Start the loading DAG (only after acquisition is done) ────────────────
    # Runs after log_summary (sources fetched), or straight from the branch when
    # only pending files from an earlier failed load are left. A failed fetch,
    # validation or summary means no loading run.
    # trigger_run_id + skip_when_already_exists: a cleared or retried
    # acquisition run does not start a second loading run.
    trigger_load = TriggerDagRunOperator(
        task_id="trigger_load",
        trigger_dag_id=LOAD_DAG_ID,
        trigger_run_id="acq__{{ run_id }}",
        conf={"ingest_date": "{{ ds if ds is defined else dag_run.run_after | ds }}"},
        skip_when_already_exists=True,
        wait_for_completion=False,
        trigger_rule=TriggerRule.NONE_FAILED_MIN_ONE_SUCCESS,
    )

    # ── Alert on failure ──────────────────────────────────────────────────────
    alert = PythonOperator(
        task_id="alert_on_failure",
        python_callable=alert_on_failure,
        trigger_rule=TriggerRule.ONE_FAILED,
    )

    # ── Dependencies ──────────────────────────────────────────────────────────
    check >> [fetch_group, no_update, trigger_load]
    fetch_group >> validate >> summary >> trigger_load
    [fetch_group, validate, summary, trigger_load] >> alert