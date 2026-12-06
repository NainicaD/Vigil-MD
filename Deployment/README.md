# Deployment

How Vigil MD's two models are deployed, kept up to date, monitored and retrained, and how to
replicate it. The code stays where it runs (workflows in `.github/workflows/`, the app in
`Model-Development/chatbot/`, the DAGs in `Data-Pipeline/dags/`); this page is the guide to it and
links to the detailed documents. Section numbers in brackets refer to the course's Model
Deployment Submission Guidelines.

## 1. What is deployed, and where [§1, §2]

**Cloud deployment on Google Cloud Platform** (project `vigil-md-1792696816`, region
`us-central1`). No edge deployment.

| Model | What it does | How it is deployed | Service |
|---|---|---|---|
| **Query router** (chatbot) | Reads a visitor's question and picks the fixed queries to run, or refuses medical advice | Online: inside the website's API container | **Cloud Run** service `vigil-md` |
| **Matching model** | Links MAUDE adverse-event reports to GUDID devices when the UDI is missing | Batch: scores every MAUDE row of PROD, results in BigQuery | **Airflow** DAGs (Docker Compose), model from Artifact Registry |

```
GitHub (main) ── GitHub Actions ──► train + gate ──► Artifact Registry (models, images)
                                                         │                    │
                                              Cloud Run vigil-md     Airflow sync_bundle
                                            (website, API, router)   (matching on PROD)
                                                         │                    │
                                     Cloud Logging ──► BigQuery ◄──── results, checks
                                               monitoring ──► retraining triggers
```

## 2. Architecture [§3.1]

### 2.1 Chatbot router on Cloud Run

| Setting | Value |
|---|---|
| Service | `vigil-md`, **public** since 29 Nov 2026 (`allUsers` holds `roles/run.invoker`): https://vigil-md-292904548224.us-central1.run.app |
| Container | one image: FastAPI API, the website (React build) and the router; `Model-Development/chatbot/Dockerfile` |
| Resources | 1 vCPU, 2 GiB, 0 to 2 instances, 20 requests per instance, 60 s timeout, startup CPU boost |
| Runtime account | `vigil-md-chatbot@…`: runs BigQuery jobs, reads `vigil_md_prod` only |
| Limits per visitor | 0.25 GB of BigQuery per question; questions and device pages 30 a minute, files 3, all-records downloads 1, searches 60 |
| User accounts | optional (a History page); private bucket `vigil-md-1792696816-users`, signing key in Secret Manager `vigil-jwt-secret`; history deleted after 15 days ([chatbot README, "Accounts and history"](../Model-Development/chatbot/README.md#accounts-and-history)) |
| Router | MiniLM + TF-IDF, served with ONNX Runtime (no torch in the image); version in `/api/health` (`model_version`, e.g. `55c5e4e448f5-6dd2578`: rules fingerprint and the commit that published it) |

Details: [chatbot README, "Deployment (Cloud Run)"](../Model-Development/chatbot/README.md#deployment-cloud-run)
and [`deployment/README.md`](../Model-Development/chatbot/deployment/README.md) (public access,
quota, budget, rollback).

### 2.2 Matching model in Airflow

- The DAGs `vigil_md_matching` (daily, after each load) and `vigil_md_matching_check` (weekly)
  run in the Airflow stack of `docker-compose.yaml`.
- Their first task, `sync_bundle`, takes the newest published model (when newer versions decide
  exactly like the one in use, it keeps the one in use), checks every file's SHA-256 against its
  manifest, and e-mails when a new model is taken into use.
- The Airflow Variable `vigil_md_matching_bundle` pins a bundle folder for all runs (rollback).

Details: [matching runbook](../Data-Pipeline/docs/MATCHING_RUNBOOK.md) (sections 3 to 8b).

### 2.3 Model registry and versions

Artifact Registry repository `vigil-md-models` (generic):

| Package | Version name | Holds |
|---|---|---|
| `chatbot-query-router` | `<rules fingerprint>-<commit>`, e.g. `55c5e4e448f5-6dd2578` | `model.joblib`, `meta.json`, `model.onnx`, `tokenizer.json`, `manifest.json` |
| `matching-same-device` | `vMAJOR.MINOR.PATCH`, e.g. `v1.1.3` | `model.json`, `tfidf.pkl`, `meta.json`, `manifest.json`, `README.txt`; after v1.1.3 also `champion_metrics.json` (the gate's reference) |

Every version stays, so a rollback deploys an older one. A matching model that decides like the
newest one is not published again. The router is published once for each commit that changes the
chatbot or the website: a retrain of the same recipe gives the same model under a new version name
(the publish step accepts it only if its test numbers equal `champion_metrics.json`). Website
images go to the Docker repository `vigil-md`, tagged by commit.

## 3. Deployment automation [§3.2, §6.1]

### 3.1 Chatbot: `chatbot-publish.yml`

On every push to `main` that changes the chatbot or the website:

1. Unit tests; retrain the router from the commit (`query_router/recipe.json`).
2. **Gate**: compare with the champion's numbers in git (`query_router/champion_metrics.json`);
   worse safety or accuracy stops the run.
3. ONNX check: the served encoder must decide like the trained one.
4. **Publish** the approved router to Artifact Registry (skipped if that version exists).
5. **Pull the latest model from the registry** (`publish.py --download`, checksums verified),
   rebuild the search index when needed (at most once a week, or when `device_search/` changes),
   build and push the image.
6. **Deploy** a new revision with no traffic, run `api/deploy_check.py` on it (health, router
   version, index, a search), then move all traffic to it. A failed check leaves the previous
   revision serving. A file `Model-Development/chatbot/deployment/HOLD` keeps traffic where it
   is (a rollback that survives the next merge; [`DEPLOY_HOLD.md`](../Model-Development/chatbot/deployment/DEPLOY_HOLD.md)).
   The deploy sets a CPU target of 50 % (`--scaling-cpu-target 0.5`, Cloud Run's default is 60 %), so
   a second instance starts sooner when file downloads keep the CPU busy (since 2026-12-04).

### 3.2 Matching: `model-training.yml`

On a push to `main` that changes the matching code, or when a retraining trigger starts it:

1. Offline tests and a smoke training on synthetic data (also on pull requests that change the
   matching code).
2. Train on BigQuery data (logistic regression and XGBoost, logged to MLflow), score on the
   hand labels.
3. **Gate** (`ci/gate.py`): metric floors, no worse than the champion, bias gaps.
4. **Publish** to Artifact Registry only if the gate passed and a training input changed
   (`ci/training_changed.py`) or a trigger asked for it; the real package only from `main`.
5. Result e-mail (published, champion kept, no change, failed).

Airflow's `sync_bundle` then takes the new version on the next run (section 2.2), which is the
matching model's redeploy.

### 3.3 Deployment status and logs

- Each workflow run writes a summary (published version, gate checks, deployed revision) on its
  GitHub run page, and keeps the MLflow record as an artifact.
- Cloud Run logs each revision's start-up (`startup` event with the warm-up times) and every
  request; `/api/health` reports the router version, dataset and index date.

## 4. Connection to the repository (CI/CD) [§3.3, §6.2, §8.4]

| Workflow | Trigger | What it does | Deploys |
|---|---|---|---|
| [`tests.yml`](../.github/workflows/tests.yml) | every pull request; push to `main` | data pipeline, chatbot and website tests; router retrain and regression gate; ONNX check | nothing |
| [`chatbot-publish.yml`](../.github/workflows/chatbot-publish.yml) | push to `main` (chatbot, website); by hand (deploys only from `main`) | section 3.1 | router + website to Cloud Run |
| [`model-training.yml`](../.github/workflows/model-training.yml) | push to `main` (matching); pull request (tests only); by hand or by a trigger | section 3.2 | matching model to Artifact Registry |
| [`router-monitoring.yml`](../.github/workflows/router-monitoring.yml) | daily 07:30 UTC | router drift check (section 6.1) | nothing |
| [`matching-monitoring.yml`](../.github/workflows/matching-monitoring.yml) | Mondays 08:00 UTC | matching data-drift check; starts retraining on drift (section 7) | through `model-training` |

**No stored keys.** GitHub signs in to Google Cloud through Workload Identity Federation (pool
`github`, provider `vigil-md-repo`, accepting only the repository `NainicaD/Vigil-MD`). Each job
acts as its own service account with only the permissions it needs:

| Service account | Used by | Can |
|---|---|---|
| `vigil-md-ci-publisher` | `chatbot-publish` (publish) | write to `vigil-md-models` |
| `github-ci-deployer` | `chatbot-publish` (deploy) | push images to `vigil-md`, deploy and call `vigil-md`, read `vigil_md_prod` |
| `github-ci-trainer` | `model-training` | run BigQuery jobs, read the label data, publish matching versions |
| `vigil-md-monitor` | `router-monitoring` | read `vigil_md_monitoring`, run queries |
| `vigil-md-chatbot` | Cloud Run at run time | run BigQuery jobs, read `vigil_md_prod` |

## 5. Replication from a fresh environment [§3.4, §7, §8.2]

### 5.1 Prerequisites

- A Google account with access to the project (Owner for the one-time setup; Editor or the
  roles above to deploy). Without Editor, each step needs: Artifact Registry Reader on
  `vigil-md-models` (the matching DAGs download the model, 5.5), Cloud Run Viewer (5.6). Running
  a workflow by hand (5.4) needs write access to the GitHub repository; the settings page of 5.3
  needs admin.
- `gcloud` (Google Cloud CLI), Docker, Git, Python 3.12, Node 22 (for the website tests and a
  build outside Docker). Docker: Docker Desktop on macOS and Windows; on Linux Docker Engine with
  the Compose plugin, and the user in the `docker` group (then log out and in again, or open a
  new SSH session; until then Docker says "permission denied"). Give Docker at least 8 GB of
  memory (the matching backfill needs 12 GB, runbook section 1) and 4 CPUs: on a 2-vCPU VM
  (e2-standard-2) the Airflow health checks time out and the worker shows "unhealthy"; use
  e2-standard-4. On Ubuntu, Python 3.12 also needs the `python3.12-venv` package.
- `gcloud auth login` and `gcloud auth application-default login`. On a machine without a
  browser (a VM), add `--no-launch-browser` to both: open the printed link in a browser on any
  other device, sign in, and paste the code back at the prompt. (`--no-browser` instead needs
  gcloud installed on that other device.) No `gcloud config set project` is needed: the commands
  here pass `--project`.

Check the clone: the tests as CI runs them (`.github/workflows/tests.yml`), from the repository
root, each Python part in its own virtual environment (outside the repository). None should fail;
Google Cloud is mocked, and the Airflow DAG tests run only inside the worker
(`Data-Pipeline/README.md`, Quickstart). On a clean clone about 90 pipeline tests skip (89 on
2026-12-05): they need the DVC sample data in `Data-Pipeline/data/interim/` (`dvc pull`) or Airflow.

```bash
python3.12 -m venv ~/venvs/vigil-pipeline
~/venvs/vigil-pipeline/bin/pip install -r Data-Pipeline/requirements.txt
(cd Data-Pipeline && ~/venvs/vigil-pipeline/bin/pytest -q -rs)

python3.12 -m venv ~/venvs/vigil-chatbot
~/venvs/vigil-chatbot/bin/pip install -r Model-Development/chatbot/requirements.txt
(cd Model-Development/chatbot && ~/venvs/vigil-chatbot/bin/pytest -q -rs)

(cd Web-App/frontend && npm ci && npm run lint && npm run typecheck && npm test && VITE_USE_MOCKS=false VITE_API_BASE_URL=/api npm run build)
```

A few chatbot tests skip without the router model and PyTorch (`-rs` lists them); CI also retrains
the router and runs the ONNX check, which a clone check does not need.

### 5.2 One-time Google Cloud setup (already done for this project)

For this project nothing needs to be run. To deploy in another project, replace the project id and
number, then run these as an Owner. The commands for the accounts below were reconstructed on
2026-11-30 from this project's current settings (read with `gcloud ... describe` and
`get-iam-policy`); the deploy and training accounts have their own documented setup.

```bash
P=vigil-md-1792696816; N=292904548224; REPO=NainicaD/Vigil-MD; R=us-central1
gcloud services enable run.googleapis.com artifactregistry.googleapis.com bigquery.googleapis.com \
  iamcredentials.googleapis.com sts.googleapis.com logging.googleapis.com monitoring.googleapis.com --project $P

# registries: website images, and the models
gcloud artifacts repositories create vigil-md --repository-format=docker --location $R --project $P
gcloud artifacts repositories create vigil-md-models --repository-format=generic --location $R --project $P

# GitHub sign-in without keys: pool "github", provider "vigil-md-repo", this repository only
gcloud iam workload-identity-pools create github --location global --project $P
gcloud iam workload-identity-pools providers create-oidc vigil-md-repo --workload-identity-pool github \
  --location global --project $P --issuer-uri https://token.actions.githubusercontent.com \
  --attribute-mapping "google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
  --attribute-condition "assertion.repository=='$REPO'"
GH="principalSet://iam.googleapis.com/projects/$N/locations/global/workloadIdentityPools/github/attribute.repository/$REPO"

# runtime account of the service: run queries, read vigil_md_prod
gcloud iam service-accounts create vigil-md-chatbot --project $P
gcloud projects add-iam-policy-binding $P --member serviceAccount:vigil-md-chatbot@$P.iam.gserviceaccount.com \
  --role roles/bigquery.jobUser --condition=None
bq query --use_legacy_sql=false "GRANT \`roles/bigquery.dataViewer\` ON SCHEMA \`$P.vigil_md_prod\` TO \"serviceAccount:vigil-md-chatbot@$P.iam.gserviceaccount.com\""

# publish account (chatbot-publish): write models only
gcloud iam service-accounts create vigil-md-ci-publisher --project $P
gcloud artifacts repositories add-iam-policy-binding vigil-md-models --location $R --project $P \
  --member serviceAccount:vigil-md-ci-publisher@$P.iam.gserviceaccount.com --role roles/artifactregistry.writer
gcloud iam service-accounts add-iam-policy-binding vigil-md-ci-publisher@$P.iam.gserviceaccount.com --project $P \
  --role roles/iam.workloadIdentityUser --member "$GH"

# monitoring account (router-monitoring): run queries, read vigil_md_monitoring
gcloud iam service-accounts create vigil-md-monitor --project $P
gcloud projects add-iam-policy-binding $P --member serviceAccount:vigil-md-monitor@$P.iam.gserviceaccount.com \
  --role roles/bigquery.jobUser --condition=None
gcloud iam service-accounts add-iam-policy-binding vigil-md-monitor@$P.iam.gserviceaccount.com --project $P \
  --role roles/iam.workloadIdentityUser --member "$GH"

# router events from Cloud Run into BigQuery (dataset vigil_md_monitoring, partitioned tables)
bq mk --dataset --location US $P:vigil_md_monitoring
gcloud logging sinks create vigil-md-monitoring-events bigquery.googleapis.com/projects/$P/datasets/vigil_md_monitoring \
  --project $P --use-partitioned-tables \
  --log-filter 'resource.type="cloud_run_revision" AND resource.labels.service_name="vigil-md" AND jsonPayload.event=("router_decision" OR "startup")'
```

User accounts: a private bucket (history deleted after 15 days by
[`users-bucket-lifecycle.json`](users-bucket-lifecycle.json), no soft delete, so a deletion is
final), and the login signing key in Secret Manager. In this project the bucket, the 15-day
lifecycle rule, soft delete off, the secret and its accessor grant, and Storage Object User were
all set up and checked on 30 Nov 2026 (Object Creator and Viewer cannot delete). To set them up in
another project:

```bash
B=gs://$P-users; SA=serviceAccount:vigil-md-chatbot@$P.iam.gserviceaccount.com
gcloud storage buckets create $B --location $R --project $P --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets update $B --lifecycle-file=Deployment/users-bucket-lifecycle.json --clear-soft-delete
gcloud storage buckets add-iam-policy-binding $B --member $SA --role roles/storage.objectUser
gcloud services enable secretmanager.googleapis.com --project $P
python3 -c "import secrets; print(secrets.token_urlsafe(48))" | gcloud secrets create vigil-jwt-secret --project $P --data-file=-
gcloud secrets add-iam-policy-binding vigil-jwt-secret --project $P --member $SA --role roles/secretmanager.secretAccessor
```

Watchlist e-mails (the confirmation link and the weekly digest, `api/watchlist.py`,
`api/digest.py`): Gmail SMTP secrets and a Cloud Scheduler job that starts the Cloud Run job
`vigil-md-digest` on Wednesdays (04:00 New York time). The service and the job read the two secrets, and a deploy that
names a missing secret fails, so they must exist before the first deploy with the watchlist. In
this project both were created on 1 Dec 2026 (a Gmail account used only for the site, accessor
only for the runtime account) and a test e-mail was sent with them.

**The secrets** (in another project, or to change the sending account). The sender is a Gmail
app password, not the account password: it needs 2-Step Verification on the account, and a
brand-new account may refuse to create one ("There was an error generating your app password")
for a while. `read -s` keeps the password out of the screen and the shell history:

```bash
read -r  "U?Gmail address: "
read -rs "PW?App password (no spaces): "; echo
printf '%s' "$U"  | gcloud secrets create vigil-smtp-user     --project $P --data-file=-
printf '%s' "$PW" | gcloud secrets create vigil-smtp-password --project $P --data-file=-
unset PW
for s in vigil-smtp-user vigil-smtp-password; do
  gcloud secrets add-iam-policy-binding $s --project $P --member $SA --role roles/secretmanager.secretAccessor
done
# Test: sends one e-mail with the site's mail code (from Model-Development/chatbot, vigil env)
SMTP_USER=$(gcloud secrets versions access latest --secret vigil-smtp-user --project $P) \
SMTP_PASSWORD=$(gcloud secrets versions access latest --secret vigil-smtp-password --project $P) \
python -c "from api import mail; mail.send(mail.message('<your address>', 'Vigil MD test', '<p>SMTP works.</p>', 'SMTP works.'))"
```

No output means Gmail took it (a new sender often lands in spam at first). `SMTPServerDisconnected:
Connection unexpectedly closed` at `smtp.login` went away here once the app password was entered
again: add a new version (`printf '%s' "$PW" | gcloud secrets versions add vigil-smtp-password --project $P
--data-file=-` after `read -rs PW`), test again, then `gcloud secrets versions disable <old>
--secret vigil-smtp-password --project $P`. The service and job read `:latest`: the job gets a
new version at its next run; for the website, deploy a new revision to be sure it is used.

**The schedule.** CI creates and updates the job itself, but only on a deploy without
`Model-Development/chatbot/deployment/HOLD` (the `HOLD`-removal deploy at the latest): the
`run.invoker` grant below fails until the job exists. Then, once by hand:

```bash
# Wednesdays 04:00 New York time; the scheduler calls the job's :run with the runtime account
gcloud services enable cloudscheduler.googleapis.com --project $P
gcloud run jobs add-iam-policy-binding vigil-md-digest --region $R --project $P --member $SA --role roles/run.invoker
gcloud scheduler jobs create http vigil-md-digest-weekly --location $R --project $P \
  --schedule "0 4 * * 3" --time-zone "America/New_York" --http-method POST \
  --uri "https://run.googleapis.com/v2/projects/$P/locations/$R/jobs/vigil-md-digest:run" \
  --oauth-service-account-email vigil-md-chatbot@$P.iam.gserviceaccount.com
# Test now, instead of waiting for Wednesday; the log says how many were sent
gcloud run jobs execute vigil-md-digest --region $R --project $P --wait
```

Cost at this size is about $0: Cloud Scheduler gives 3 jobs a month free per billing account, a
run of a few minutes is inside Cloud Run's monthly free CPU and memory, and a weekly run's two
BigQuery queries (a few more after a failed run) bill the 10 MB minimum each (it stops at
`VIGIL_DIGEST_MAX_GB`, 1 GB). Gmail
allows about 500 messages a day. "New this week" reads `entity_reports.first_loaded_at` and
`entity_recalls.first_loaded_at`: rebuild the summary tables once after this change
(`build_summaries.py`), or the job fails until the next MAUDE and recall loads rebuild them.

Then give the sink's writer account (printed by the last command) WRITER on `vigil_md_monitoring`,
and `vigil-md-monitor` READER on it (console: dataset → Sharing → Permissions, or `bq update`).
The deploy account `github-ci-deployer`: chatbot README,
["Deployment (Cloud Run)"](../Model-Development/chatbot/README.md#deployment-cloud-run), "Automatic deploy".
The training account `github-ci-trainer`:
[matching CI setup](../Model-Development/matching/docs/CI_CD.md#3-one-time-gcp-setup-done-2026-11-13).
Public access, the BigQuery quota, a budget and the uptime check:
[`deployment/public_access.sh`](../Model-Development/chatbot/deployment/README.md).

### 5.3 GitHub repository settings

Settings → Secrets and variables → Actions (names only; values are not stored here):

- **Variables:** `GCP_WIF_PROVIDER`, `GCP_PUBLISH_SA`, `GCP_DEPLOY_SA`, `GCP_MONITOR_SA`,
  `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_SERVICE_ACCOUNT`, `GCP_PROJECT_ID`.
- **Secrets** (result e-mails): `SMTP_USER`, `SMTP_PASSWORD` (a Gmail app password, `github-actions`,
  of the digest's Gmail account), `ALERT_EMAIL_TO`. Set on 2026-12-04; before that they were missing,
  so the training-result and drift e-mails were skipped (the runs only logged "e-mail skipped").
  Airflow sends from the same account with its own app password (`AIRFLOW__SMTP__*` in `.env`).

A workflow whose variables are missing says so on its run page and skips the steps that need
them.

### 5.4 Deploy

- **Automatic:** merge a pull request into `main`. `chatbot-publish` and, for matching changes,
  `model-training` run on their own (section 4).
- **Same code, fresh search index:** delete the cache entry `search-index-vigil_md_prod-…-<week>`
  (Actions → Caches), then Actions → `chatbot-publish` → Run workflow on `main` (about 0.2 GB of
  BigQuery for the index).
- **By hand** (the same steps): build, push and `gcloud run deploy` as in the chatbot README,
  ["Deployment (Cloud Run)"](../Model-Development/chatbot/README.md#deployment-cloud-run).
  Do not add `--no-allow-unauthenticated` (or `--allow-unauthenticated`) to a deploy of the
  existing service: those flags change who may call it. Without them a deploy leaves access as
  it is.

### 5.5 The Airflow stack for matching

From the repository root: copy `.env.example` to `.env` and fill it in, `docker compose up -d`,
create the pools, unpause the DAGs. Step by step:
[matching runbook](../Data-Pipeline/docs/MATCHING_RUNBOOK.md), sections 1 to 5.

- In `.env` only `AIRFLOW_UID` must be set (Linux: the output of `id -u`). The SMTP lines and
  `VIGIL_GITHUB_TOKEN` are optional: without them e-mails and retraining triggers are skipped
  with a warning, so a new machine needs no secrets.
- **Unpause the DAGs on one machine only**, the one that runs the pipeline (today Nainica's
  laptop). Every DAG starts paused on a new machine (`vigil_md_matching_check` too, since
  2026-12-06); on any other machine leave them paused. Two machines would write the same prod
  tables and pay for every run twice (runbook section 5). Check that all show `is_paused` True:

  ```bash
  docker compose exec airflow-worker airflow dags list
  ```

### 5.6 Verify

```bash
U=$(gcloud run services describe vigil-md --region us-central1 --project vigil-md-1792696816 --format='value(status.url)')
curl -H "Authorization: Bearer $(gcloud auth print-identity-token)" $U/api/health
```

Expected: `"status":"ok"`, `"dataset":"vigil_md_prod"`, `"accounts":true` and the router version
just published (`model_version`). The service is public, so `curl $U/api/health` works without the token too.
`$U` is the service's `….a.run.app` address; Cloud Run gives each service a second one,
`https://vigil-md-292904548224.us-central1.run.app`, and both reach the same service.
Then open the site (https://vigil-md-292904548224.us-central1.run.app): a search, a device page,
a question to the assistant and one download. For matching: the `sync_bundle` log of the next DAG
run names the bundle in use. On a machine whose DAGs stay paused, run that one task instead (no DAG
run is kept; it reads Artifact Registry only, downloads about 7 MB the first time, and uses no
BigQuery):

```bash
docker compose exec airflow-worker airflow tasks test vigil_md_matching sync_bundle
```

Expected near the end, with the version in use (v1.1.3 on 2026-12-05):
`bundle matching-same-device-v1.1.3 is on disk and intact` (the first time: its download and check),
then `Returned value was: {... 'version': 'v1.1.3' ...}`. Checked on 2026-12-05 (Airflow 3.3.2,
about 7 s).

### 5.7 Roll back

- **Chatbot:** move traffic to an earlier revision
  (`gcloud run services update-traffic vigil-md --to-revisions <revision>=100 …`), and commit
  `Model-Development/chatbot/deployment/HOLD` so the next merge does not undo it.
- **Matching:** set the Airflow Variable `vigil_md_matching_bundle` to the earlier bundle's folder
  (runbook section 3); delete it to follow the newest model again.

## 6. Monitoring [§5.1, §5.2, §6.5, §8.5]

### 6.1 Router

- Each answer writes one event with numbers and labels only, never the question text
  (`api/events.py`). The log sink copies them to BigQuery.
- `router-monitoring.yml` compares the last 7 days with the router's baseline
  (`monitoring/baseline.json`): label mix, refusal and unclear shares, top-score and
  unknown-word distributions (PSI). Limits in `monitoring/thresholds.json`: PSI 0.1 warns,
  0.25 is drift; shares 0.10 to 0.15; at least 200 events.

### 6.2 Matching

- **Model decay:** the weekly check measures precision against the UDI links that exist
  (slices by manufacturer, product code, event type), with Kibana dashboards and alert rules.
- **Data shift:** `matching-monitoring.yml` compares new MAUDE rows with the training-time
  baseline (`monitor/thresholds.json`: rates 0.03 warn / 0.05 drift; PSI 0.1 / 0.25; at least
  5,000 rows), and Airflow checks the score distribution (PSI).

### 6.3 Service

- Cloud Run metrics (requests, latency, instances, CPU, memory) in Cloud Monitoring.
- Uptime check "vigil-md health" on `/api/health` every 5 minutes, with the alert policy
  "vigil-md uptime check failing" (e-mail channel "Vigil MD alerts").
- BigQuery: the project's daily query quota (`deployment/public_access.sh quota`).
- Budget: "vigil-md credits" ($40, e-mails at 25, 50 and 75%), set in the Cloud console.
  `public_access.sh budget` creates one from the command line; it needs the Cloud Billing Budget API.

## 7. Retraining [§5.3, §5.4, §8.6]

| Model | Threshold | What happens |
|---|---|---|
| Matching | precision below 0.90, or score drift (PSI) above 0.2 (Airflow) | the DAG starts `model-training` with fresh features and `publish=true` |
| Matching | data drift (`matching-monitoring.yml`) | starts `model-training` with fresh features and `publish=true` |
| Router | drift (`router-monitoring.yml`) | the run fails and opens one issue "Router drift detected" with the report and a retraining checklist |

Both matching triggers share one cooldown: at most one retraining run per 7 days (they count the
same manual runs of `model-training`). A started matching run pulls the current data, retrains,
validates on the hand labels and the gate, and publishes only a model that passes; otherwise the
champion stays. Airflow then takes a
published model into use. The router is retrained by a person on purpose: its training data are
generated questions and its test set is hand-written, so new traffic needs review before it
becomes training data.

### 7.1 Validation: the live test of 3 Dec 2026

The matching loop ran once end to end on `vigil_md_dev`, with the test package
`matching-same-device-test` so that prod could not change (how to repeat it:
[`MATCHING_RUNBOOK.md`](../Data-Pipeline/docs/MATCHING_RUNBOOK.md) section 8b).

| Step | What happened |
|---|---|
| Trigger | `vigil_md_matching_check` with `retrain_precision` 1.0 (dev measured 0.992) started `model-training` |
| Run | [`model-training` run 47169233059](https://github.com/NainicaD/Vigil-MD/actions/runs/47169233059), 3 Dec, commit `bcb7c0f`: jobs `test`, `smoke-train` and `train` succeeded |
| Fresh data | features rebuilt from current PROD; labels stay `label_set_v2` (new labels need a human review) |
| Training | released recipe `xgb_no_match_kind`: test precision 0.9925, recall 0.9654 |
| Validation | the gate passed every check |
| Publish | `matching-same-device-test` v0.0.1 uploaded with `champion_metrics.json`, annotated with the commit and the MLflow run |
| Taken into use | `sync_bundle`, run by hand for the test package, downloaded v0.0.1 with its `champion_metrics.json`; the bundle prod uses did not change |

What this test does not show:
- **The gate compared with the committed v1.1.0 numbers**, not with a registry version: the test
  package had no `champion_metrics.json` yet. A second test run would read v0.0.1's file.
- **No better model**: the retrained `model.json` and `tfidf.pkl` are byte-identical to v1.1.3
  (same labels and recipe). The run shows the loop works and the training is reproducible, not
  an improvement.
- **The rejection path did not run live** (the gate passed). It is covered by unit tests in
  `Model-Development/matching/tests/test_gate.py`: the gate fails on a broken floor, a model worse
  than the champion, a bias gap or a different IE gate, and
  `test_publish_refuses_when_the_gate_did_not_pass` checks that nothing is published then.

## 8. Notifications [§5.5]

Alert e-mails (Airflow, `model-training`, `matching-monitoring`) come from the sender name **Vigil MD Alerts**; the weekly digest comes from **Vigil MD**.

| When | Who is told, how |
|---|---|
| Matching retraining started | e-mail from Airflow (`VIGIL_ALERT_EMAIL_TO`); a run skipped by the cooldown is logged to ELK only |
| Matching training result (published, champion kept, no change, failed) | e-mail from `model-training` (`ci/notify.py`) |
| Matching data drift (started, cooldown or simulated) | e-mail from `matching-monitoring.yml` (`ci/drift_email.py`) and the failed-run e-mail |
| A new matching model taken into use, or the registry unreachable (the bundle in use is kept) | e-mail from `sync_bundle` |
| Router drift | GitHub issue and the failed-run e-mail |
| A failed task or workflow run | Airflow failure e-mail; GitHub e-mails the person who pushed |
| The site's health check fails | Cloud Monitoring alert e-mail |
| A user's watchlist has new reports or recalls (weekly, Wednesdays 04:00 New York time) | e-mail to the user's confirmed address from the `vigil-md-digest` job, with a PDF of at most 20 pages; nothing new, no e-mail |

## 9. Environment configuration [§6.4]

| File | For |
|---|---|
| [`docker-compose.yaml`](../docker-compose.yaml) | the Airflow stack (Postgres, Redis, scheduler, worker, …) |
| [`docker-compose.elk.yml`](../docker-compose.elk.yml) | ELK (Elasticsearch, Logstash, Kibana, Filebeat, Metricbeat) |
| [`.env.example`](../.env.example) | settings and alert e-mail for the Airflow stack (copy to `.env`, never commit it) |
| [`Model-Development/chatbot/Dockerfile`](../Model-Development/chatbot/Dockerfile), [`.dockerignore`](../.dockerignore) | the website and API image |
| `Model-Development/chatbot/requirements-serve.txt`, `requirements.txt`, `requirements-tf.txt` | the image, CI and router training (pinned versions) |
| [`Model-Development/chatbot/deployment/.env.example`](../Model-Development/chatbot/deployment/.env.example) | settings for `public_access.sh` |

## 10. Load testing

[`Load-Testing/`](Load-Testing/README.md): a Locust test of the website and API on a temporary
copy of the service (0 to 2 instances, 1 vCPU, 2 GiB, 20 requests per instance, 60 s timeout).

| Measure | 30 Nov | 3 Dec |
|---|---|---|
| Visitors carried (search and recall finder p95 under 1 s) | about 60 | about 40 |
| CPU at high load | 95 to 97 % | 93 to 96 % |
| Largest Excel file (all recalls) alone | 18 s | 19.3 s |
| 3 of those files during 50 visitors | up to 18.3 s | all 3 timed out (504) |
| Peak memory | 54 % of 2 GiB | 89 % |
| Cold start plus that file | 43.6 s | 57.4 s |

CPU, not memory, is the limit in normal use. The first run found a bug, since fixed: all API
threads shared one connection to the search index. Why the site got slower between the two days
is open ([`ISSUES.md`](../ISSUES.md)).

### 10.1 Scaling: horizontal, not vertical (decided 2026-12-04)

- **Horizontal (more instances) helps now, without code changes.** Each instance adds a full CPU.
  The load test hit the maximum of 2 instances, not the autoscaler (CPU far above the target).
- **Vertical (more CPU per instance) does not help yet.** The API is one Python process per
  instance (`uvicorn`, no `--workers`), and building Excel files is pure Python, so a second CPU
  would mostly idle, and Cloud Run would read the instance as half busy and not add instances.
  Using 2 CPUs needs 2 processes per instance, which doubles the in-memory rate limits and
  caches and needs more memory and a new load test.
- **Done on 2026-12-04:** Excel files hold at most 30,000 rows (about 10 s to build, so 3 at once
  on one CPU stay under 60 s); the website warns above 10,000 rows; the deploy sets a CPU target of
  50 % (Cloud Run's default is 60 %), so a second instance starts sooner.
- **Demo days (7 and 8 Dec), set by hand after the last deploy:** min 2, max 4 instances, 3 GiB,
  raised per-address limits; traffic must then be moved to the new revision (it is pinned). Every
  deploy resets these values, so nothing is merged on those days. About $0.86 a day per warm
  3 GiB instance at published rates.
- **After the demo:** find the cause of the slowdown; build the all-recalls file in advance;
  stop building a file once its request timed out; a separate service for downloads if they
  still slow the answers; only then test 2 CPUs with 2 processes per instance.

## 11. Costs and limits

- Cloud Run scales to zero, so idle time costs nothing; the first visitor after a quiet period
  waits for a cold start (warm-up about 16 to 20 s on 30 Nov). The uptime check calls the service
  every 5 minutes, which often keeps an instance warm. `--min-instances 1` removes the cold start
  for about $0.65 a day.
- BigQuery: 0.25 GB per question, a daily project quota, and the 2-instance maximum bound what
  visitors can spend. A matching retrain reads about 0.6 GB; re-scoring PROD with a new
  matching model up to about 18 GB.

## 12. Open issues

Open issues, pending work and known limitations of the deployment are tracked in
[`ISSUES.md`](../ISSUES.md) at the repository root.
