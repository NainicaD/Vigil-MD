# CI/CD for model training

Workflow: [`.github/workflows/model-training.yml`](../../.github/workflows/model-training.yml).
When code under `Model-Development/` is committed, GitHub Actions tests it, checks that the training
code runs, and (on main) retrains the models on the real BigQuery data.

## 1. What runs when

| Job | Runs on | Uses GCP | What it does | Time |
|---|---|---|---|---|
| `test` | every pull request and push that touches `Model-Development/` | no | `python -m pytest`: the mocked tests | ~2 min |
| `smoke-train` | same | no | `ci/make_ci_feature_table.py` makes a synthetic feature table, `s05` builds the hand-sheet features from the committed sheet, `s06` trains all four models on the synthetic table (1 trial, no MLflow), `ci/check_training_outputs.py` checks the outputs, `s08` scores the hand sheet, `ci/gate.py --report-only` proves the gate runs (never fails here) | ~3 min |
| `train` | push to `main` (a merged PR), **Actions → model-training → Run workflow**, or the retraining trigger of the Airflow DAGs (by API) | yes | `s03 → s04 → s05 → s06 → s08` on the real label set, checks the outputs, runs the **model gate**, uploads the results; on a push that changed a training input (`ci/training_changed.py`) or a run with `publish=true`, if the gate passed, **publishes** the model to Artifact Registry (`s11`); then e-mails the result (`ci/notify.py`) | 20-60 min |

- `train` needs `test` and `smoke-train` to pass first.
- A newer push to the same branch cancels the older push run (`concurrency`). Runs started by hand or by the trigger have their own group and are not cancelled by a push.

**Inputs of a run by hand or by the trigger:** `trials`, `refresh_data`, `reason` (why: shown in the run summary and the e-mail), `publish` (default false: train and gate only), `package` (default `matching-same-device`; give a test package such as `matching-same-device-test` on a branch, so a test never becomes a real release), `semver` (default `auto` = newest + 1 patch; the first version of a new package needs one, e.g. `0.0.1`). The retraining trigger (`Data-Pipeline/docs/MATCHING_RUNBOOK.md`, section 8b) sends `reason`, `publish=true` and `refresh_data=true` (features rebuilt from current PROD, about 0.62 GiB; the labels stay `label_set_v2`); the data-drift trigger in `matching-monitoring.yml` sends `refresh_data=true` and `publish=true`. Both triggers share one cooldown: at most one manual run of this workflow per 7 days.

**Result e-mail:** the last step sends one e-mail per train run: published (with the version), champion kept (the gate failed, with the failed checks), no change (`s11` skipped the same decisions or an existing version), not published (a run without `publish`), or failed. It needs three repository secrets (Settings → Secrets and variables → Actions → **Secrets**): `SMTP_USER`, `SMTP_PASSWORD` (a Gmail app password) and `ALERT_EMAIL_TO`. Without them the result is only written to the run summary. An e-mail problem never fails the run.

**What a retrain can change today:** the label set (`label_set_v2`) is fixed and training uses fixed seeds, so a retrain on the same labels gives the same model and `s11` reports "no change". A new model needs new or corrected labels.
- `train` is skipped, not failed, until the GCP setup in section 3 is done.
- The smoke run's numbers mean nothing: the data is synthetic. It only proves the code runs end to end.

## 2. What a training run produces

- **Run page summary:** each model's 99%-precision cutoff, its validation and test metrics, and its
  hand-label metrics from `s08`.
- **Artifact** `training-<run number>-<commit>` (kept 90 days): `mlflow.db` and `mlruns/` (the
  MLflow runs, with the XGBoost models), `data/cutoffs.json`, `data/scores/` (hand scores, the s08
  `*_hand.json`, `gate.json`, `bias_report.md`, `bias_slices.png`), and the feature-table manifest.
  A version that CI publishes carries the annotation `mlflow=gh-run-<run id>`: this artifact is its
  MLflow record. To look at the runs, download the artifact, then from that folder:

  ```bash
  mlflow ui --backend-store-uri sqlite:///mlflow.db
  ```

- The job **fails** (exit 3) if training leaves incomplete or broken outputs: no `cutoffs.json`, a model
  without scores, scores that do not match the hand sheet, a score outside [0, 1], or a model with no
  MLflow run. That check does not look at metric values.
- **Model gate** (`ci/gate.py --champion-from-registry matching-same-device`, rules in `ci/gate.json`).
  The champion is the `champion_metrics.json` in the newest published version: `s11` writes it into every
  bundle, so a publish moves the champion. If that version has no such file (v1.1.3 and older), the gate
  uses the committed `ci/champion_metrics.json` (release v1.1.0, IE gate `e6_e3b_c1`). The log and
  `gate.json` name the champion that was used: `xgb_no_match_kind` must meet the floors (hand recall ≥ 0.99, strict hand precision
  ≥ 0.90, test precision ≥ 0.98), stay under the ceilings (IE and NON_MATCH accept rates, and the widest
  precision / recall gap between the `strat_model_usable` and `strat_mfr_size` slices), and be no worse
  than the champion by more than the tolerances. A ceiling the champion already breaks only warns if the
  new model is no worse (v1.0.0 broke the precision-gap ceiling with 0.158; v1.1.0's gap is 0).
  If a rule fails, the job fails and nothing is published: the champion stays. That is the rollback.
  The champion's hand numbers (precision 1.000, 0 FP) are optimistic: the C1 rule was written after
  looking at v1.0.0's false positives on the same hand sheet. So a new model loses 0.04 hand precision
  (about 3 false positives) against an inflated reference before the tolerance fails it.
- **Publish** (`s11 --semver auto --lineage ci`, after the gate passed; on a push only when the push
  changed a training input, see below; or a run with `publish=true`): the next PATCH
  version of `matching-same-device` in `vigil-md-models`, annotated `mlflow=gh-run-<id>`,
  `git=git-<sha7>`. `ci/publish.py` refuses again if `gate.json` did not pass or the tree has
  uncommitted files. It skips a version that already exists, and it skips a bundle that decides like the
  newest published version (same `model.json` and `tfidf.pkl` checksums, cutoff and IE gate): a retrain that
  reproduces the model gets no new version. v1.1.1 and v1.1.2 are such copies of v1.1.0, published before
  this check (the matching DAGs keep using v1.1.0: `Data-Pipeline/docs/MATCHING_RUNBOOK.md` section 3).
- **Training inputs** (`ci/training_changed.py`): the push's changed files are compared with a list (the
  scripts `s03`-`s06` and `s11`, `eval/`, `vigil_model/`, `labels/`, `sql/labels/`, `ci/gate.py`,
  `ci/gate.json`, `ci/champion_metrics.json`, `ci/publish.py`, the requirements files and this workflow).
  A push that changed none of them trains and gates but does not publish; the e-mail says "not
  published: this push changed no training input". Why: the label and query data come from a GitHub
  cache that GitHub deletes after 7 days without use. On a miss, `s04` reads the live prod tables, so the
  model files differ a little and the identical-files check above would not stop a new version for a
  docs-only push; the matching DAGs would then score all of prod again. When the changed files are not
  known (a new branch, a force push), the run publishes. A script added to the training chain must be
  added to the list (`tests/test_training_changed.py` checks that every listed file exists).

## 3. One-time GCP setup (done 2026-11-13)

GitHub gets a short-lived token through **Workload Identity Federation**. No service-account key is
created or stored. Only this repository can use it, and pull requests never get it, so a fork cannot
spend the query budget. This setup is in place; the commands are what was run.

```bash
PROJECT_ID=vigil-md-1792696816
PROJECT_NUMBER=292904548224
REPO=NainicaD/Vigil-MD
SA=github-ci-trainer@$PROJECT_ID.iam.gserviceaccount.com
```

**1. A service account that can run queries and read two datasets, nothing else:**

```bash
gcloud iam service-accounts create github-ci-trainer --project "$PROJECT_ID" --display-name "GitHub Actions matching training"
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member "serviceAccount:$SA" --role roles/bigquery.jobUser --condition=None
for D in vigil_md_model vigil_md_prod; do
  bq query --use_legacy_sql=false "GRANT \`roles/bigquery.dataViewer\` ON SCHEMA \`$PROJECT_ID.$D\` TO \"serviceAccount:$SA\""
done
```

`bq add-iam-policy-binding -d` is refused on this project ("requires allowlisting"), hence the SQL
`GRANT`. The training chain never writes to BigQuery, so no write role is needed.

**2. Writes outside BigQuery, each limited to what the job needs:**

```bash
# s06 (with MLflow) copies the training table to gs://vigil-md-raw-nd/mlflow/data/: only that prefix
for R in objectCreator objectViewer; do
  gcloud storage buckets add-iam-policy-binding gs://vigil-md-raw-nd --member "serviceAccount:$SA" --role roles/storage.$R \
    --condition='expression=resource.name.startsWith("projects/_/buckets/vigil-md-raw-nd/objects/mlflow/data/"),title=mlflow-data-only'
done
# the publish step (s11) uploads to Artifact Registry
gcloud artifacts repositories add-iam-policy-binding vigil-md-models --project "$PROJECT_ID" --location us-central1 \
  --member "serviceAccount:$SA" --role roles/artifactregistry.writer
# ... and then writes the mlflow/git annotations (gcloud artifacts versions update), which the writer
# role does not allow; repoAdmin would, but it can also delete versions, so a one-permission role:
gcloud iam roles create artifactVersionAnnotator --project "$PROJECT_ID" --title "Artifact version annotator" \
  --permissions artifactregistry.versions.update --stage GA
gcloud artifacts repositories add-iam-policy-binding vigil-md-models --project "$PROJECT_ID" --location us-central1 \
  --member "serviceAccount:$SA" --role "projects/$PROJECT_ID/roles/artifactVersionAnnotator"
```

**3. Let this repository act as the service account.** The project already has the workload
identity pool `github` with the provider `vigil-md-repo` (made for `chatbot-publish.yml`; it trusts
only `NainicaD/Vigil-MD`). It is reused, not recreated:

```bash
gcloud iam service-accounts add-iam-policy-binding "$SA" --project "$PROJECT_ID" --role roles/iam.workloadIdentityUser \
  --member "principalSet://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/attribute.repository/$REPO"
```

**4. Three repository variables** (GitHub → repository Settings → Secrets and variables → Actions →
**Variables** tab; they are identifiers, not secrets):

| Variable | Value |
|---|---|
| `GCP_PROJECT_ID` | `vigil-md-1792696816` |
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | `projects/292904548224/locations/global/workloadIdentityPools/github/providers/vigil-md-repo` |
| `GCP_SERVICE_ACCOUNT` | `github-ci-trainer@vigil-md-1792696816.iam.gserviceaccount.com` |

**Running it.** GitHub shows **Run workflow** only for workflows on the default branch (`main`).
The file is on `main`, so manual runs (with the `trials` and `refresh_data` inputs) are available;
a manual run trains and gates, and publishes only with `publish=true` (the real package only on `main`; the retraining triggers start it that way: `matching-monitoring.yml` and the Airflow DAGs, see the README, "Data monitor and retraining"). Training also runs on a push to `main` that touches
`Model-Development/matching/` (a merged pull request), and a push run publishes the next patch version
when the gate passes and the push changed a training input (section 2, "Training inputs"). To publish
after a push that did not, start a run by hand with `publish=true`.

## 4. Cost

- `s03` downloads the label set through the row-listing API: **no query cost**.
- `s04` runs two small queries on `label_set_v2`, **0.62 GiB billed on the first CI run** (2026-11-13).
  Its answers and the downloaded label set are cached in GitHub Actions, keyed on
  `labels/label_set_v2.manifest.json` and `s04`'s code. Later runs reuse them and **query nothing** until
  the label set is rebuilt or `s04` changes.
- Every `s04` call is dry-run first and refused above `--max-gb 2` (the job fails with exit 3).
- `refresh_data` on a manual run ignores the cache and re-queries.
- GitHub Actions minutes: a training run takes 20-60 minutes. Lower `trials` on a manual run for a
  quicker check.

## 5. Running the same thing locally

```bash
python ci/make_ci_feature_table.py --out data/ci/features.csv          # the smoke run
python scripts/s05_build_hand_features.py
python scripts/s06_train_models.py --data data/ci/features.csv --trials 1 --no-mlflow
python ci/check_training_outputs.py
python eval/s08_all.py --exp none --ie-gate --hand-features data/hand_features.csv --no-mlflow
python ci/gate.py --report-only
```

These overwrite `data/hand_features.csv`, `data/scores/` and `data/cutoffs.json`. The same chain in a
container: see the `Dockerfile` (it runs `ci/train_chain.sh`).

The real chain is in the Model-Development README ("The training chain"). To gate an experiment:
`python ci/gate.py --scores-dir data/runs/<exp>/scores` after `eval/s08_all.py --exp <exp>`.

## 6. Changing it

- A new `feat_*` column: add it to `ci/make_ci_feature_table.py`, or the smoke job stops with
  "FEATURE_COLUMNS has columns this generator does not know".
- A new model in `s06`: add its name to `EXPECTED_MODELS` in `ci/check_training_outputs.py`.
- `tests/test_ci_training.py` checks the workflow itself: triggers, that only `train` can reach GCP,
  the order of the stages, the cost guards, the cache key, the uploaded files, and that publishing
  comes after the gate. `tests/test_gate.py` checks the gate, publishing and the IPW weights.
- The gate rules (`ci/gate.json`): change them only before looking at a new result, and write the date
  in `_comment`. A champion is set by publishing. The committed fallback only matters until the newest version has its
  own file; to change it: `python ci/gate.py --scores-dir <its scores> --write-champion --source "<release>"`.
