# Model-Development / matching

Links MAUDE adverse-event device records to GUDID devices, aiming for 99% precision or better on
the records it calls a match. The data pipeline lives in `../Data-Pipeline/`; this folder only
reads its BigQuery output (`vigil_md_prod`) and never writes to it.

New here? Read `docs/SAME_DEVICE_DEFINITION.md` for what "same device" means, then
`docs/TABLES.md` for which table is which.

## Setup

Python 3.12 or newer. From this folder:

```bash
python -m venv .venv
. .venv/bin/activate                  # Windows: .venv\Scripts\activate
pip install -r requirements.txt       # SQL stages and tests
pip install -r requirements-ml.txt    # also needed for s04-s09 (pandas, sklearn, xgboost, mlflow)
```

For the stages that read BigQuery you also need credentials and the project id:

```bash
gcloud auth application-default login
export PROJECT=<your-gcp-project-id>   # the id, e.g. from `gcloud config get-value project`
```

Every command below assumes the venv is active and `$PROJECT` is set. Scripts resolve their own
paths, so they run from any directory.

## Layout

Two folders hold the code. `vigil_model/` is the library: the rules, imported everywhere and
never run directly. `scripts/` is the entry points, numbered in the order they run.

| Path | What it holds |
|---|---|
| `vigil_model/same_device_features.py` | **The rules.** `pair_features`, the key and placeholder rules, the SQL macros. The only place a rule may be written |
| `vigil_model/bq_utils.py` | Read-only guards, dry-run cost estimate, SQL loading and macro expansion |
| `vigil_model/rows.py` | Table cell -> `DeviceSide` values, shared by `s04` and `s05` so the two feature tables cannot drift |
| `vigil_model/golden_fixture.py` | Proves Python and BigQuery apply the same rules |
| `vigil_model/predict.py` | Loads a released bundle and decides MATCH / NON_MATCH / INSUFFICIENT_EVIDENCE, with the IE gate version the bundle names |
| `vigil_model/ipw.py` | The data pipeline's IPW bias weights mapped onto training rows (`s06 --sample-weight`) |
| `scripts/s01_build_label_set.py` | Runs `sql/labels/*.sql`, writes the label tables to `vigil_md_model` |
| `scripts/s02_build_hand_label_sheet.py` | Draws the hand-label sample, writes `labels/hand_label_sample_v1.csv` |
| `scripts/s03_export_label_set.py` | Downloads a label set (`--table`; the release uses `label_set_v2`) locally. Free: uses the row-listing API, not a query |
| `scripts/s04_build_feature_table.py` | **Label set -> the `feat_*` training table.** The only training stage that needs a billed query |
| `scripts/s05_build_hand_features.py` | The same features for the hand-label sheet |
| `scripts/s06_train_models.py` | Logistic regression + 3 XGBoost variants; cutoff picked on validation, then scored on the test split and the hand sheet. Also writes `trials.csv` and `train_metrics.json` |
| `scripts/s11_package_final.py` | Packages one trained model as a release bundle and publishes it to Artifact Registry |
| `scripts/s12_score_pairs.py` | Scores candidate pairs with a released bundle, in batches and optionally in several processes (`--workers`). Writes the MATCH rows as link rows and, with `--report`, the run's numbers (decision rates, score quantiles and histogram, `score_psi` against `--baseline`, skipped with a reason below 1,000 pairs or for another bundle or gate, pairs/s, peak memory). `--work-dir`: each chunk is saved (`parts/`) and logged (`chunks.jsonl`), so a rerun scores only the missing chunks. Streams: reads the candidates chunk by chunk and appends the links per chunk, so memory is about one chunk per process (prod ~37 M pairs). `--ie-gate` applies a gate on top of the bundle's (the DAGs use `e6_e3b_c1_m1` on v1.1.0 until a bundle with M1 is released) |
| `scripts/s14_udi_agreement.py` | The weekly UDI agreement check: on rows that have an exact UDI link (s13 `--mode udi_check`), precision, recall and candidate recall of the model's links against the row's own UDI. A trend, not the pool's accuracy (UDI rows are easier) |
| `scripts/s13_build_candidates.py` | `sql/scoring/01_candidates.sql` → `vigil_md_model.match_candidates_<dataset>` → parquet for s12. MAUDE rows with no usable UDI link that changed since the last load (`--full`: all), with the test-set candidate rules minus `random_same_mfr`. Also writes the candidates' sibling keys (s04's `SIBLING_SQL` on the candidate table, `--siblings-out`) for s12 `--siblings`, so `feat_conflicting_identifier` works as in training. Streams the table to parquet with the BigQuery Storage Read API (memory one batch). `--model-version`: a link table made by another bundle or gate (its label `model_version`) makes `--since auto` a full run and writes `full.flag`. Default dataset `vigil_md_dev`; the DAGs give `vigil_md_prod`. Run by the `vigil_md_matching` DAG |
| `eval/s07_rules_baseline.py` | The guide's decision tree, no training. The bar a model must beat |
| `eval/s08_evaluate_hand.py` | Precision and recall on the hand labels, weighted, with a 95% lower bound and per-slice results. `--out-json` for the gate |
| `eval/s08_all.py` | `s08` for every model of one run |
| `eval/s09_evaluate.py` | The generic scorer, for any labels + scores pair |
| `eval/s10_explain_model.py` | SHAP values for a trained model |
| `eval/compare_models.py`, `eval/hparam_sensitivity.py` | One chart comparing the models; validation AP against each hyperparameter |
| `ci/gate.py`, `ci/gate.json`, `ci/champion_metrics.json` | **The model gate.** A new model must meet the floors and bias ceilings and be no worse than the champion |
| `ci/publish.py` | Publishing checks for `s11`: gate passed, tree committed, version new, model not identical to the newest version |
| `Dockerfile`, `ci/train_chain.sh` | Training image: s05 → s06 → s08 → comparison → gate |
| `scripts/` (unnumbered) | Side analyses the training chain does not depend on |
| `sql/`, `labels/`, `reports/`, `docs/` | Queries, committed label data, generated results, the written rules |
| `data/` | Local outputs: parquet, features, scores. Git-ignored, regenerable |
| `tests/` | Mocked tests; no test talks to real GCP |

## The training chain

The released recipe (label_set_v2, feature set fs2), the same steps CI runs:

```bash
export VIGIL_EXP=my-run                 # outputs go to data/runs/$VIGIL_EXP/, nothing is overwritten
S04="--table label_set_v2 --data data/label_set_v2.parquet --manifest labels/label_set_v2.manifest.json \
  --out data/label_set_v2_fs2_features.parquet --siblings data/sibling_keys_v2.csv --feature-set fs2"
python scripts/s03_export_label_set.py --project $PROJECT --table label_set_v2 --out data/label_set_v2.parquet  # free
python scripts/s04_build_feature_table.py --project $PROJECT --estimate-only --max-gb 2 $S04   # free dry run
python scripts/s04_build_feature_table.py --project $PROJECT --max-gb 2 $S04                   # 0.62 GiB in CI
python scripts/s05_build_hand_features.py --feature-set fs2 --tfidf data/label_set_v2_fs2_features.tfidf.pkl
python scripts/s06_train_models.py --data data/label_set_v2_fs2_features.parquet \
  --manifest labels/label_set_v2.manifest.json
python eval/s08_all.py --ie-gate --manifest labels/label_set_v2.manifest.json
python ci/gate.py --scores-dir data/runs/$VIGIL_EXP/scores        # exit 1: worse than the champion
```

`s04` needs about 3.5 GB of memory with fs2.

Stages `s01` and `s02` rebuild the label set and the hand-label sheet. They are expensive and
rarely needed; only run them if you know why. `docs/LABELS.md` says what they do and
`docs/TABLES.md` gives the cost of each stage.

## MLflow and GCS

`s06` and `s09` record runs in MLflow. The run index lives in `Model-Development/matching/mlflow.db`;
the training data and the trained models live in GCS, so the rest of the team can pull them.

Start the server once (from the repo root; needs `GCLOUD_CONFIG_DIR` set in `.env`):

```bash
docker compose -f docker-compose.mlflow.yml up -d   # UI at http://localhost:5000
```

Then train against it:

```bash
export MLFLOW_TRACKING_URI=http://localhost:5000
python scripts/s06_train_models.py
```

Without `MLFLOW_TRACKING_URI` the scripts write `mlflow.db` directly and keep artifacts local;
`--no-mlflow` skips logging and the GCS upload entirely.

### What goes where

| What | Path |
|---|---|
| Training data | `gs://vigil-md-raw-nd/mlflow/data/<table>/<sha256[:12]>/` |
| Models | `gs://vigil-md-raw-nd/mlflow/artifacts/<experiment>/<run>/artifacts/` |
| Run index | `Model-Development/matching/mlflow.db` (local, git-ignored) |

Set `VIGIL_MLFLOW_GCS` (script) and `MLFLOW_ARTIFACT_ROOT` (compose) to move the root; keep them
pointing at the same place.

The feature table is named by the sha256 of its own bytes, so a run always names the exact file
it trained on and nothing is ever overwritten. Re-running on unchanged data uploads nothing.
Each run carries the hash and the URI as the tags `training_data_sha256` and `training_data_uri`.

### Pulling a run's data and model

Copy the exact table a run trained on, straight from the tag MLflow shows on that run:

```bash
gcloud storage cp gs://vigil-md-raw-nd/mlflow/data/label_set_v2_fs2_features/<sha12>/*.parquet .
```

Models are also in the MLflow registry as `vigil-md-linkage-<variant>`, one version per run:

```python
import mlflow
model = mlflow.xgboost.load_model("models:/vigil-md-linkage-xgb_all/2")   # or runs:/<run-id>/model
```

Loading from the registry needs `MLFLOW_TRACKING_URI` set and read access to the bucket.

### Using the released model (matching-same-device)

The model for team testing is in Artifact Registry. It uses project `vigil-md-1792696816`, repository `vigil-md-models` (generic, `us-central1`) and package `matching-same-device`.

Each release has three identifiers:

| Where | Identifier | Meaning |
|---|---|---|
| Artifact Registry version | `v1.0.0` | Semantic version. MAJOR: the input/output schema changes. MINOR: new features or architecture. PATCH: routine retraining. |
| Artifact Registry annotation `mlflow` | `mlflow-v<N>` or `gh-run-<id>` | Version N of the MLflow registered model `matching-same-device`. A version CI publishes names its GitHub Actions run instead: that run's artifact (kept 90 days) holds its `mlflow.db`. |
| Artifact Registry annotation `git` | `git-<sha7>` | The commit of the serving code (`vigil_model/predict.py`). |
| MLflow | `matching-same-device` version N | Auto-incremented. Carries the alias `@challenger`, `@champion` or `@baseline`, and the tags `semver` and `git_sha`. |

Generic repositories reject tags (HTTP 501), so the `mlflow` and `git` identifiers are version annotations. See them with
`gcloud artifacts versions describe v1.0.0 ...`.

| Version | MLflow | Git | What |
|---|---|---|---|
| `v1.0.0` | `mlflow-v1` | `git-6afe449` | First release: experiment `final_v1`. The config the experiments recommend (`reports/Vigil_MD_Label_Feature_Experiments.pdf`): label_set_v2, feature set fs2 and xgb_no_match_kind, with the IE gate `e6_e3b` applied before the cutoff. Hand sheet 0.959 (3 FP). |
| `v1.1.0` | `mlflow-v2` (`@challenger`) | `git-6270fda` | **Use this one.** The same model, with IE gate `e6_e3b_c1`: a `contains` hit in the middle of the GUDID identifier with disagreeing product codes is INSUFFICIENT_EVIDENCE (`docs/EXPERIMENTS.md` C1). Hand sheet 1.000 (0 FP), recall 1.000; the rule was written after seeing those FPs, on the only hand set there is, so this is optimistic. |
| `v1.1.1` | `gh-run-43509528612` | `git-4892a91` | Published by CI from `model-dev-integration`. The same `model.json`, `tfidf.pkl`, cutoff and IE gate as v1.1.0: proof that training reproduces. Published before `ci/publish.py` skipped identical models; it is a copy, not a new model. |
| `v1.1.2` | `gh-run-43524322643` | `git-0b3fcd9` | Published by CI on 2026-11-13, also before the identical-model check. The same `model.json` and `tfidf.pkl` as v1.1.0 (same file hashes): a copy, not a new model. |

`meta.json` names the bundle's IE gate (`ie_gate`), and `predict.load` applies that version, so v1.0.0 keeps its decisions with newer code. A version has these files:
- `model.json`: XGBoost
- `tfidf.pkl`: the F1 encoder s04 fitted on the training GUDID texts
- `meta.json`: cutoff, feature columns, lineage and hand-sheet results
- `manifest.json`: sha256 of each file
- `README.txt`
- `champion_metrics.json` (versions published after v1.1.3): the model's gate metrics; the next CI run gates against it

```bash
gcloud artifacts generic download --project vigil-md-1792696816 --location us-central1 \
  --repository vigil-md-models --package matching-same-device --version v1.1.0 --destination models/v1.1.0
```

```python
from vigil_model.predict import load
bundle = load("models/v1.1.0")
feats = bundle.features(maude_side, gudid_side, ctx)   # DeviceSide, DeviceSide, MatchContext
bundle.decide(pd.DataFrame([feats]))                 # score + MATCH / NON_MATCH / INSUFFICIENT_EVIDENCE
```

How a release is built:

**By CI (the normal way).** A push to `main` (a merged pull request) that touches `Model-Development/matching/` runs the chain above on the real data, then `ci/gate.py`, then `s11 --semver auto --lineage ci`. If the gate fails, the job fails and nothing is published: the champion stays. Otherwise CI publishes the next PATCH version, unless the model is identical to the newest one. Setup and roles: `docs/CI_CD.md`. **Actions → model-training → Run workflow** starts a manual run, which trains and runs the gate but does not publish, unless it is started with `publish=true` on `main`: only the data monitor's retraining trigger does that (below).

**By hand.**
1. Run the training chain above with `VIGIL_EXP=<exp>`, up to and including `ci/gate.py`.
2. Commit everything. `s11` refuses to publish from a tree with uncommitted files, so that the `git-<sha7>` annotation names the code that built the bundle.
3. With the MLflow server running, set `MLFLOW_TRACKING_URI=http://localhost:5000`, so that only the server writes `mlflow.db`.
4. Run `python scripts/s11_package_final.py --exp <exp> --semver <x.y.z>`. It checks that the bundle reproduces s06's hand-sheet scores, and registers the MLflow version with its alias and tags. Then it uploads the bundle and writes the annotations. It refuses when the gate did not pass (pass `--gate` for another `gate.json`), and it skips an existing version or a model identical to the newest version. `--print-only` prints the `gcloud` commands and uploads nothing.
5. Publishing makes the release the gate's reference: the bundle carries `champion_metrics.json`, and CI gates against the newest published version (`ci/gate.py --champion-from-registry`). `ci/champion_metrics.json` is only the fallback for versions without that file (v1.1.3 and older).

Teammates need `roles/artifactregistry.reader` on the repository. The bundle's `README.txt` lists the limits: this is a test model, not a validated one.

## Data monitor and retraining trigger

Does new MAUDE input still look like what the matcher learned from? [`scripts/m01_data_drift.py`](scripts/m01_data_drift.py)
compares two windows with the rows of the 12 report months before the label snapshot
(`labels/label_set_v2.manifest.json`, `snapshot_date`; [`vigil_model/data_drift.py`](vigil_model/data_drift.py)):

1. the MAUDE rows **first loaded after the snapshot** (new data);
2. the **baseline's own rows as they are now** ("revisit"). openFDA re-exports rewrite old reports
   in place: the 2026-11-17 export left 1,401,548 PROD rows without a UDI-DI (of 1,454,498 rows it
   updated; the share of MAUDE rows with one fell from 61.9% to 55.6%). Window 1 cannot see that.
   PROD now keeps the last-known UDI-DI and the rows were restored on 2026-11-21
   (`Data-Pipeline/docs/issue.md` #18; 62.1% have one again).

Drift in either window is drift.

```bash
python scripts/m01_data_drift.py baseline --project $PROJECT --estimate-only   # free; 0.30 GB on 2026-11-19
python scripts/m01_data_drift.py baseline --project $PROJECT                    # once per label set
python scripts/m01_data_drift.py check --project $PROJECT --estimate-only      # free; 0.14 + 0.30 GB on 2026-11-21
python scripts/m01_data_drift.py check --simulate udi_drop                      # demo, no query
```

- **Signals:** UDI rate, exact UDI link rate to GUDID (of the rows with a UDI: a decay signal that
  needs no hand labels), missing model / catalog / manufacturer / product code, and the
  product-code and manufacturer mix (PSI over the baseline's top 50 plus "other"). Limits in
  [`monitor/thresholds.json`](monitor/thresholds.json): a rate moving 0.05 or a PSI of 0.25 is drift.
- **No decision below 5,000 new rows.** New reports arrive in small, irregular batches: between the
  full load (2026-10-26) and 2026-11-19 only 230 new rows reached PROD, nearly all in the newest
  report months (2026-07 to 09). The current window reads the last 8 report months (partition
  pruning); a late report for an older month is left out.
- **Exit codes:** 0 ok or warn, 2 no decision, 3 drift, 4 the baseline is for another label
  snapshot (rebuild it), 5 over `--max-gb`.
- **Weekly job and trigger** ([`.github/workflows/matching-monitoring.yml`](../../.github/workflows/matching-monitoring.yml)):
  Mondays 08:00 UTC and by hand (with a `simulate` choice for demos). On drift it starts
  `model-training` with `refresh_data=true` (features rebuilt from current PROD, the same
  reviewed label set) and `publish=true`: a model that passes the gate is published, one that
  fails it is not and the champion stays. Not if a manual (`workflow_dispatch`) run of
  `model-training` started in the last 7 days: the same cooldown as the Airflow trigger. The team
  gets an e-mail with the drift and the decision (started, cooldown, simulated, or the step did
  not run; [`ci/drift_email.py`](ci/drift_email.py)), and the run is marked failed, so GitHub
  e-mails the alert too.
  It uses the matching CI account (`GCP_SERVICE_ACCOUNT`), which already reads `vigil_md_prod`.
- **Baseline** ([`monitor/data_baseline.json`](monitor/data_baseline.json), rebuilt 2026-11-22 after
  the UDI-DI restore, 0.31 GB billed): 3,418,835 rows of report months 2025-11 to 2026-10; UDI
  rate 60.4%, UDI link rate 70.2%. The first build (2026-11-20) had the blanked UDI-DIs (UDI rate
  54.9%); after the restore its revisit check would have reported drift (+5.5 points) and
  started a retraining nobody needed. Rebuild the baseline whenever PROD is corrected in place.
  **First real check** (0.14 GB): no decision, 228 new rows. With the revisit (2026-11-21,
  0.44 GB billed, against the first build): new rows no decision, revisit ok. Those 228 rows differ a lot
  from the baseline (UDI rate 37%, manufacturer missing 15% vs 0.1%): one small batch can look
  extreme, which is why nothing is decided below `min_rows`.
- **Not automatic on purpose:** a new label set (`s01_build_label_set.py`, a committed manifest).
  A drift that fresh features cannot fix, e.g. UDI links dropping for good, needs that reviewed step.

## Before any query, every time

Each BigQuery stage takes the same three flags. Use them in this order:

```bash
python scripts/<stage>.py --project $PROJECT --print-only      # show the SQL, no GCP call
python scripts/<stage>.py --project $PROJECT --estimate-only   # free dry run, prints GB
python scripts/<stage>.py --project $PROJECT                   # the real run
```

The free tier is 1 TiB of scan per month for the whole team, so check the estimate before you
spend. `--max-gb` refuses to run anything above it. Exit codes: 0 ok, 2 broken SQL or config,
3 over budget.

Guards that cannot be bypassed: a read query must be a single `SELECT`/`WITH` against allowed
datasets with no write keywords; a write must be exactly one `CREATE OR REPLACE TABLE` into
`vigil_md_model`. Anything else is refused before it reaches BigQuery.

## Adding a query

1. Create `sql/<area>/NN_short_name.sql`.
2. Start it with the header lines `-- Title:`, `-- Check:`, `-- Why:` and `-- Informs:`.
3. Use `__MAUDE__` and `__GUDID__` for the tables. They are rendered to
   `<project>.vigil_md_prod.{maude,gudid}`.
4. Write rules as `{{ macro() }}`, never as a regex literal. The macros come from
   `vigil_model/same_device_features.py`, so Python and SQL cannot disagree. A test fails if a
   regex literal appears in `sql/labels/`.
5. To get several result tables from one file, start each query with a `-- @part name` line.
6. Run the tests. They check every file's header, rendering and read-only status.

## Tests

```bash
python -m pytest        # from this folder; none of them talk to real GCP
```

Imports resolve through `pythonpath = ["."]` in `pyproject.toml`, so tests and scripts import
`vigil_model.*` and `scripts.*` without any `sys.path` juggling. Tests are mocked by policy: a
real run would pollute the project's logs and spend the shared query budget.

## Shared conventions

- **Model key:** `UPPER(REGEXP_REPLACE(TRIM(model), r'[\s\-_./]', ''))`.
- **Placeholder rule:** a model key is a placeholder (treated as missing) if it is under 2
  characters or matches
  `^(UNK|UNKN|UNKNOWN|NA|NI|NONE|NAV|ASKU|NOTAPPLICABLE|NOTAVAILABLE|NOTKNOWN|UNAVAILABLE|NOTPROVIDED|0+|\*+|\?+|X+)$`.
- **One GUDID record per DI:** where needed, take the newest `publish_date`, with ties broken by
  `source_record_id`.
- **Column namespaces:** `key_*` are raw join and audit inputs, `feat_*` are the only columns a
  model may see, `meta_*` are split and weighting fields. A UDI must never reach a `feat_*` value;
  `assert_no_leakage` and `assert_no_value_leakage` enforce it.

Both the Python feature function and the SQL use the rules above, so training and serving see the
same values.
