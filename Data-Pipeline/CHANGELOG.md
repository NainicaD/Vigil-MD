# Data pipeline changelog

Changes to the data pipeline, newest first. Issue numbers (#) refer to [`docs/issue.md`](docs/issue.md). Open issues and pending work for the whole project are in [`../ISSUES.md`](../ISSUES.md).

## 2026-12-04 — An unreachable GUDID feed no longer blocks the daily run

- **`check_manifest`** treats GUDID as unchanged for a run when NLM's feed cannot be reached, and still fetches the changed openFDA sources (#19). On 2026-12-04 a new recall export waited because NLM timed out.

## 2026-12-03 — Retraining triggers: fresh features, one shared cooldown

- **The retraining loop ran end to end live** (on `vigil_md_dev`, test package): the weekly check started a retraining, `model-training` rebuilt the features from PROD, passed the gate and published `matching-same-device-test` v0.0.1, and `sync_bundle` downloaded it with its `champion_metrics.json`. The retrained `model.json` and `tfidf.pkl` are byte-identical to v1.1.3.
- **The bundle e-mail names the package**: "Matching model matching-same-device v1.1.3 now in use", with "TEST: " in front for any other package.

- **A retraining started by the matching DAGs rebuilds the features from current PROD** (`refresh_data=true` in `dispatch_body`); before, it reused the cached features and ended as "no change". The labels stay `label_set_v2`.
- **The data-drift trigger** (`matching-monitoring.yml`) **now respects the same 7-day cooldown** as the DAGs and e-mails the team the drift and the decision (`ci/drift_email.py`).
- **The model gate compares with the newest published model** (T2): `s11` puts `champion_metrics.json` in every bundle and CI gates against the newest version's file (`ci/gate.py --champion-from-registry`); before, the committed v1.1.0 numbers were never updated. **`sync_bundle` downloads every file `manifest.json` lists** (`bundle_files`), so a bundle with the new file is not rejected as damaged.
- **Score-drift baseline for v1.1.3** (`reports/score_baseline.json`, from the 2026-12-01 full prod run). Since the switch to v1.1.3, `check_drift` had skipped `score_psi` (baseline from v1.1.0); the score histogram is identical, because v1.1.3 has v1.1.0's model files.

## 2026-12-02 — Matching-model links on PROD, with possible matches

- **One model link per reported device and site device** (`load_model_links.py`): a reported device whose matches fall under two or more site devices is a *possible match* on each of them and is counted apart, never in a device's totals (PR #77).
- **New summary table** `vigil_md_prod.entity_possible_reports` and column `entity_counts.possible_reports`; `vigil_md_prod` now builds the summaries with model links.

## 2026-12-01 — MAUDE update checks

- **Checks on a batch of updates compare it with the PROD rows it replaces** (`compare_with_prod`, `values_lost`), instead of with a whole-table null-rate baseline, which failed on 150,069 legitimate updates (PR #76).

## 2026-11-21 — MAUDE re-exports: changed reports only, last-known UDI-DI

- **Only new or changed MAUDE reports are loaded.** A re-export that only moves and reorders reports loads nothing (2026-11-02 → 03: 0 of 196,449 reports in 2016q1); the 2026-11-17 export would have loaded 6.6–13.2% per quarter instead of all of it ([`docs/issue.md`](docs/issue.md) #4, #17).
- **Fingerprints created for all 249 files PROD holds** (2026-11-22, `bootstrap_fingerprints.py`; 21,499,882 reports, each file checked against its load-time content hash), so the next re-export already loads only changed reports.
- **PROD keeps the last-known UDI-DI.** The 2026-11-17 export blanked the UDI-DI of about 1.4M rows; they were restored from the 2026-11-03 staging partition (62.1% of MAUDE rows have one again) and marked with `udi_di_removed_at` (#18).

## 2026-11-17 to 2026-11-19 — MAUDE re-export, run state

- **Full MAUDE re-export loaded** (249 files). The text step's scan cap is now 50 GB (was 40): this export needs 44.5 GB, so `events_text_maude` had stopped. The daily query quota stopped `load_raw_maude` too ([`docs/issue.md`](docs/issue.md) #17).
- **A failed chain now fails the run** (`mark_run_failed`, #16). Before, the 2026-11-17 run showed "success" although MAUDE failed.

## 2026-11-10 — Exact links (enforcement ↔ recall)

- **New table** `vigil_md_prod.link_enforcement_recall` (40,447 links) and **view** `vigil_md_prod.links`: which enforcement action and recall product describe the same recall, by the FDA recall number. See [Exact links](README.md#exact-links).
- **DAGs:** a `build_links` task after every source in `vigil_md_load` (only when enforcement or recall changed) and `vigil_md_full_load` (always). This brings linking, run so far only on the DVC samples (`scripts/matching/exact_linking.py`), into Airflow.

## 2026-11-07 — Daily summary tables

- **New tables** in `vigil_md_prod`: `device_catalog`, `entity_reports`, `entity_counts`, `entity_problems`, `entity_recalls`, `entity_catalog`, pre-computed per device, product code and manufacturer. See [Daily summary tables](README.md#daily-summary-tables).
- **DAGs:** a `build_summaries` task after every source in `vigil_md_load` (only tables whose inputs changed) and `vigil_md_full_load` (all tables).

## 2026-11-07 — MAUDE narratives for Malfunction reports

- **`maude_text` now includes Malfunction reports** (team decision), so the chatbot can describe malfunctions without harm too: 24,397,943 texts from 20,897,284 reports on the 2026-11-03 export (before: 9,227,647 texts, Death and Injury only). `Other`, `No answer provided` and reports without an event type stay out.

## 2026-11-07 — MAUDE event tables

- **New tables** for the chatbot: `vigil_md_staging.maude_events_stg` (partitions expire after 14 days), `vigil_md_prod.maude_problems` (device and patient problem terms) and `vigil_md_prod.maude_text` (narrative text, filtered). See [MAUDE event tables](README.md#maude-event-tables-problems-and-narrative-text).
- **DAGs:** three tasks at the end of the MAUDE chain in `vigil_md_load` and `vigil_md_full_load` (`events_staging`, `events_problems`, `events_text`).
- **DVC samples:** the `flatten` stage also writes `data/interim/maude_problems.parquet` and `maude_text.parquet`, with data contract tests.

## 2026-11-04 — Repository layout: `Data-Pipeline/`

- **Moved** `dags/`, `scripts/`, `tests/`, `docs/`, `reports/`, `data/`, `logs/`, `dvc.yaml`, `dvc.lock`, `pytest.ini`, `requirements.txt` and this README into `Data-Pipeline/` (course layout). File history is kept (renames).
- **Unchanged at the root:** `docker-compose.yaml`, `docker-compose.elk.yml`, `.dvc/`, `.github/`, `elk/`, `.env`, so the Compose project, the Airflow database and the Elasticsearch data stay as they are.
- **Updated paths:** the DAG folder and logs volume in `docker-compose.yaml`, Filebeat's logs path, `.gitignore`, CI (`working-directory: Data-Pipeline`). No Python code changed: paths are relative to each file.

## 2026-11-02 to 2026-11-04 — Fixes

- **Manufacturer names** ([`docs/issue.md`](docs/issue.md) #13): `manufacturer_name_norm` no longer cuts endings off real names ("Tesco" stays "tesco") and removes a legal suffix after punctuation ("Gentec(Shanghai)Corporation" → "gentec(shanghai)"). The STAGING and PROD rows were corrected.
- **Newest export only** (#15): with several exports waiting, only the newest version of each file is loaded. Before, both were loaded, and a data check failed falsely.
- **GUDID release** (#6, #7): picked by the newest date in the feed. A feed without a date now fails the run instead of downloading GUDID again every day.
- **Logs and alerts** (#8, #10, #14): task logs appear while a script runs; the alert e-mail names the failed task; the shared DAG helpers are in `dags/vigil_helpers.py`.
- **`log_summary`** (#9): counts only the newest export of each source.

## 2026-10-27 — Pipeline checks, scheduling, CI

- **Checks in the DAGs:** `validate` (schema, Great Expectations, statistics) and `check` (anomaly checks) between staging and the merge, in both warehouse DAGs. Exit code 3 fails the task without a retry. Enforced since 2026-10-27 (`CHECKS_ENFORCE = True`).
- **Statistics for every load:** saved by the `validate` task; empty partitions and cost limits no longer fail it.
- **Scheduling:** new pool `vigil_upload` for unzip; `validate` and `check` in `default_pool`; per-source priorities with `weight_rule="upstream"`. Small sources are ready in minutes instead of at the end of a run.
- **Bias mitigation:** `bias_mitigation.py` (reweighting, held-out check, Fairlearn); `docs/BIAS_REPORT.md` section 6.
- **CI** on GitHub Actions; **all direct dependencies pinned** in `requirements.txt`.
- **Fixed:** the DAG tests could reset the real Airflow database; the full load and the acquisition `trigger_load` failed for runs without a logical date (CLI runs); the setup commands used one machine's container names (they now use the Compose service names).

## 2026-10-26 — Bias slice analysis of PROD

- **New `scripts/analysis/bias_slices.py`:** UDI availability, primary-DI match rate, end-to-end link coverage and field completeness by PROD-column slices; read-only SELECTs on `vigil_md_prod`, with a dry-run cost guard and `maximum_bytes_billed`.
- **Results:** CSVs and `summary.json` in `data/interim/bias/` (git-ignored); report in [`docs/BIAS_REPORT.md`](docs/BIAS_REPORT.md). 37 mocked tests.

## 2026-10-25 — GCS → BigQuery warehouse (RAW → STAGING → PROD)

- **New BigQuery layers:** `vigil_md_raw.*_raw`, `vigil_md_staging.*_stg`, `vigil_md_prod.*`, `vigil_md_ops.load_log` (`scripts/warehouse/`).
- **Incremental fetch:** `fetch_sources.py --mode incremental` (default) with per-partition fingerprint and SHA-256 checks, pending manifests, and a server-side copy for unchanged files.
- **GUDID:** the XML release is converted to NDJSON during the fetch, with part and record counts checked against the XML header.
- **Gzip NDJSON** in the unzip step: GUDID's conversion went from 4 h 53 min to 12 min 34 s.
- **DAGs:** acquisition fetches only changed sources and starts the new `vigil_md_load`; new manual `vigil_md_full_load`.
- **Tests:** 238 new mocked tests, shared in-memory GCS / HTTP fakes, and a Logstash guard.
- **Fixed:** a failed conversion could leave a partial NDJSON file in GCS (`docs/issue.md` #12); the GUDID MERGE bounds query used an untyped NULL.
