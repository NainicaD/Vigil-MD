# Vigil MD

**ML-based entity resolution across FDA medical device databases.**

Vigil MD links medical device records from four FDA sources. It finds records in different sources that describe the same manufacturer, device model or recall, and keeps different ones apart. The aim is one set of links that researchers can reuse to look up the recall history of a device or a manufacturer.

Inspired by Kramer et al. (2012), *Security and Privacy Qualities of Medical Devices: An Analysis of FDA Postmarket Surveillance*, PLoS ONE.

**Status (2026-11-21).** All 2016–2026 data is in BigQuery (RAW → STAGING → PROD, 26.9 million PROD rows). Three Airflow DAGs fetch, load, check and merge it daily. A load reaches PROD only after schema, value and anomaly checks; if a check fails, that source is not merged and an e-mail alert is sent. A bias analysis of PROD, with a reweighting fix, is in [`docs/BIAS_REPORT.md`](docs/BIAS_REPORT.md). About 670 tests run in CI for every pull request.

**Contents:** [Quickstart](#quickstart) · [How the pipeline works](#how-the-pipeline-works) · [Data checks and alerts](#data-checks-and-alerts) · [Scheduling](#scheduling-pools-and-priorities) · [BigQuery tables](#bigquery-tables) · [Data validation](#data-validation-schema-and-statistics) · [Anomaly detection](#anomaly-detection) · [Bias analysis](#bias-analysis-and-mitigation) · [DVC](#data-versioning-with-dvc) · [Logging (ELK)](#logging-elk) · [Testing and CI](#testing-and-ci) · [Repository structure](#repository-structure) · [Troubleshooting](#everyday-commands-and-troubleshooting) · [Changes](#changes)

---

## Data sources

| Source | URL | Role | Updates |
|---|---|---|---|
| FDA Enforcement | https://open.fda.gov/apis/device/enforcement/ | Recall actions and classification | Weekly |
| Device Recall | https://open.fda.gov/apis/device/recall/ | Recall details and corrective actions | Weekly |
| MAUDE | https://open.fda.gov/apis/device/event/ | Adverse event and malfunction reports | Quarterly files |
| GUDID | https://accessgudid.nlm.nih.gov/download | Canonical device identifiers | Monthly |

Scope: all device types; MAUDE 2016–2026. Enforcement, recall and GUDID are loaded in full. The only reliable common key is the UDI device identifier (UDI-DI): every GUDID record has one, and only part of MAUDE does.

---

## Quickstart

From a clean clone to a first pipeline run. Tested on macOS with Docker Desktop and Python 3.12. Each step says what you should see.

**Where to run commands:** everything below runs from `Data-Pipeline/` (`pytest`, `dvc`, the scripts). `docker compose` also works there: it finds `docker-compose.yaml` in the parent folder (the repository root), where the compose files and `.env` stay.

**Prerequisites:** Docker Desktop (at least 4 GB of memory for Docker), Python 3.10+ (3.12 tested; Great Expectations needs 3.10+), Git, the Google Cloud SDK, and access to the GCP project `vigil-md-1792696816` and the bucket `vigil-md-raw-nd`.

1. **Clone and install.**
   ```bash
   git clone https://github.com/NainicaD/Vigil-MD.git && cd Vigil-MD/Data-Pipeline
   conda create -n vigil python=3.12 && conda activate vigil   # or: python -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   ```
   All direct dependencies are pinned (DVC included); the install should end without conflict errors.

2. **GCP credentials.**
   ```bash
   gcloud auth login
   gcloud auth application-default login
   gcloud config set project vigil-md-1792696816
   gcloud auth application-default set-quota-project vigil-md-1792696816
   ```
   This creates `~/.config/gcloud/application_default_credentials.json`. The scripts, DVC and the Airflow containers all use it (the containers mount `~/.config/gcloud` read-only).

3. **Environment file.**
   ```bash
   cp ../.env.example ../.env
   ```
   `.env` lives at the repository root, next to `docker-compose.yaml`. Set `AIRFLOW_UID` to the output of `id -u`, and fill in the e-mail (SMTP) settings for the failure alerts. `_PIP_ADDITIONAL_REQUIREMENTS` is already set: it installs the Airflow providers, Great Expectations and sqlalchemy-bigquery in the containers.

4. **Start Airflow.**
   ```bash
   docker compose up airflow-init     # first time only: creates the metadata database and the admin user
   docker compose up -d
   docker compose ps
   ```
   The first start takes a few minutes (it installs the extra packages). Every `airflow-...` service should be `Up (healthy)`. The UI is at http://localhost:8080 (login `airflow` / `airflow`).

5. **Create the two pools (once per machine).** Without them, tasks stay queued with no error.
   ```bash
   docker compose exec airflow-scheduler airflow pools set vigil_warehouse 1 "BigQuery writers"
   docker compose exec airflow-scheduler airflow pools set vigil_upload 1 "GCS uploads (unzip)"
   docker compose exec airflow-scheduler airflow pools list
   ```
   You should see `vigil_warehouse` and `vigil_upload`, 1 slot each.

6. **Create the BigQuery tables** (safe to re-run; already done for the shared project).
   ```bash
   docker compose exec -w /opt/airflow/Vigil-MD/Data-Pipeline airflow-worker \
     python scripts/warehouse/create_tables.py --project vigil-md-1792696816
   ```

7. **Run the tests.**
   ```bash
   pytest -q
   docker compose exec -w /opt/airflow/Vigil-MD/Data-Pipeline airflow-worker python -m pytest tests/dags -q
   ```
   About 670 tests pass locally (the DAG tests skip there), and 113 DAG tests pass in the worker.

8. **Sample data (DVC).**
   ```bash
   dvc pull
   dvc repro
   dvc status
   ```
   `dvc status` should report `Data and pipelines are up to date`.

9. **First pipeline run: one small source.**
   ```bash
   docker compose exec airflow-scheduler airflow dags unpause vigil_md_full_load
   docker compose exec airflow-scheduler airflow dags trigger vigil_md_full_load \
     --conf '{"sources": ["enforcement"], "refetch": false, "rebuild_prod": false}'
   ```
   In the UI, enforcement's six steps (unzip, load_raw, staging, validate, check, merge) should turn green in about 3 minutes; the other sources are skipped. A full MAUDE load takes several hours, so start with enforcement. On an empty project, run the full load for all sources once before the daily DAGs (the incremental fetch needs the partition state it writes).

10. **Daily pipeline.** Unpause `vigil_md_load` first, then `vigil_md_acquisition`. Acquisition runs daily at 06:00 UTC, while the machine and Docker are running, and starts the load when it finishes.
    ```bash
    docker compose exec airflow-scheduler airflow dags unpause vigil_md_load
    docker compose exec airflow-scheduler airflow dags unpause vigil_md_acquisition
    ```

11. **Optional: logs in Kibana.** `docker compose -f ../docker-compose.elk.yml up -d`, then see [Logging (ELK)](#logging-elk).

To stop, use `docker compose stop` (not `down`), so nothing is recreated.

---

## How the pipeline works

Full design and decisions: [`docs/WAREHOUSE_PLAN.md`](docs/WAREHOUSE_PLAN.md).

### Three DAGs

| DAG | Schedule | What it does |
|---|---|---|
| `vigil_md_acquisition` | daily 06:00 UTC | Checks the FDA manifests and fetches **only the sources that changed** to GCS. Validates GCS, logs a summary, then `trigger_load` starts `vigil_md_load` with the same date. |
| `vigil_md_load` | none (triggered) | Per source: unzip → load RAW → build STAGING → **validate** → **check** → MERGE into PROD. MAUDE then builds its [event tables](#maude-event-tables-problems-and-narrative-text) (problem terms, narrative text). A source with nothing pending does nothing. After all sources: [`build_summaries`](#daily-summary-tables) rebuilds the summary tables whose inputs changed, and [`build_links`](#exact-links) the exact link tables. |
| `vigil_md_full_load` | none (manual) | First load, backfill, rebuild or recovery: the same six steps per source. Params: `sources`, `refetch`, `rebuild_prod`. Refuses to run while a daily DAG has a run in progress. |

```
vigil_md_acquisition (daily)                                   vigil_md_load (triggered)
check_manifest ─┬─ fetch.<changed sources> ─ validate_gcs ─ log_summary ─┐
                ├─ (pending files only) ─────────────────────────────────┴─ trigger_load ──▶ load.<source>:
                └─ no_update (nothing to do: no loading run)                  unzip → load_raw → staging → validate → check → merge
                                                                              MAUDE only, after merge: events_staging → events_problems → events_text
                                                                            after every source: build_summaries, build_links (only tables whose inputs changed)
```

![Graph view of a vigil_md_acquisition run in Airflow](docs/images/acquisition_dag.png)

*A daily `vigil_md_acquisition` run in Airflow: GUDID had no new release, so `fetch_gudid` was skipped; the three changed sources were fetched and checked, and `trigger_load` started the load. `no_update` and `alert_on_failure` were skipped because there was work to do and nothing failed.*

When does `vigil_md_load` run?

| Day | Loading run? |
|---|---|
| A source changed | Yes, after `log_summary` |
| No FDA change, but files from an earlier failed load are pending | Yes (retry) |
| No FDA change, nothing pending | No |
| Acquisition failed (fetch, validation or summary) | No |
| An acquisition run is cleared or retried | No second run (fixed `trigger_run_id`, `skip_when_already_exists`) |

Every DAG has `alert_on_failure` (trigger rule `ONE_FAILED`): it sends an e-mail when any task fails, including a failed data check. The two warehouse DAGs also end with `mark_run_failed` (same rule), which fails on purpose so the run itself is "failed": otherwise `build_summaries` and `build_links`, which run after a failed chain, would leave it "success" ([`docs/issue.md`](docs/issue.md) #16).

### How the incremental rules work

| Rule | How |
|---|---|
| Incremental ingestion | For each openFDA file (for example a MAUDE quarter file), the record count and size in openFDA's `download.json` are compared with the saved state (`gs://vigil-md-raw-nd/manifests/partitions/{source}.json`); for GUDID, the release date in the AccessGUDID feed. Unchanged → copied inside GCS, not downloaded again. |
| Content-hash check | Changed or new → downloaded, and its SHA-256 compared with the last load. Same hash → not loaded, even under a new export path. A second hash, over the unzipped records, catches a new zip that holds the same records. |
| Changed reports only (MAUDE) | openFDA re-exports rewrite every MAUDE file even when the reports are the same. The unzip step fingerprints each report (whole record; list order, repeated list values and the renumbered `device_sequence_number` ignored) and writes only new or changed reports. A file with nothing new is not loaded. Fingerprints are saved per file and count only after that file's RAW load commits ([`scripts/warehouse/report_delta.py`](scripts/warehouse/report_delta.py)). A full load still writes every report. |
| Newest export only | If several exports are waiting (for example after a delayed load), only the newest version of each file is loaded ([`docs/issue.md`](docs/issue.md) #15). |
| Partition pruning | RAW and STAGING are split by `_ingest_date` and **reject queries without a filter on it**. Staging reads one day of RAW; the MERGE reads only the PROD date range of that day's data. |
| Idempotent loading | Running a step twice gives the same result. `vigil_md_ops.load_log` records every loaded file and its hash. The raw load replaces one file's rows for one day in a single transaction; staging replaces one day; the MERGE updates a row only when its `record_hash` changed. |

GUDID is an XML release (210 parts, about 5.2 million devices). It is converted to NDJSON **during the fetch** from a local temp copy, and each part's device count is checked against the XML header. openFDA files are converted in the unzip step, to gzip-compressed NDJSON.

### GCS layout

| Path | What |
|---|---|
| `raw/{endpoint}/{export_date}/{quarter}/{file}.zip`, `raw/gudid/{snapshot}/{file}.zip` | Original downloads (source of record) |
| `ndjson/{source}/{date}/{partition_key}.ndjson.gz` | Gzip-compressed, one line per record: `{"payload": <record>}` |
| `manifests/manifest_state.json` | Export dates per source (read by `check_manifest`) |
| `manifests/partitions/{source}.json` | Per-partition fingerprint and hashes (incremental state) |
| `manifests/pending/{source}/*.json` | Files waiting to load. Deleted after the raw load commits. |
| `fingerprints/maude/current/{partition_key}.json.gz` | Report fingerprints of each MAUDE file as PROD holds it. `fingerprints/maude/pending/{date}/…` until the file's load commits |
| `_incoming/` | Temporary, during a download |

---

## Data checks and alerts

Between staging and the merge, each source runs two check steps in both warehouse DAGs:

| Step | Runs | What it checks |
|---|---|---|
| `validate` | `scripts/validation/run_validation.py --values --stats` | Live schema against `schemas.py`, Great Expectations value checks, and per-column statistics. See [Data validation](#data-validation-schema-and-statistics). |
| `check` | `scripts/warehouse/check_staging.py` | Anomaly checks against baselines and the previous load. See [Anomaly detection](#anomaly-detection). |

- Exit code `3` means a data problem: the task fails at once (`DataCheckFailed`), **with no retry**, because retrying would not change the data. Other errors, such as a network error, are retried as usual.
- Results are saved to `logs/validation/<source>/<ingest_date>.json` and statistics to `logs/statistics/<source>/<ingest_date>.json` (in `logs/`, not in Git). A day with no rows saves no statistics file. Statistics that would scan more than 5 GB are skipped with a warning: a cost limit is not a data failure.
- `CHECKS_ENFORCE` in `dags/vigil_checks.py` is one switch for both DAGs:

| Value | What a failed check does |
|---|---|
| `True` (current, since 2026-10-27) | Fails the task: that source is not merged and the alert e-mail is sent; the other sources continue |
| `False` | Logs a warning; the merge continues (warn-only, for example while a threshold is tuned) |

---

## Scheduling: pools and priorities

Each step runs in one of three pools (defined in `dags/vigil_checks.py`):

| Pool | Slots | Steps | Why |
|---|---|---|---|
| `vigil_upload` | 1 | unzip | GCS uploads share one connection |
| `vigil_warehouse` | 1 | load_raw, staging, merge, refetch | BigQuery cancels concurrent transactions on the same table (`load_log`) |
| `default_pool` | 128 | validate, check | Read-only queries |

The two one-slot pools run at the same time, so one source's BigQuery steps run while the next source uploads. All warehouse steps use `weight_rule="upstream"` with a priority per source (enforcement 4, recall 3, GUDID 2, MAUDE 1): small sources go first, and each source's chain finishes before the next source's long upload delays it.

Measured with Airflow Gantt charts (2026-10-27, full load of recall, enforcement and GUDID): before this change, enforcement waited about 32 minutes for the single slot, and every source was ready only at the end of the run. After it, enforcement was in PROD after about 50 seconds and recall after about 2 minutes. Details: Data Pipeline Report, section 12.

---

## BigQuery tables

Defined in one place: [`scripts/warehouse/schemas.py`](scripts/warehouse/schemas.py). `create_tables.py` creates them and **raises if an existing table has different columns**. It never touches `vigil_md_processed.*` or `*_sample` tables.

### Layers

| Table | Partition | Cluster | Key | Contents |
|---|---|---|---|---|
| `vigil_md_raw.{source}_raw` | `_ingest_date` (DAY), filter required | `_source_file` | — | One row per source record, unchanged, in `payload` (JSON). Plus `_source_file`, `_source_partition`, `_zip_sha256`, `_content_sha256`, `_loaded_at`. |
| `vigil_md_staging.{source}_stg` | `_ingest_date` (DAY), filter required | merge key | merge key | Flattened and typed columns, deduplicated per day, `record_hash`. |
| `vigil_md_prod.{enforcement,recall,maude}` | `_part_date` (MONTH) = `COALESCE(record_date, 1900-01-01)` | merge key | merge key | Upserted source of truth. `first_loaded_at`, `last_updated_at`. |
| `vigil_md_prod.gudid` | none (its dates change) | `source_record_id` | `source_record_id` | Same as above. |
| `vigil_md_ops.load_log` | none | `source` | — | One row per loaded file: `source_file`, `zip_sha256`, `content_sha256`, `ingest_date`, `row_count`, `mode`, `loaded_at`. |
| `vigil_md_staging.maude_events_stg` | `_ingest_date` (DAY), filter required, **partitions expire after 14 days** | `mdr_report_key` | `mdr_report_key` | One row per MAUDE report: problem term arrays and the narrative text array. See below. |
| `vigil_md_prod.maude_problems`, `vigil_md_prod.maude_text` | `_part_date` (MONTH) = `COALESCE(date_received, 1900-01-01)` | `mdr_report_key` | see below | MAUDE problem terms and narrative text, one-to-many per report. |

`{source}` is `enforcement`, `recall`, `maude` or `gudid`.

### Merge keys

| Source | Merge key | Notes |
|---|---|---|
| enforcement | `source_record_id` (= `recall_number`) | |
| recall | `source_record_id` (= `product_res_number`) | |
| maude | `source_record_id` (= `mdr_report_key`) + `device_seq` | One row per device in `device[]`. A report with no devices keeps one row (`device_seq` 0). |
| gudid | `source_record_id` (= `publicDeviceRecordKey`) | `udi_di` = the Primary `deviceId`. |

Rows with a NULL merge key are not staged (a warning with the count is logged). RAW keeps them.

### Columns (staging and prod)

Same names as `flatten_to_parquet.py`. `record_date` / `publish_date` are DATE. Full lists: `schemas.FLAT_COLUMNS`.
`manufacturer_name_norm` is a matching key (lowercase, legal suffix removed); show `manufacturer_name_raw`, the complete name, to users.
PROD `maude.udi_di` is the **last UDI-DI FDA published**: when a later export blanks it, PROD keeps the value and sets `udi_di_removed_at` (FDA's current value is then NULL; [`docs/issue.md`](docs/issue.md) #18).

| Source | Columns |
|---|---|
| enforcement | `source`, `source_record_id`, `link_key`, `event_id`, `manufacturer_name_raw`, `manufacturer_name_norm`, `device_name_raw`, `recall_class`, `reason_text`, `scope_text`, `record_date`, `status`, `distribution_pattern` |
| recall | `source`, `source_record_id`, `link_key`, `res_event_number`, `manufacturer_name_raw`, `manufacturer_name_norm`, `device_name_raw`, `product_code`, `reason_text`, `scope_text`, `record_date`, `recall_status`, `root_cause`, `action` |
| maude | `source`, `source_record_id`, `device_seq`, `manufacturer_name_raw`, `manufacturer_name_norm`, `device_name_raw`, `model_number_raw`, `catalog_number`, `lot_number`, `udi_di`, `product_code`, `record_date`, `event_type`, `adverse_event_flag`, `report_number`; PROD only: `udi_di_removed_at` |
| gudid | `source`, `source_record_id`, `udi_di`, `manufacturer_name_raw`, `manufacturer_name_norm`, `device_name_raw`, `model_number_raw`, `catalog_number`, `product_codes` (ARRAY), `device_record_status`, `publish_date`, `distribution_status` |

### MAUDE event tables (problems and narrative text)

Built by [`scripts/warehouse/build_maude_events.py`](scripts/warehouse/build_maude_events.py), three tasks after `merge_maude` in both warehouse DAGs. `mdr_report_key` joins to `maude.source_record_id`.

| Table | One row per | Columns |
|---|---|---|
| `maude_events_stg` | report, per ingest date | `mdr_report_key`, `event_type`, `date_received`, `date_of_event`, `date_report`, `product_problems` (ARRAY), `patient_problems` (ARRAY), `mdr_text` (JSON), `record_hash` |
| `maude_problems` | report × `problem_type` × `problem_term` | `mdr_report_key`, `problem_type` (`device` from `product_problems`, `patient` from `patient[].patient_problems`), `problem_term`, `event_type`, `date_received`, `last_updated_at` |
| `maude_text` | narrative text entry | `mdr_report_key`, `mdr_text_key`, `text_type_code`, `patient_sequence_number`, `event_type`, `date_received`, `date_report`, `text`, `last_updated_at` |

- **One RAW scan per ingest date** (about 49 GB for a full MAUDE export) fills staging; the two prod tables are built from staging.
- **Each report's rows are replaced**: delete the batch's reports, insert their new rows, roll back on a duplicate key, in one transaction.
- **`maude_text` is filtered** by [`maude_events_config.py`](scripts/warehouse/maude_events_config.py): default `Description of Event or Problem`; `Death`, `Injury` and `Malfunction`; 2016–2026. Texts are trimmed, control characters removed, empty texts dropped, one row per (`mdr_report_key`, `mdr_text_key`). openFDA has two text types: `Description of Event or Problem` and `Additional Manufacturer Narrative`.
- **Cost guard:** every step is dry-run first and stops above `--max-gb` (defaults: staging 60, problems 10, text 50; a full MAUDE export scans about 49, 3 and 32 GB, and the text step 44.5 GB on the 2026-11-17 export); the job also gets `maximum_bytes_billed`.
- **Staging expires after 14 days**, so full text does not pile up. Within that time a changed text filter can be applied again from staging (`--step text`); later it needs the staging step again (one RAW scan).

```bash
python scripts/warehouse/build_maude_events.py --project vigil-md-1792696816 --ingest-date <date> --step staging --estimate-only
python scripts/warehouse/build_maude_events.py --project vigil-md-1792696816 --ingest-date <date> --step text --count-only
```

```sql
-- Top device problems for one product code, with how many reports were deaths or injuries
SELECT p.problem_term, COUNT(DISTINCT p.mdr_report_key) AS reports,
       COUNTIF(p.event_type IN ('Death', 'Injury')) AS death_or_injury
FROM `vigil-md-1792696816.vigil_md_prod.maude_problems` AS p
JOIN (SELECT DISTINCT source_record_id FROM `vigil-md-1792696816.vigil_md_prod.maude`
      WHERE product_code = 'LZG') AS m ON m.source_record_id = p.mdr_report_key
WHERE p.problem_type = 'device'
GROUP BY p.problem_term ORDER BY reports DESC LIMIT 10;
```

### Daily summary tables

Pre-computed facts per **entity**, so the chatbot and the website read a few rows instead of
scanning `maude` for every question (3.5-4.7 GB per question without them). Built by
[`scripts/warehouse/build_summaries.py`](scripts/warehouse/build_summaries.py) in
`vigil_md_prod`, each table replaced in one `CREATE OR REPLACE TABLE ... AS SELECT`. Column lists:
`schemas.SUMMARY_TABLES`.

**Lookups:** each table has a `bucket` column (0-999, from SHA-1 of `entity_type|entity_id`:
`summary_config.entity_bucket()`) and is partitioned by it, clustered by entity. Filter on
`bucket`, `entity_type` and `entity_id`: BigQuery then reads one partition. Clustering alone is
not enough, because BigQuery checks `maximum_bytes_billed` against the whole table for a
clustered-only filter (an `entity_reports` lookup was refused at 200 MB: "2.98 GB required").

An entity is a **device** (GUDID records grouped by company and brand name; its reports are the
MAUDE rows with one of its UDIs, i.e. exact UDI links only), a **product_code**, or a
**manufacturer** (`manufacturer_name_norm`).

| Table | One row per | Contents |
|---|---|---|
| `device_catalog` | device | `device_id` (`'dev:'` + 12 hex of SHA-1 of `company_norm|brand_key`, the same id as the chatbot's search index), name, company, product codes, UDIs, top model numbers |
| `entity_reports` | entity × report | event type, date and `first_loaded_at` (when the report first reached PROD; the weekly digest's "new this week"): which reports belong to each entity; `link_method` for devices: `udi` (exact UDI link) or `model` (matching model, `link_maude_gudid_model`; a report linked both ways counts once, as `udi`) |
| `entity_possible_reports` | device × report | possible matches: the matching model matched one reported device to GUDID records of two or more devices, so the report may be about any of them (`other_device_ids`); event type, date, `first_loaded_at`. Not in `entity_reports` and never in a total; empty without model links |
| `entity_counts` | entity × year × event type | reports (confident links only); `model_reports`: of these, the reports linked by the matching model; `possible_reports`: possible matches, not in `reports` |
| `entity_problems` | entity × problem term | top 25 device and patient terms by reports (no-information terms left out), plus one `no_harm` row; term lists in [`summary_config.py`](scripts/warehouse/summary_config.py) |
| `entity_recalls` | entity × recall | class, date, status, product, firm, reason, root cause, action, `first_loaded_at`; `matched_by` = product code, manufacturer, or (device) the device's name in the recall text of one of its product codes |
| `entity_catalog` | entity | title, company, product codes, top brand names, total reports, deaths, injuries, malfunctions (what a search index needs) |

- **Daily:** the `build_summaries` task of `vigil_md_load` runs after every source's chain (also
  when one failed) with `--if-changed`: it rebuilds only the tables whose inputs changed since
  they were built (table metadata, free). Recall-only days rebuild `entity_recalls` (about
  0.6 GB); MAUDE days about 11 GB (about 1.25 GB more with model links, for the possible matches);
  a new GUDID release all seven (about 12 GB). The full load
  always rebuilds all.
- **Cost guard:** each statement is dry-run just before it runs; the build stops before passing
  `--max-gb` (30); every job has `maximum_bytes_billed`. A duplicate `device_id` stops it (exit 3).
- **Checked on `vigil_md_dev`** (2026-11-07, 0.24 GB): counts, top device and patient problems,
  no-harm counts and recall totals equal the chatbot's live queries for LZG, BZD, PKU,
  Respironics and the DreamStation device (0 differences).

```bash
python scripts/warehouse/build_summaries.py --project vigil-md-1792696816 --print-only
python scripts/warehouse/build_summaries.py --project vigil-md-1792696816 --estimate-only
python scripts/warehouse/build_summaries.py --project vigil-md-1792696816 --if-changed
python scripts/warehouse/build_summaries.py --project vigil-md-1792696816 --dataset vigil_md_dev
# after a layout change (partitioning, clustering): drops and rebuilds the summary tables only
python scripts/warehouse/build_summaries.py --project vigil-md-1792696816 --recreate --yes-recreate
```

### Exact links

Which records in two sources describe the same thing, by a shared identifier (no ML). Built by
[`scripts/warehouse/build_links.py`](scripts/warehouse/build_links.py) in `vigil_md_prod`; column
list: `schemas.LINK_COLUMNS`. This is the warehouse version of the DVC sample stage
`exact_linking` (`scripts/matching/exact_linking.py`, 200-record samples).

| Table or view | One row per | How |
|---|---|---|
| `link_enforcement_recall` | enforcement action × recall product | enforcement `recall_number` = recall `product_res_number` (the `link_key` of both). `event_id` and `res_event_number` are compared as a second check (`same_event`) |
| `link_maude_gudid_model` | MAUDE row × GUDID device the matching model calls MATCH | [`scripts/warehouse/load_model_links.py`](scripts/warehouse/load_model_links.py), run by the `vigil_md_matching` DAG: `method = 'model'`, `score`, `match_kind`; `link_key`, `event_id` and `same_event` are null |
| `links` (view) | link | every link table, in one shape: `link_type`, `left_source`/`left_id`, `right_source`/`right_id`, `link_key`, `event_id`, `same_event`, `method` (`exact_id` or `model`), `score` and `match_kind` (null for exact links), `built_at` |

- **One table per kind of link, each written only by its producer:** a rebuild replaces only its
  own table, never another producer's rows. `build_links.py` keeps `link_maude_gudid_model` in
  the view once that table exists.
  The tables and the view may be written only to `vigil_md_prod` or a `vigil_md_dev*` dataset.
- **Model links (`vigil_md_matching`, started by `vigil_md_load.trigger_matching` after each
  load, default dataset `vigil_md_prod`; runbook: [`docs/MATCHING_RUNBOOK.md`](docs/MATCHING_RUNBOOK.md)):**
  `candidates` (Model-Development/matching `s13`, MAUDE rows with no usable UDI link changed since
  the last load, streamed to parquet) → `score` (`s12`, the released bundle in
  `Model-Development/matching/models/` with the IE gate in the `ie_gate` param; memory one chunk
  per worker) → `load_links` (one transaction: delete the links of re-scored MAUDE rows, insert,
  roll back on a duplicate pair; one link per reported device (`left_id` = report|device_seq) and
  site device (`device_catalog`, company + brand): the strongest match kind, then the highest
  score; then the table label `model_version`) → `build_summaries` (`--if-changed`: a reported
  device whose links fall under one device is a confident link, `entity_reports.link_method =
  'model'`, `entity_counts.model_reports`; one with links under two or more devices is a
  **possible match** on each, `entity_possible_reports`, `entity_counts.possible_reports`, shown
  apart and never in a total). **Switch:** summaries include model links only for the datasets in
  `dags/vigil_checks.py` `MODEL_LINK_SUMMARY_DATASETS` (`build_summaries.py --model-links`):
  `vigil_md_dev` and, since 2026-12-02, `vigil_md_prod` (runbook section 7b). No candidates: the run skips. `full=true` re-scores every
  row (backfill); a link table made by another bundle or gate also makes the next run re-score
  every row. Each run sends one ELK record, `matching_run_metrics`: decision rates, score
  quantiles and histogram, `score_psi` against a baseline report, link counts. These are signals
  without labels, not precision or recall. Retraining is a separate task.
- **Monitoring (ELK, Kibana dashboard "Vigil MD matching"):**
  - `matching_chunk_scored`: one record per scored chunk (pairs, seconds, pairs/s, decisions,
    peak memory, resumed). `score` saves each chunk, so its 2 retries continue from the last one.
  - `matching_run_metrics` also has storage: link and candidate table bytes (table metadata, free)
    and the run folder's bytes.
  - `matching_task_failed` / `matching_task_retry`: sent by the task callbacks (`vigil_helpers.py`).
  - `matching_udi_agreement`: the weekly `vigil_md_matching_check` DAG (Monday 07:00 UTC on vigil_md_prod, starts unpaused)
    scores a 1% sample of MAUDE rows that have an exact UDI link and compares the links with the
    row's own UDI (precision, recall, candidate recall). A trend: UDI rows are easier than the pool.
  - Container CPU, memory and disk I/O: Metricbeat (`docker-compose.elk.yml`, `metricbeat-*`).
  - `python3 elk/kibana/setup_kibana.py` creates the data views, the dashboard and 5 alert rules
    (no run in 8 days, `score_psi > 0.2`, a failed task, UDI precision: a warning from 0.90 to 0.95 and an alert below 0.90, a chunk above
    3000 MB). Alerts go to the index `vigil-md-alerts`. Kibana needs `KIBANA_ENCRYPTION_KEY` in `.env`.
- **PROD (2026-11-10):** 40,447 links; 2 of 40,449 enforcement records and 19,256 of 59,703
  recall products have no partner (recall products not, or not yet, in the enforcement
  reports); every link's events agree. Building it read about 2 MB (billed 0.021 GB).
- **Checked on `vigil_md_dev`:** 139 links, the same rows as a plain join of the two tables
  (0 in one but not the other), all `exact_id`, every pair with the same manufacturer.
- **Daily:** the `build_links` task of `vigil_md_load` runs after every source's chain (also when
  one failed) with `--if-changed`: it rebuilds only when enforcement or recall changed since the
  link table was built. The full load always rebuilds.
- **Checks:** a duplicate (left_id, right_id) pair, or no links while both sources have rows,
  stops the build before the view is updated (exit 3); above `--max-gb` (1) it stops with exit 2.

```bash
python scripts/warehouse/build_links.py --project vigil-md-1792696816 --print-only
python scripts/warehouse/build_links.py --project vigil-md-1792696816 --estimate-only
python scripts/warehouse/build_links.py --project vigil-md-1792696816 --if-changed
python scripts/warehouse/build_links.py --project vigil-md-1792696816 --dataset vigil_md_dev
```

### Querying

RAW and STAGING **reject queries without a filter on `_ingest_date`** (this keeps scans small):

```sql
-- PROD: the source of truth (no filter needed; filter on _part_date to scan less)
SELECT source_record_id, manufacturer_name_raw, manufacturer_name_norm, recall_class, record_date
FROM `vigil-md-1792696816.vigil_md_prod.enforcement`
WHERE _part_date >= '2024-01-01';

-- RAW: the original record for one day
SELECT JSON_VALUE(payload, '$.recall_number') AS recall_number, payload
FROM `vigil-md-1792696816.vigil_md_raw.enforcement_raw`
WHERE _ingest_date = '2026-10-26'
LIMIT 10;

-- All history (any filter on the partition column works)
SELECT COUNT(*) FROM `vigil-md-1792696816.vigil_md_staging.maude_stg`
WHERE _ingest_date >= '1900-01-01';

-- What was loaded, per source
SELECT source, COUNT(*) AS files, SUM(row_count) AS row_total, MAX(loaded_at) AS last_load
FROM `vigil-md-1792696816.vigil_md_ops.load_log`
GROUP BY source;
```

---

## Data validation (schema and statistics)

`scripts/validation/` checks each staging table's schema and values with Great Expectations 1.24, and generates per-column statistics, one load (`_ingest_date` partition) at a time. It only reads BigQuery. In the pipeline it runs as the `validate` step; it can also run by hand.

| Check | How | Source of the rules |
|---|---|---|
| Schema: columns, types, modes | Live table metadata vs `schemas.py` (no data read, no cost) | `scripts/warehouse/schemas.py` |
| Keys not NULL and unique | Great Expectations | `MERGE_KEYS` |
| Allowed values, formats, date ranges | Great Expectations, with `mostly` margins | `RULES` in `scripts/validation/expectations.py` |
| Statistics per column | One query per table | Null %, distinct, blanks, text lengths, top values, min/max, array sizes |

Run by hand (needs the GCP credentials from the Quickstart):

```bash
# Schema check only (free)
python scripts/validation/run_validation.py --project vigil-md-1792696816

# Cost estimate (BigQuery dry run, free) for the value checks and statistics
python scripts/validation/run_validation.py --project vigil-md-1792696816 --values --stats --estimate-only

# Value checks and statistics for one source (latest load by default)
python scripts/validation/run_validation.py --project vigil-md-1792696816 --source recall --values --stats
```

Options:

- `--ingest-date YYYY-MM-DD`: which load to check (default: the latest).
- `--max-gb` (default 2): stop any query estimated above this size. `--stats-max-gb`: a separate limit for the statistics.
- `--out-dir`, `--results-dir`: where statistics and results go. By hand, the defaults are `reports/statistics/` and `reports/validation/`; the first set, from 2026-10-26, is committed as the baseline.
- Exit codes: `0` all passed, `3` a check failed (a data problem), anything else an unexpected error.

**Cost.** The value checks run several queries per source (Great Expectations computes about 40–50 metrics); the statistics are one query per table, about 6 GB for all four sources on a full load. Daily loads only contain changed files, so their partitions, and the cost, are much smaller.

**Results (2026-10-26 full load).** All four schemas match, and the value checks pass: enforcement 5/5, recall 5/5 (454 invalid product codes, inside the 2% margin), GUDID 5/5, MAUDE 6/6. The GUDID UDI-DI length rule first failed on 312 six-character identifiers; all 312 are HIBCC identifiers, so the rule now allows 6–23 characters.

---

## Anomaly detection

`scripts/warehouse/check_staging.py` checks one day of STAGING before it is merged into PROD. Thresholds and baselines are in `scripts/warehouse/check_config.py`.

| Check | Catches |
|---|---|
| Raw-to-staged gap | Rows lost in staging (also a load where every key is NULL, which would otherwise stage nothing with no error) |
| Volume | A drop against the previous load of the same source |
| Null rates | A rise above the baseline, per column |
| Dates | Dates in the future or before 1970 |
| Whitespace-only values, product codes, allowed values | Invalid formats and new categories |
| Placeholder values | A rise in values such as `N/A`, `none`, `unknown` or `TBD`, against the baseline |
| Text length | Values longer than the set maximum (recall `reason_text`: 5,000 characters) |
| Category mix | A large shift in the share of a category |

Each check reports PASS, WARN or FAIL; a FAIL exits with code `3`. Options: `--project`, `--source`, `--ingest-date`, `--warn-only` (report FAILs but exit 0), `--print-only` (print the SQL, no GCP call).

---

## Bias analysis and mitigation

`scripts/analysis/bias_slices.py` checks whether linking and data quality are uneven across slices of the data; `scripts/analysis/bias_mitigation.py` corrects the main finding. Both run **read-only `SELECT`s on `vigil_md_prod` only** (a guard rejects any other dataset or any write), with a dry-run cost check and `maximum_bytes_billed` on every query. Full results, limitations and further proposals: [`docs/BIAS_REPORT.md`](docs/BIAS_REPORT.md).

**What it measures, per slice** (year, event type, adverse-event flag, product code, manufacturer, manufacturer tier, recall class/status/root cause, GUDID status): UDI availability, primary-DI match (the rule of `exact_linking.py`), end-to-end MAUDE→GUDID link coverage, recall↔enforcement link coverage, and field completeness. Each slice gets a Wilson 95% CI; a slice is flagged when n ≥ 30, the gap to the overall rate is at least 10 points, and its CI excludes the overall rate.

**Findings.** 61.9% of MAUDE rows have a UDI and 81.2% of those match, so 50.2% link end to end. The linked rows are skewed: Death reports are 0.55% of all rows but 0.42% of linked rows; top-10 manufacturers 52.3% and 58.4%; long-tail manufacturers 14.9% and 12.0%. Several diabetes-device makers have UDIs that do not match a primary DI; normalization would recover only 20 of 2.5 million unmatched UDIs.

**Mitigation.** Inverse probability weighting of the linked rows (cells: event type × manufacturer tier × year group), checked on two variables the weights do not use (adverse-event flag, product code), with the cost reported as the effective sample size (85.9% with the recommended trimmed weights). Fairlearn `MetricFrame` computes the link rate per slice and agrees with `bias_slices.py` within 5 × 10⁻⁷. The recommended weights are `weight_full_trimmed` in `reports/bias/mitigation_weights.csv`.

**Run it** (with the GCP credentials from the Quickstart):

```bash
python scripts/analysis/bias_slices.py --project vigil-md-1792696816 --print-only               # SQL only, no GCP call
python scripts/analysis/bias_slices.py --project vigil-md-1792696816 --estimate-only --max-gb 5 # free dry runs
python scripts/analysis/bias_slices.py --project vigil-md-1792696816 --max-gb 5                 # → data/interim/bias/
python scripts/analysis/bias_mitigation.py --project vigil-md-1792696816                         # → reports/bias/
```

- **Cost:** about 7.6 GB for `bias_slices.py` (`--max-gb 5` is needed: the MAUDE completeness query scans about 3.9 GB) and about 1.3 GB for the mitigation. A re-run within 24 hours can come from the BigQuery cache and scan nothing.
- **Order:** run `bias_slices.py` first; the mitigation's Fairlearn cross-check reads its `link_coverage.csv`. `bias_mitigation.py --from-cells data/interim/bias/mitigation_cells.csv` recomputes without querying BigQuery.
- **Exit codes:** `0` = done, `3` = stopped by the cost guard.
- **Outputs:** `data/interim/bias/` (git-ignored: `udi_availability.csv`, `primary_di_match.csv`, `link_coverage.csv`, `field_completeness.csv`, `unmatched_udi_shape.csv`, `summary.json`) and `reports/bias/` (committed: `mitigation_summary.json`, `mitigation_shares.csv`, `mitigation_weights.csv`).

`docs/BIAS_REPORT.md` is written by hand from these files. After a re-run, compare `summary.json` with the report and update its numbers.

**Model metrics by slice** (both models, file in and file out, no BigQuery): `scripts/analysis/model_metrics_report.py` writes `reports/models/MODEL_METRICS.md` from the matching model's weekly UDI check (`check_report.json`, with the slices of `s14_udi_agreement.py`) and the query router's test-set evaluation (`query_router.evaluate --out`, with the slices of `query_router/bias.py`). The matching numbers come from prod rows whose device is known from their UDI; the router has no labelled live traffic, so its numbers come from the hand-written test set. Usage is in the script's docstring.

---

## Data versioning with DVC

DVC versions the sample data and the local sample pipeline. The data lives in the DVC remote `gs://vigil-md-raw-nd/dvc-store`; git tracks only the pointer files (`data/raw/samples.dvc`, `dvc.yaml`, `dvc.lock`).

The full-scale data (Airflow → GCS → BigQuery) is not managed by DVC. It is versioned by the unchanged source zips in `raw/`, per-file content hashes, the pending manifests, and `vigil_md_ops.load_log`.

### Sample pipeline (`dvc.yaml`)

```
data/raw/samples.dvc
        |
     flatten
     /     \
exact_linking  blocking
```

| Stage | Script | Outputs in `data/interim/` |
|---|---|---|
| `flatten` | `scripts/preprocessing/flatten_to_parquet.py` | `{enforcement,recall,maude,gudid}_flat.parquet` |
| `exact_linking` | `scripts/matching/exact_linking.py` | `links_enforcement_recall.parquet`, `links_maude_gudid.parquet`, `linking_report.json` |
| `blocking` | `scripts/matching/blocking.py` | `candidate_pairs.parquet`, `blocking_report.json` |

`dvc.lock` records the hash of every script, input and output, so a run can be reproduced exactly. The matching scripts always write their outputs, as empty tables when nothing matches, so every run produces the same set of files.

```bash
dvc pull      # get the data
dvc repro     # re-runs only the stages whose script or inputs changed
dvc status    # 'Data and pipelines are up to date' when outputs match dvc.lock
dvc dag       # shows the stage graph
```

After changing the samples or a pipeline script:

```bash
dvc add data/raw/samples          # only if the sample files changed
dvc repro                         # rebuild the affected stages
dvc push                          # upload the new data versions
git add data/raw/samples.dvc dvc.lock
git commit -m "data: <what changed>"
git push
```

Do not run `dvc add data/interim`: those files are produced by the pipeline and tracked in `dvc.lock`.

---

## Logging (ELK)

Every script logs through `scripts/logger.py` (console and Logstash). ELK (Elasticsearch, Logstash, Kibana) runs separately from Airflow:

```bash
docker compose -f ../docker-compose.elk.yml up -d      # first start
docker compose -f ../docker-compose.elk.yml stop       # pause (use stop, not down)
docker compose -f ../docker-compose.elk.yml start      # resume
```

Kibana is at http://localhost:5601. Filebeat reads all Airflow task logs in `logs/` (including logs from before ELK was started), and Logstash parses Airflow 3's one-JSON-object-per-line format. Searchable fields include `dag_id`, `task_id`, `attempt`, `log_level`, `log_message`, `error_type` and `error_message`; `@timestamp` is the time the event happened. In Kibana, open **Discover** and use the data view `vigil-md-logs-*`. Saved searches: *Full load runs* and *Errors*.

**Use `stop`, not `down`:** `down` deletes the Filebeat container, so the next `up` re-reads every log file and indexes it a second time.

---

## Testing and CI

All GCP calls are mocked: **no test touches real GCS or BigQuery**, and test logs never reach Logstash (an autouse fixture). The case list is in [`tests/TEST_CASES.md`](tests/TEST_CASES.md); the test plan is [`docs/TESTS_PLAN.md`](docs/TESTS_PLAN.md).

```bash
pytest -q                                        # 672 passed, 1 skipped, 21 deselected (2026-11-22)
docker compose exec -w /opt/airflow/Vigil-MD/Data-Pipeline airflow-worker python -m pytest tests/dags -q   # 113 passed
pytest -m integration                            # real-GCS checks of the raw files (needs credentials)
```

- **DAG tests** (`tests/dags`) skip where Airflow is not installed, so run them in the worker. They use a temporary SQLite database and refuse to reset any other. (Before 2026-10-27, `tests/dags/conftest.py` could reset the real Airflow database when run inside a container: run history, pools and pause settings.)
- **Integration tests** are excluded by default (`pytest.ini`: `-m "not integration"`).
- **CI:** `.github/workflows/tests.yml` runs three jobs on GitHub Actions for every pull request and every push to `main`: `pytest` (this pipeline, Python 3.12), `chatbot-models` (the chatbot's tests and its model gate, `Model-Development/chatbot/`) and `website` (lint, type check, tests and build of `Web-App/frontend/`, Node 22). A newer push cancels the run it replaces. It has no GCP credentials: the integration tests are excluded, and the data-contract and DAG tests skip; the log lists each skip reason.
- The BigQuery SQL is checked by hand with free dry runs (see "Manual checks" in `tests/TEST_CASES.md`).

---

## Repository structure

```
Vigil-MD/
├── Data-Pipeline/                   # the data pipeline (run pytest, dvc and the scripts from here)
│   ├── dags/
│   │   ├── vigil_md_acquisition.py  # daily: FDA + GUDID → GCS, then starts vigil_md_load
│   │   ├── vigil_md_load.py         # triggered: GCS → RAW → STAGING → checks → PROD
│   │   ├── vigil_md_full_load.py    # manual: first load, backfill, rebuild
│   │   ├── vigil_checks.py          # shared: check rules, CHECKS_ENFORCE, pools, priorities
│   │   ├── vigil_helpers.py         # shared: run_script (live logs), alert_on_failure, mark_run_failed
│   │   ├── pull_samples_dag.py      # development: 200 sample records per source
│   │   └── .airflowignore           # vigil_checks.py and vigil_helpers.py are not DAGs
│   ├── scripts/
│   │   ├── acquisition/             # fetch_sources.py (incremental | full), gudid_release.py, gudid_convert.py, pull_samples.py, sample upload/load
│   │   ├── warehouse/               # schemas.py, create_tables.py, convert.py, common.py,
│   │   │                            #   unzip_to_ndjson.py, load_raw_to_bq.py, build_staging.py, merge_prod.py, sql/staging_*.sql,
│   │   │                            #   check_staging.py + check_config.py (anomaly checks)
│   │   ├── validation/              # expectations.py, statistics.py, run_validation.py (schema, GX, statistics)
│   │   ├── preprocessing/           # schema_map.py, flatten_to_parquet.py (sample pipeline)
│   │   ├── matching/                # exact_linking.py, blocking.py (sample pipeline)
│   │   ├── analysis/                # bias_slices.py, bias_mitigation.py
│   │   └── logger.py                # console + Logstash logger
│   ├── tests/                       # pytest (GCP mocked); tests/dags = DAG tests; TEST_CASES.md
│   ├── docs/                        # WAREHOUSE_PLAN.md (design + Runbook), TESTS_PLAN.md, BIAS_REPORT.md, issue.md
│   ├── reports/                     # committed results: statistics/ and validation/ baselines, bias/ mitigation results
│   ├── data/                        # DVC-tracked (not in git): raw/samples/, interim/
│   ├── logs/                        # Airflow task logs (not in git)
│   ├── dvc.yaml, dvc.lock           # DVC sample pipeline
│   ├── requirements.txt             # pinned direct dependencies
│   ├── pytest.ini
│   └── README.md                    # this file
├── .dvc/                            # DVC settings (remote); stays at the root
├── .github/workflows/tests.yml      # CI: pipeline, chatbot and website jobs
├── docker-compose.yaml              # Airflow (CeleryExecutor, Postgres, Redis); stays at the root
├── docker-compose.elk.yml           # Elasticsearch, Logstash, Kibana, Filebeat
├── elk/                             # Logstash pipeline and Filebeat config
├── .env.example                     # environment template (copy to .env at the root)
└── README.md                        # short overview
```

The compose files stay at the root: Docker Compose ties the project (and its volumes: the Airflow database, Elasticsearch) to the folder of the compose file.

### GCP resources

| Resource | Name | Used by |
|---|---|---|
| Project | `vigil-md-1792696816` | everything |
| GCS bucket | `vigil-md-raw-nd` | raw zips, NDJSON, manifests, DVC remote (`dvc-store/`) |
| BigQuery `vigil_md_raw` | `*_raw` tables (warehouse) and `*_sample` tables (samples) | RAW layer |
| BigQuery `vigil_md_staging` | `*_stg` tables | STAGING layer |
| BigQuery `vigil_md_prod` | `enforcement`, `recall`, `maude`, `gudid` | PROD (source of truth) |
| BigQuery `vigil_md_ops` | `load_log`, temporary `_tmp_*` tables | load bookkeeping |
| BigQuery `vigil_md_processed` | `*_flat`, `links_maude_gudid` | sample pipeline (legacy) |

---

## Everyday commands and troubleshooting

```bash
docker compose ps                          # service status
docker compose logs -f airflow-scheduler   # follow scheduler logs
docker compose logs airflow-dag-processor  # DAG import errors
docker compose exec airflow-scheduler airflow dags list-import-errors
docker compose stop                        # stop, keep containers and database
docker compose start                       # resume
```

Avoid `docker compose down -v`: it deletes the Airflow database (run history, pools).

| Problem | Fix |
|---|---|
| Port 8080 in use | Change the `8080:8080` mapping in `docker-compose.yaml` |
| Task fails writing to `data/` | Set `AIRFLOW_UID` in `.env` to your `id -u`, then `docker compose up -d` |
| DAG missing from the UI | `docker compose exec airflow-scheduler airflow dags list-import-errors`. New DAG files are picked up within a few minutes. |
| Warehouse tasks stay queued | Create both pools, `vigil_warehouse` and `vigil_upload` ([Quickstart](#quickstart) step 5) |
| `No module named 'great_expectations'` in `validate` | Set `_PIP_ADDITIONAL_REQUIREMENTS` in `.env` as in `.env.example`, then `docker compose up -d` |
| `No partition state for <source>. Run vigil_md_full_load first.` | Run the full load once for all sources |
| GCS or BigQuery calls fail with an auth error | Run `gcloud auth application-default login` on the host |
| A `validate` or `check` task failed | A data check found a problem (exit 3): read the task log for the FAIL lines, fix the data or the threshold, then clear the task |

### Running steps by hand

Every warehouse script has `--print-only`: it prints the plan and SQL and makes **no GCP call**. Run scripts inside the Airflow worker (it has the GCP libraries and credentials):

```bash
W="docker compose exec -w /opt/airflow/Vigil-MD/Data-Pipeline airflow-worker python"
$W scripts/warehouse/unzip_to_ndjson.py --bucket vigil-md-raw-nd --source maude --scope changed --ingest-date 2026-10-25 --print-only
$W scripts/warehouse/load_raw_to_bq.py  --project vigil-md-1792696816 --bucket vigil-md-raw-nd --source maude --scope changed --ingest-date 2026-10-25 --print-only
$W scripts/warehouse/build_staging.py   --project vigil-md-1792696816 --source maude --ingest-date 2026-10-25 --print-only
$W scripts/warehouse/merge_prod.py      --project vigil-md-1792696816 --source maude --ingest-date 2026-10-25 --print-only
$W scripts/warehouse/check_staging.py   --project vigil-md-1792696816 --source maude --ingest-date 2026-10-25 --print-only
```

- To load one day by hand, trigger `vigil_md_load` with `{"ingest_date": "YYYY-MM-DD"}`.
- To rebuild PROD for a source, trigger `vigil_md_full_load` with `{"sources": ["maude"], "rebuild_prod": true}` (`merge_prod.py --rebuild` refuses to run without `--yes-rebuild`).
- Full data pull to GCS without Airflow: `python scripts/acquisition/fetch_sources.py --bucket vigil-md-raw-nd --start-year 2016 --end-year 2026 --mode full` (`--dry-run` previews). The default `--mode incremental` raises until a full load has written the partition state.

---

## Known limitations and issues

- **MAUDE scope is 2016–2026 by design** (`START_YEAR` / `END_YEAR` in the DAGs). To extend it, change `END_YEAR` in `vigil_md_acquisition.py` and `vigil_md_full_load.py`.
- **Exact links and model links run daily.** `build_links` (enforcement ↔ recall) runs in the warehouse DAGs. The ML matching model is trained and published by CI (`Model-Development/matching/`); `vigil_md_load` starts `vigil_md_matching`, which applies it to the MAUDE rows that changed (`docs/MATCHING_RUNBOOK.md`; the first prod run is a backfill by hand).
- **The daily DAG runs only while the machine and Docker are running.** A missed run happens when Airflow next runs (`catchup=False` runs the most recent interval).
- **Sleep stops running tasks.** Closing the laptop pauses Docker, and Airflow then stops the running task. A retry continues with the files not yet loaded (`load_log`). For long loads, keep the charger connected and the lid open.
- Open issues are tracked in [`docs/issue.md`](docs/issue.md). Example: the parallel fetch tasks can overwrite `manifest_state.json` keys (#5).

---

## Changes

### 2026-11-21 — MAUDE re-exports: changed reports only, last-known UDI-DI

- **Only new or changed MAUDE reports are loaded.** A re-export that only moves and reorders reports loads nothing (2026-11-02 → 03: 0 of 196,449 reports in 2016q1); the 2026-11-17 export would have loaded 6.6–13.2% per quarter instead of all of it ([`docs/issue.md`](docs/issue.md) #4, #17).
- **Fingerprints created for all 249 files PROD holds** (2026-11-22, `bootstrap_fingerprints.py`; 21,499,882 reports, each file checked against its load-time content hash), so the next re-export already loads only changed reports.
- **PROD keeps the last-known UDI-DI.** The 2026-11-17 export blanked the UDI-DI of about 1.4M rows; they were restored from the 2026-11-03 staging partition (62.1% of MAUDE rows have one again) and marked with `udi_di_removed_at` (#18).

### 2026-11-17 to 2026-11-19 — MAUDE re-export, run state

- **Full MAUDE re-export loaded** (249 files). The text step's scan cap is now 50 GB (was 40): this export needs 44.5 GB, so `events_text_maude` had stopped. The daily query quota stopped `load_raw_maude` too ([`docs/issue.md`](docs/issue.md) #17).
- **A failed chain now fails the run** (`mark_run_failed`, #16). Before, the 2026-11-17 run showed "success" although MAUDE failed.

### 2026-11-10 — Exact links (enforcement ↔ recall)

- **New table** `vigil_md_prod.link_enforcement_recall` (40,447 links) and **view** `vigil_md_prod.links`: which enforcement action and recall product describe the same recall, by the FDA recall number. See [Exact links](#exact-links).
- **DAGs:** a `build_links` task after every source in `vigil_md_load` (only when enforcement or recall changed) and `vigil_md_full_load` (always). This brings linking, run so far only on the DVC samples (`scripts/matching/exact_linking.py`), into Airflow.

### 2026-11-07 — Daily summary tables

- **New tables** in `vigil_md_prod`: `device_catalog`, `entity_reports`, `entity_counts`, `entity_problems`, `entity_recalls`, `entity_catalog`, pre-computed per device, product code and manufacturer. See [Daily summary tables](#daily-summary-tables).
- **DAGs:** a `build_summaries` task after every source in `vigil_md_load` (only tables whose inputs changed) and `vigil_md_full_load` (all tables).

### 2026-11-07 — MAUDE narratives for Malfunction reports

- **`maude_text` now includes Malfunction reports** (team decision), so the chatbot can describe malfunctions without harm too: 24,397,943 texts from 20,897,284 reports on the 2026-11-03 export (before: 9,227,647 texts, Death and Injury only). `Other`, `No answer provided` and reports without an event type stay out.

### 2026-11-07 — MAUDE event tables

- **New tables** for the chatbot: `vigil_md_staging.maude_events_stg` (partitions expire after 14 days), `vigil_md_prod.maude_problems` (device and patient problem terms) and `vigil_md_prod.maude_text` (narrative text, filtered). See [MAUDE event tables](#maude-event-tables-problems-and-narrative-text).
- **DAGs:** three tasks at the end of the MAUDE chain in `vigil_md_load` and `vigil_md_full_load` (`events_staging`, `events_problems`, `events_text`).
- **DVC samples:** the `flatten` stage also writes `data/interim/maude_problems.parquet` and `maude_text.parquet`, with data contract tests.

### 2026-11-04 — Repository layout: `Data-Pipeline/`

- **Moved** `dags/`, `scripts/`, `tests/`, `docs/`, `reports/`, `data/`, `logs/`, `dvc.yaml`, `dvc.lock`, `pytest.ini`, `requirements.txt` and this README into `Data-Pipeline/` (course layout). File history is kept (renames).
- **Unchanged at the root:** `docker-compose.yaml`, `docker-compose.elk.yml`, `.dvc/`, `.github/`, `elk/`, `.env`, so the Compose project, the Airflow database and the Elasticsearch data stay as they are.
- **Updated paths:** the DAG folder and logs volume in `docker-compose.yaml`, Filebeat's logs path, `.gitignore`, CI (`working-directory: Data-Pipeline`). No Python code changed: paths are relative to each file.

### 2026-11-02 to 2026-11-04 — Fixes

- **Manufacturer names** ([`docs/issue.md`](docs/issue.md) #13): `manufacturer_name_norm` no longer cuts endings off real names ("Tesco" stays "tesco") and removes a legal suffix after punctuation ("Gentec(Shanghai)Corporation" → "gentec(shanghai)"). The STAGING and PROD rows were corrected.
- **Newest export only** (#15): with several exports waiting, only the newest version of each file is loaded. Before, both were loaded, and a data check failed falsely.
- **GUDID release** (#6, #7): picked by the newest date in the feed. A feed without a date now fails the run instead of downloading GUDID again every day.
- **Logs and alerts** (#8, #10, #14): task logs appear while a script runs; the alert e-mail names the failed task; the shared DAG helpers are in `dags/vigil_helpers.py`.
- **`log_summary`** (#9): counts only the newest export of each source.

### 2026-10-27 — Pipeline checks, scheduling, CI

- **Checks in the DAGs:** `validate` (schema, Great Expectations, statistics) and `check` (anomaly checks) between staging and the merge, in both warehouse DAGs. Exit code 3 fails the task without a retry. Enforced since 2026-10-27 (`CHECKS_ENFORCE = True`).
- **Statistics for every load:** saved by the `validate` task; empty partitions and cost limits no longer fail it.
- **Scheduling:** new pool `vigil_upload` for unzip; `validate` and `check` in `default_pool`; per-source priorities with `weight_rule="upstream"`. Small sources are ready in minutes instead of at the end of a run.
- **Bias mitigation:** `bias_mitigation.py` (reweighting, held-out check, Fairlearn); `docs/BIAS_REPORT.md` section 6.
- **CI** on GitHub Actions; **all direct dependencies pinned** in `requirements.txt`.
- **Fixed:** the DAG tests could reset the real Airflow database; the full load and the acquisition `trigger_load` failed for runs without a logical date (CLI runs); the setup commands used one machine's container names (they now use the Compose service names).

### 2026-10-26 — Bias slice analysis of PROD

- **New `scripts/analysis/bias_slices.py`:** UDI availability, primary-DI match rate, end-to-end link coverage and field completeness by PROD-column slices; read-only SELECTs on `vigil_md_prod`, with a dry-run cost guard and `maximum_bytes_billed`.
- **Results:** CSVs and `summary.json` in `data/interim/bias/` (git-ignored); report in [`docs/BIAS_REPORT.md`](docs/BIAS_REPORT.md). 37 mocked tests.

### 2026-10-25 — GCS → BigQuery warehouse (RAW → STAGING → PROD)

- **New BigQuery layers:** `vigil_md_raw.*_raw`, `vigil_md_staging.*_stg`, `vigil_md_prod.*`, `vigil_md_ops.load_log` (`scripts/warehouse/`).
- **Incremental fetch:** `fetch_sources.py --mode incremental` (default) with per-partition fingerprint and SHA-256 checks, pending manifests, and a server-side copy for unchanged files.
- **GUDID:** the XML release is converted to NDJSON during the fetch, with part and record counts checked against the XML header.
- **Gzip NDJSON** in the unzip step: GUDID's conversion went from 4 h 53 min to 12 min 34 s.
- **DAGs:** acquisition fetches only changed sources and starts the new `vigil_md_load`; new manual `vigil_md_full_load`.
- **Tests:** 238 new mocked tests, shared in-memory GCS / HTTP fakes, and a Logstash guard.
- **Fixed:** a failed conversion could leave a partial NDJSON file in GCS (`docs/issue.md` #12); the GUDID MERGE bounds query used an untyped NULL.

---

## Roadmap

- [x] Sample data pull, preprocessing and normalization (all 4 sources)
- [x] Exact linking on the samples (108 MAUDE–GUDID links)
- [x] Full bulk download (2016–2026) and incremental RAW → STAGING → PROD warehouse
- [x] Airflow DAGs with Docker; ELK logging; DVC sample pipeline
- [x] Schema validation, statistics and anomaly checks in the pipeline, with alerts
- [x] Flow optimization (gzip NDJSON; pools and priorities from Gantt charts)
- [x] Bias slice analysis and mitigation (`docs/BIAS_REPORT.md`)
- [x] Tests in CI; pinned dependencies
- [ ] Exact linking on the PROD tables as a DAG task
- [ ] Candidate generation (blocking) and ML matching on the full data
- [ ] Unified BigQuery database with provenance
- [ ] Chat interface for recall history search

---

## Disclaimer

Vigil MD is a course project for research and educational purposes. It is not a medical tool. FDA data from openFDA is unvalidated, and adverse event reports alone do not establish that a device caused an outcome. Always consult a clinician and the official FDA source for decisions about medical devices.
