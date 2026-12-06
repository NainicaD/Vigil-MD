# Matching model on prod: runbook

This runbook is for the person who runs the matching pipeline on `vigil_md_prod` on their own laptop.
The pipeline links MAUDE reports that have no usable UDI to GUDID devices. The chatbot and the website then count these reports for the device, and say that the matching model linked them.

## What runs

| DAG | When | What it does |
|---|---|---|
| `vigil_md_load` | after each daily acquisition | loads the FDA data, then starts `vigil_md_matching` (task `trigger_matching`) |
| `vigil_md_matching` | started by `vigil_md_load`, or by hand | `sync_bundle` (section 3) → `candidates` → `score` → `load_links` → `build_summaries` on `vigil_md_prod` (summaries include model links for the switched-on datasets, section 7b); `check_drift` after `score` (section 8b) |
| `vigil_md_matching_check` | every Monday 07:00 UTC | `sync_bundle`, then the UDI agreement check: precision and recall on MAUDE rows whose device is known from their UDI; then `decide_retrain` (section 8b) |

A daily run scores only the MAUDE rows that changed since the last load. The first run on prod scores every row (the backfill, step 7).

## 1. Laptop

- Memory for Docker: 12 GB on the machine that runs the DAGs (the backfill, step 7, needs it); 8 GB
  is enough for a machine whose DAGs stay paused (section 5).
  - Windows (WSL): in `C:\Users\<you>\.wslconfig`:
    ```
    [wsl2]
    memory=12GB
    ```
    Then run `wsl --shutdown` in Windows, and start Docker Desktop again.
  - macOS: Docker Desktop → Settings → Resources → Memory.
  - Linux (Docker Engine): containers use the machine's memory; no setting.
- Disk: 20 GB free (the backfill writes about 5 GB in `Data-Pipeline/logs/matching/`).

## 2. Code and credentials

```bash
git clone https://github.com/NainicaD/Vigil-MD.git && cd Vigil-MD
cp .env.example .env
gcloud auth application-default login      # BigQuery and the BigQuery Storage Read API
```

Stay on `main`. In `.env`, set these values (see the comments in `.env.example`):
- `AIRFLOW_UID`: on Linux the output of `id -u` (so the containers can write to the repository); macOS can keep the default.
- `_PIP_ADDITIONAL_REQUIREMENTS`: keep the line from `.env.example`. It includes `xgboost` and `scikit-learn`.
- `VIGIL_LOGSTASH_HOST=host.docker.internal`
- `KIBANA_ENCRYPTION_KEY=` the output of `openssl rand -hex 32`. Keep this value: a new key makes the alert rules unreadable. Only needed with ELK (step 4).

Optional: the SMTP lines (e-mails) and `VIGIL_GITHUB_TOKEN` (retraining trigger, section 8b). Without them those are skipped with a warning, so a machine that only tests the setup needs no secrets.

## 3. The model bundle

Nothing to download by hand. The first task of both matching DAGs, `sync_bundle`, asks Artifact Registry (repository `vigil-md-models`, package `matching-same-device`) for the newest published model and uses it:

- Which version: the newest one, unless the versions just before it have the same `model.json` and `tfidf.pkl` (sha256 in `manifest.json`), cutoff and IE gate (`meta.json`); then the oldest of those. v1.1.1 and v1.1.2 are copies of v1.1.0 (published on 2026-11-13, before `ci/publish.py` refused copies), so they were never taken. Since 2026-11-30 the newest version is v1.1.3 (the same model files as v1.1.0, with the IE gate `e6_e3b_c1_m1` in its `meta.json`), and the DAGs use it. Taking a copy would change the links' model label and make the next run score every row again for nothing. Only the small `manifest.json` and `meta.json` of each version are read to compare (about 2 KB each).
- On disk already (`Model-Development/matching/models/matching-same-device-<version>`): it checks each file against `manifest.json` (sha256) and uses it.
- Not on disk: it downloads the files (about 7 MB) into a temporary folder of this run only, checks them, and only then renames the folder. A half-finished download is never used. If the other matching DAG finished the same download first, its folder is checked and used.
- Artifact Registry cannot be used (no network, no login, no permission): it uses the intact bundle already on disk chosen by the same rule, and e-mails "[Vigil-MD] Matching model registry not reachable; vX.Y.Z on disk used" with the error. With none on disk, the task fails.
- A file whose sha256 differs from `manifest.json`: the task fails. That bundle is never used.

Only bundles that passed the model gate are published, so the newest version is an approved one. The run that downloads a version sends the e-mail "[Vigil-MD] Matching model matching-same-device vX.Y.Z now in use" (with "TEST: " in front for any other package) (`VIGIL_ALERT_EMAIL_TO`). Git ignores the `models/` folder. `tfidf.pkl` is a pickle file: use only bundles from this registry.

The containers reach Artifact Registry with the mounted gcloud login (`gcloud auth application-default login`, step 2). Your account needs Artifact Registry Reader on `vigil-md-models`. The Airflow image has no gcloud CLI; `sync_bundle` calls the REST API.

A new model means:
- The next `vigil_md_matching` run scores every row again (the model label changed, section 8): as long as the backfill and with the same BigQuery caps (section 7: about 2 to 2.5 h on prod; candidate query 2.85 GB, sibling-key query capped at 10 GB, `load_links` capped at 5 GB).
- The drift check skips `score_psi` until the baseline is replaced for the new version (section 8, "Drift").
- CI publishes a new version on a push to `main` only when the push changed a training input (`Model-Development/matching/ci/training_changed.py`), and never a copy of the newest version. The first such push was the merge of `model-dev/batch-scorer` (PR #66), which made the IE gate `e6_e3b_c1_m1` the default: CI published v1.1.3 with M1 in its `meta.json` on 2026-11-30, and the drift baseline was replaced for it on 2026-12-03. Still to do: remove `MATCHING_IE_GATE` (below).

**Rollback, or a fixed version.**
- For all runs, scheduled ones too: set the Airflow Variable `vigil_md_matching_bundle` to a folder, relative to `Data-Pipeline/`. Both DAGs use it and ask the registry nothing until the Variable is deleted. A missing or damaged folder fails the task.
  ```bash
  docker compose exec airflow-scheduler airflow variables set vigil_md_matching_bundle ../Model-Development/matching/models/matching-same-device-v1.1.0
  docker compose exec airflow-scheduler airflow variables delete vigil_md_matching_bundle
  ```
  The Variable lives in the Airflow database of that machine only.
- For one run: the DAG param `bundle`, a folder relative to `Data-Pipeline/`. It wins over the Variable. Empty (the default) = the Variable, else the newest published model.

**Test.** The test package `matching-same-device-test` holds v0.0.1 from the live retraining test of 2026-12-03 (section 8b); a new test can use it, or publish the next version with `retrain_semver` `auto`. Then trigger a matching DAG on dev with conf `{"dataset": "vigil_md_dev", "bundle_package": "matching-same-device-test"}`: it downloads that version and e-mails "now in use"; a second run finds it on disk. A test never changes the bundle prod uses. Afterwards delete the test version (it writes to the registry, so agree it with the team first):
```bash
gcloud artifacts versions delete v0.0.1 --package matching-same-device-test \
  --repository vigil-md-models --location us-central1 --project vigil-md-1792696816
```

The DAGs apply the IE gate `e6_e3b_c1_m1` on top of the bundle (param `ie_gate`). This gate removes a known error: links to another size of the same product family when the report has no model number (`Model-Development/matching/docs/EXPERIMENTS.md`, row M1). When a bundle that names this gate in its `meta.json` is released, remove `MATCHING_IE_GATE` in `Data-Pipeline/dags/vigil_checks.py`.

## 4. Start the containers

```bash
docker compose up -d                                   # Airflow (airflow-init also creates the pools)
docker compose -f docker-compose.elk.yml up -d         # Elasticsearch, Logstash, Kibana, Filebeat, Metricbeat
python3 elk/kibana/setup_kibana.py                     # data views, dashboard, alert rules
```

Check:
```bash
docker compose exec airflow-worker airflow pools list                  # vigil_warehouse and vigil_upload
docker compose exec airflow-worker airflow dags list-import-errors     # "No data found"
```

## 5. Unpause the DAGs

**Run the DAGs on one laptop only.** The daily runs are on Nainica's laptop. On every other laptop, keep all DAGs paused: two laptops would write the same prod tables (`match_candidates_vigil_md_prod`, `link_maude_gudid_model`) and pay for every run twice.

New DAGs start paused, `vigil_md_matching_check` too (since 2026-12-06; before, it started unpaused). On the laptop that runs them, unpause them once, in the Airflow UI (http://localhost:8080), or:
```bash
docker compose exec airflow-worker airflow dags unpause vigil_md_matching
docker compose exec airflow-worker airflow dags unpause vigil_md_matching_check
```
`vigil_md_matching_check` then runs every Monday 07:00 UTC.
`vigil_md_acquisition` and `vigil_md_load` start the daily runs. They have their own setup (`Data-Pipeline/README.md`).

On a laptop that must not run them, check that all DAGs are paused (`dags list`, column `is_paused`). `airflow dags pause` prints the state it found before the change (`False`), not a failure; check with `dags list` again:
```bash
docker compose exec airflow-worker airflow dags list
docker compose exec airflow-worker airflow dags pause vigil_md_matching_check
```

## 6. Optional: price the first run (free)

```bash
python3 Model-Development/matching/scripts/s13_build_candidates.py \
  --project vigil-md-1792696816 --dataset vigil_md_prod --full --estimate-only
```
Expected: about 2.9 GB for the candidate query.

## 7. First run: the backfill

```bash
docker compose exec airflow-worker airflow dags trigger vigil_md_matching \
  --conf '{"dataset": "vigil_md_prod", "full": true, "workers": 2}'
```

Estimates (the dev run, scaled to prod):

| | Estimate |
|---|---|
| Candidate pairs | about 37 million |
| `candidates` (BigQuery + download) | 10 to 30 min; candidate query 2.85 GB (dry run, 2026-11-23), plus the sibling-key query (cannot be priced before the candidate table exists; capped by `--max-gb 10`) |
| `score` with 2 workers | about 1.5 to 2 h |
| Memory | about 1.5 GB per worker (one chunk each) |
| `load_links` | capped at 5 GB (`load_model_links.py --max-gb`) |
| `build_summaries` | on prod the report tables, about 12.5 GB (section 7b) |

If `score` stops (crash, restart), Airflow retries it 2 times. Each retry continues from the last saved chunk. The task log shows `resumed from checkpoint`.

## 7b. Showing model links on the live site (the switch)

The summary tables include model links only for the datasets in `MODEL_LINK_SUMMARY_DATASETS` (`Data-Pipeline/dags/vigil_checks.py`): `vigil_md_dev` and, since 2026-12-02, `vigil_md_prod`. A dataset is added only once the chatbot that labels model links is deployed for it: older chatbot code says "N reports linked by UDI" for every report of a device, which would be false with model links in the summaries. The live chatbot labels them since revision 00028 (2026-12-01).

**Confident links and possible matches.** s12 writes every MATCH pair, and one reported device (a MAUDE device row, `left_id`) can match several GUDID records. A device on the website is a group of GUDID records with the same company and brand (`device_catalog`). `load_model_links.py` keeps the best link per reported device **and site device**, so:

- all of a reported device's matches fall under one device → one link, a **confident** link: `entity_reports.link_method = 'model'`, in the device's total and in `entity_counts.model_reports`;
- its matches fall under two or more devices → one link per device, a **possible match** on each: `entity_possible_reports` (with `other_device_ids`) and `entity_counts.possible_reports`. Never in a total, so a report is never counted on two devices. The device page note ends with "Possible matches: N more reports may be about this device, but their details also match PENTAX (HOYA CORPORATION) or 2 other devices. They are not counted above." (up to three devices by name, from the search index); the chatbot answer has a "Possible matches" line with the same meaning.

Why: on the prod check of 2026-11-24 the slice "2 or more model groups" had precision 0.690 against 0.941 overall, and the choice between near-equal matches was close to arbitrary. Matches that differ only in model number under one brand land on the same device page either way, so only matches across devices are kept apart. Possible matches are a separate table, not a new `link_method`, so code that reads `entity_reports` (narratives, exports, the weekly digest) never counts them, whatever was deployed first.

**Rollout on prod (2026-12-02; each cloud step needs Nainica's OK).** Order matters: the load table holds the 2026-12-01 full re-score's MATCH pairs (5,938,247) only until the next matching run replaces it.

1. Merge the pull request. `chatbot-publish.yml` deploys the chatbot that shows possible matches; check that the run on `main` succeeded. A device whose only reports for a year are possible matches gets an `entity_counts` row with 0 `reports`; older chatbot code would show that year with 0, so the summaries are rebuilt only after this deploy.
2. Count the possible matches (read-only, about 0.26 GB):
   ```bash
   python scripts/warehouse/load_model_links.py --project vigil-md-1792696816 --dataset vigil_md_prod --count-possible --print-only
   python scripts/warehouse/load_model_links.py --project vigil-md-1792696816 --dataset vigil_md_prod --count-possible
   ```
3. Rebuild the prod links from the load table with the new rule (one transaction; the insert reads about 0.7 GB, the delete and the duplicate check read the link table too, so about 2 GB in all, capped by `--max-gb`, default 5; before any matching run):
   ```bash
   python scripts/warehouse/load_model_links.py --project vigil-md-1792696816 --dataset vigil_md_prod --reuse-load-table --print-only
   python scripts/warehouse/load_model_links.py --project vigil-md-1792696816 --dataset vigil_md_prod --reuse-load-table
   ```
   The printed line gives links and reported devices: links minus reported devices is the number of extra links of possible matches.
4. Pull `main` in the Airflow folder, then rebuild the summaries. The pending daily run does it: clearing its failed MAUDE task with Downstream runs `build_summaries --if-changed --model-links`, and the newer link table rebuilds `entity_reports`, `entity_possible_reports`, `entity_counts`, `entity_problems` and `entity_catalog` (about 12.5 GB; price it first with `build_summaries.py --project vigil-md-1792696816 --model-links --estimate-only`). By hand instead: `build_summaries.py --project vigil-md-1792696816 --model-links`.
5. Rebuild the chatbot's search index and redeploy, so search counts match the device pages.
6. Check a device with model links and one with possible matches on the website and in the chatbot.

Without `device_catalog` (a dataset whose summaries were never built) `load_model_links.py` keeps one link per reported device, as before, and warns.

**Limits.** The weekly UDI check (`s14`) picks one link per reported device and measures model groups, not site devices: its precision is from before the split into confident links and possible matches. The website names up to three of the other devices; links to their pages and a list of the possible-match reports (`entity_possible_reports`) are still to be built.

To check the wording on dev first: `build_summaries.py --project vigil-md-1792696816 --dataset vigil_md_dev --model-links`, then ask the chatbot (on `vigil_md_dev`) about a device with model links.

## 8. Daily runs

After the backfill, `vigil_md_load` starts `vigil_md_matching` after each load. Each run scores only the MAUDE rows that changed. With no changed rows, `candidates` is skipped and the run ends.

A new bundle or gate makes the next run score every row again automatically: `load_model_links.py` writes the table label `model_version`, and `s13` compares it.

**Drift.** Each run compares its score distribution with the reference `Model-Development/matching/reports/score_baseline.json` (the `report.json` of v1.1.3's first full prod run, 2026-12-01; `MATCHING_BASELINE` in `vigil_checks.py`) and records `score_psi` (Kibana alert above 0.2). `s12` skips it, with `score_psi_skipped` saying why, for a run of fewer than 1,000 pairs (chance alone moves the PSI of small runs) or for a run of another bundle or gate. Without the file, runs score as before, without `score_psi`. After a new bundle's first full run, replace the file with that run's `report.json`.

**Slices of the weekly check.** `s14` also reports precision and model recall (with 95% Wilson intervals) per slice: model number in the report or not, one or several matched model groups, top-10 manufacturers or not, each manufacturer and product code with at least 200 links, the link's match kind, the number of candidates, and the event type (Death, Injury, Malfunction; read by the weekly check's query only, about 0.24 GB more per check, 3.09 instead of 2.85 GB; the daily query is unchanged). A slice with at least 200 links whose whole interval is under 0.95 is a warning, under 0.90 an alert: `slice_flags` in `check_report.json`, `n_slice_warn` / `n_slice_alert` in the ELK record `matching_udi_agreement`, one record `matching_udi_slice` per slice (its level in `slice_level`), and two Kibana rules (rerun `elk/kibana/setup_kibana.py`). Slices do not start retraining. On the prod check of 2026-11-24 (overall 0.941): 7 alerts, among them devices matched to two or more model groups (0.690, 10,630 links), Dexcom (0.755, 13,546 links) and product code QBJ (0.784); 13 warnings, several only because the overall precision is itself under 0.95. Both models' numbers in one file: `reports/models/MODEL_METRICS.md` (`scripts/analysis/model_metrics_report.py`).

## 8b. Automatic retraining

Two tasks decide whether the model is retrained:
- `decide_retrain`, at the end of the weekly check: UDI precision below 0.90 (param `retrain_precision`).
- `check_drift`, after `score` in each matching run: `score_psi` above 0.2. Runs with fewer than 1,000 pairs, or without a baseline, never trigger.

The levels are the same as the Kibana alerts. When one is crossed, the task starts the GitHub workflow `model-training.yml` on the branch `retrain_ref` (default `main`), with inputs `reason`, `publish=true`, `refresh_data=true`, `package` (param `retrain_package`, default `matching-same-device`) and `semver` (param `retrain_semver`, default `auto`). A triggered run rebuilds the features from current prod (about 0.62 GiB of BigQuery); the labels stay `label_set_v2` (rebuilding labels needs a human review and is not automated). The workflow retrains, runs the model gate and publishes a new bundle only if the gate passes. The task sends a "Retraining started" e-mail (`VIGIL_ALERT_EMAIL_TO`) and the ELK record `matching_retrain_triggered` (dashboard panel "Retraining decisions").

At most one retraining is started per 7 days: if a manual (`workflow_dispatch`) run of `model-training.yml` started in the last 7 days, by the DAGs or by hand, the task records `outcome: cooldown` and starts nothing. These two tasks have no retry, because a retry could start the workflow twice.

Setup, once: create a fine-grained GitHub token (GitHub → Settings → Developer settings → Fine-grained tokens) for this repository only, with the permission "Actions: read and write". Put it in `.env` as `VIGIL_GITHUB_TOKEN` and recreate the containers (`docker compose up -d`). Without the token everything runs as before, and a needed retrain fails its task, so the failure e-mail goes out.

Test or demo (on `vigil_md_dev`, without a real drop): run `vigil_md_matching_check` once with conf `{"dataset": "vigil_md_dev", "retrain_precision": 1.0, "retrain_ref": "main", "retrain_package": "matching-same-device-test", "retrain_semver": "auto"}`, for example with `airflow dags test` in the worker, which leaves the DAG paused (unpausing it would also start the missed scheduled run on prod). `retrain_precision` 1.0 makes any precision below perfect start a retraining (dev measured 0.992 on 2026-12-03). The test package keeps a test from becoming a real release; `auto` gives the next test version (`0.0.1` only for an empty package). The 7-day cooldown counts this run too. Then `airflow tasks test vigil_md_matching sync_bundle -t '{"bundle_package": "matching-same-device-test"}'` downloads the test bundle without changing the one prod uses. This whole loop ran live on 2026-12-03: retraining started, model-training published `matching-same-device-test` v0.0.1 (byte-identical to v1.1.3), and `sync_bundle` downloaded it.

## 9. Where to look

| What | Where |
|---|---|
| Task state, task logs | Airflow, http://localhost:8080 |
| Run numbers, chunks, failures, drift, containers, alerts | Kibana dashboard "Vigil MD matching", http://localhost:5601 |
| Run files (candidates, links, report, checkpoints) | `Data-Pipeline/logs/matching/<run_id>/` |
| The links | BigQuery `vigil_md_prod.link_maude_gudid_model`, view `vigil_md_prod.links` |
| The chatbot counts | `vigil_md_prod.entity_reports` (`link_method`), `entity_counts` (`model_reports`, `possible_reports`), `entity_possible_reports` |

## 10. Problems

| Symptom | Cause | Fix |
|---|---|---|
| A task stays "scheduled" | a pool is missing, or the DAG is paused | step 4 check; unpause the DAG |
| No records in Kibana | `VIGIL_LOGSTASH_HOST` is not set, or ELK is stopped | step 2, step 4 |
| `score` is killed (exit 137) | not enough memory | `workers=1`, or more WSL memory (step 1) |
| "checkpoints of other input" | the run folder has parts from another candidate file, batch, bundle or gate | delete `Data-Pipeline/logs/matching/<run_id>/parts` |
| `sync_bundle` failed: "could not be used ... and no intact ... bundle is on disk" | no network, no login or no permission on a laptop without a bundle | `gcloud auth application-default login` (step 2), Artifact Registry Reader on `vigil-md-models`, check the network, run again |
| E-mail "registry not reachable; vX.Y.Z on disk used" | the same, on a laptop with a bundle: the run went on with it | as above; a newer model is not taken until it works |
| `sync_bundle` failed: "Airflow Variable vigil_md_matching_bundle names ..." | the pinned folder is missing or damaged | fix the folder, or delete the Variable (section 3) |
| `sync_bundle` failed: "damaged, not used" | a file differs from `manifest.json` | delete that folder in `Model-Development/matching/models/` and run again; if it fails again, tell the model owner |
| UDI precision warning | precision 0.90 to 0.95 in the weekly check | prod was 0.941 on 2026-11-24 (one link per device, gate M1): UDI vs model-number disagreements (mostly Dexcom) and missed candidates. Watch the trend |
| Slice warning or alert | a slice of the weekly check is clearly under 0.95 / 0.90 | `slice_flags` in the run's `check_report.json`; compare with the last check. Known on 2026-11-24: multi-match devices, Dexcom, product codes PQF and QBJ (`reports/models/MODEL_METRICS.md`) |
| UDI precision alert | precision below 0.90 in the weekly check | something changed: compare with the last check report; see EXPERIMENTS.md M1 and the gate param `ie_gate`. `decide_retrain` starts retraining (section 8b) |
| `decide_retrain` or `check_drift` failed: "VIGIL_GITHUB_TOKEN is not set" | a retrain was needed, no token | add the token (section 8b), or start `model-training` by hand in GitHub Actions |
| … failed: "HTTP 401" / "HTTP 403" | the token is wrong, expired, or lacks "Actions: read and write" | make a new token (section 8b) |
| … failed: "HTTP 422" | the branch `retrain_ref` has no `model-training.yml` with the inputs `reason` and `publish` | use a branch that has them (section 8b) |

## Known limits

- The UDI check is optimistic: rows with a UDI are easier than the rows the model is for.
- The M1 gate is an override until the next bundle release.
- `sync_bundle` takes the newest published model of the package. A published version that should not be used must be removed from Artifact Registry, or pinned around with the Airflow Variable `vigil_md_matching_bundle` (section 3).
- A new model is scored on prod straight away: the gate on the hand sheet is the only check before it. A step that first scores it on the weekly UDI sample and promotes it only if precision is not worse (a canary) is not built; it is a team decision.
- A changed GUDID record does not cause old MAUDE rows to be scored again. A MAUDE row that gets an exact UDI link keeps its old model link. Run `full=true` from time to time (for example after a GUDID release).
  Future fix: in `sql/scoring/01_candidates.sql`, move the `since` filter from the pool to the end, and select the pool rows that changed plus the pool rows with a candidate in a GUDID group with a changed record (`gudid.last_updated_at > @since`). Score all candidates of these rows again, so the delete-and-insert in `load_model_links.py` stays correct. Give the load step the changed MAUDE rows that left the pool, and delete their model links.
- Metricbeat reads the Docker socket, which gives full control of Docker. Use this setup on a local machine only.
