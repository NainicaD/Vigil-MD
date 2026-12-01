# Chatbot public access — runbook

`public_access.sh` controls whether the `vigil-md` Cloud Run service is reachable from the
internet, and the BigQuery ceiling that bounds what that costs.

Run everything from this directory:

```bash
cd Model-Development/chatbot/deployment
```

> **`publish` makes the service callable by anyone on the internet, with no credentials.**
> Every route becomes public, including the export routes. `rollback` undoes it in seconds.

## Before you touch anything

```bash
./public_access.sh status
```

Read-only. Prints the service URL, ingress setting, who currently holds `roles/run.invoker`, and
the effective BigQuery daily query quota.

Any subcommand accepts `--print-only`, which prints the exact `gcloud` calls and makes none:

```bash
./public_access.sh publish --print-only
./public_access.sh quota --print-only
```

Use it before running anything for real, and when you want a teammate to review what a command
will do. This is the same `--print-only` contract the warehouse scripts use.

## The daily quota is the thing that caps the bill

The project has a BigQuery custom quota on query usage per day. It is **proactive** — a query that
would exceed the remaining allowance is refused rather than cut off part-way — so it is a real
ceiling, not an alarm.

```bash
./public_access.sh quota                 # show the current value
./public_access.sh quota --set 102400    # 102400 MB = 100 GiB/day
```

Current value is **52429 MB/day (~51 GiB)**, which caps BigQuery spend near **$10/month worst
case**.

**Know the tradeoff before going public.** At `VIGIL_MAX_GB_PER_QUESTION=0.25`, ~51 GiB/day is
roughly **200 questions per day**. Once the quota is spent, BigQuery refuses queries for everyone
until midnight Pacific — the app stays up but answers stop. That is deliberate: a bounded outage
beats an unbounded bill. If that ceiling is too low, raise it *before* publishing, because
**lowering a quota takes minutes but raising one goes through Google's approval process.**

**The quota is per project, not per service.** The Airflow pipeline (loads, staging, merge) and the
matching jobs use the same daily allowance. When visitors use it up, those jobs fail with a quota
error until midnight Pacific too. Before publishing, check what the pipeline used on recent days;
do not publish on a day with a large load or a matching re-score.

## Budget alert

```bash
./public_access.sh budget                # $25/month, alerts at 50% and 90%
./public_access.sh budget --amount 50
```

Needs `roles/billing.costsManager` on the billing account. If it fails with `PERMISSION_DENIED`,
the script prints the exact grant command. This is a backstop for non-BigQuery spend (Cloud Run,
egress, storage) — the quota above already covers BigQuery.

## Going public

```bash
./public_access.sh publish
```

Asks you to type the service name to confirm. `--yes` skips the prompt — use it only in automation
that already got a human decision. The command is idempotent: run it twice and the second run
reports that nothing needed doing.

Verify:

```bash
./public_access.sh status
curl -s -o /dev/null -w '%{http_code}\n' "$(gcloud run services describe vigil-md \
  --region us-central1 --project vigil-md-1792696816 --format='value(status.url)')/api/health"
```

Expect `200` with no auth token. Then watch BigQuery bytes scanned for the first 24 hours.

## Rolling back

```bash
./public_access.sh rollback
```

Removes `allUsers` from the invoker role. Takes effect in seconds. Also idempotent.

## Uptime check

```bash
./public_access.sh uptime              # list what exists
./public_access.sh uptime --create     # create it (needs VIGIL_ALERT_EMAIL in .env)
```

`--create` does five things: makes sure the Cloud Monitoring service agent exists, grants it
`roles/run.invoker`, creates the check, creates an e-mail notification channel, and creates the
alert policy from `uptime-alert-policy.json`.

The first step matters in a project that has never used Monitoring. Google creates a service
agent only on first use, so the grant fails with `Service account ... does not exist` until
something asks for it. `gcloud beta services identity create` asks, is safe to repeat, and reports
the agent's real address. If you see that error, it is **not** an IAM condition problem — ignore
gcloud's suggestion to run `lint-condition`, which it prints after any failed binding.

It checks `https://<service>/api/health` every 5 minutes from several regions, with a 60-second
timeout and a content match on `"status": "ok"`. The matcher matters: it catches a process that
answers 200 while the index or the router is broken.

**Three things to know.**

1. **It works while the service is private.** `--service-agent-auth=oidc-token` makes Cloud
   Monitoring send an identity token. That is why the service agent needs the invoker role, and
   why `status` lists it as an invoker. Seeing it there does **not** mean the service is public —
   only `allUsers` means that.
2. **It costs nothing from the BigQuery quota.** `/api/health` runs no query. It is also the one
   route with no rate limit, so repeated checks will not trip a 429.
3. **The service will rarely scale to zero.** Checks every 5 minutes keep a container warm. Under
   request-based billing idle instances are not charged and each check is a few milliseconds of
   CPU, so the cost is negligible — and the 25-40 second cold start mostly stops affecting real
   visitors. That is a benefit, but it is a change in behaviour.

The alert fires when the check fails from **more than one region** for 5 minutes. A single region
failing is usually the checker, not the service, so it does not alert. `REDUCE_COUNT_FALSE` counts
the failing regions and the threshold is "greater than 1".

### Confirm it actually works

Creating a check is not the same as having monitoring. Check both halves:

```bash
gcloud monitoring uptime list-configs --project vigil-md-1792696816
```

Then open Cloud Monitoring and confirm the check reports **green from every region** within two
periods (10 minutes). A first run against a cold instance is the real test of the 60-second
timeout.

To prove the alert path, remove the invoker grant from the monitoring service agent, wait for the
check to fail, and confirm the mail arrives. Then restore the grant. An alert policy that never
fires looks exactly like a healthy service, so this step is worth the trouble once.

### Remove it

```bash
gcloud monitoring uptime delete CHECK_ID --project vigil-md-1792696816
gcloud alpha monitoring policies delete POLICY_ID --project vigil-md-1792696816
```

## Cloud Trace storage

Trace data needs a `_Trace` observability bucket. Google normally creates one the first time trace
data arrives — but **not for Cloud Run, App Engine or Cloud Run functions**, which are documented
exceptions. So this project needed it created by hand, once:

```bash
gcloud services enable observability.googleapis.com --project vigil-md-1792696816
gcloud observability buckets create _Trace --location=us-central1 --project vigil-md-1792696816
```

`--location=global` is rejected outright: *"Observability buckets may not be created in the global
location."* Use the service's region.

**Where to actually look at traces: Logs Explorer, not the Cloud Trace pages.** Cloud Run assigns a
trace id to every request and writes it to the request log, so you can follow a request there. The
Cloud Trace span pages stay empty for this service — Cloud Run emits no spans without
instrumentation in the app, and we deliberately did not add OpenTelemetry, because its gRPC
exporter pulls `grpcio` into an image that is already 712 MB with a 25-40 second cold start.

This is live project state, not code. Nothing in this repo creates it, and a rebuilt project will
need these two commands again.

## Rolling back a bad deploy safely

**A traffic rollback on its own does not survive.** `chatbot-publish.yml` promotes every successful
deploy to 100% traffic with no human gate, so the next merge to `main` that touches
`Model-Development/chatbot/**` will re-ship whatever you rolled back from.

Do it in this order. Step 1 is the urgent one and needs only Cloud Run permissions:

```bash
# 1. Move traffic back. Immediate.
gcloud run services update-traffic vigil-md --to-revisions REVISION=100 \
  --region us-central1 --project vigil-md-1792696816

# 2. Stop the next merge undoing it: commit a HOLD file saying why.
printf 'Rolled back to REVISION on YYYY-MM-DD: <what broke>\n' \
  > Model-Development/chatbot/deployment/HOLD
# commit and push it

# 3. Fix forward and merge as usual. CI keeps building, deploying and smoke-testing
#    each revision - it just leaves traffic alone, and the tag URLs stay reachable.

# 4. Release: delete HOLD and merge. That merge promotes as normal.
```

`./public_access.sh status` shows whether a hold is set, and every held CI run prints a warning
plus a summary naming the revision it built and its tag URL.

Two things that are easy to miss:

- **Deleting `HOLD` is a deploy decision.** A merge that removes it promotes on the next run.
  Reviewers should treat it as such.
- **A rollback also rolls back the search index.** The SQLite index is baked into the image at
  build time, so moving to an older revision moves the data snapshot with it.

To list revisions you can roll back to:

```bash
gcloud run revisions list --service vigil-md --region us-central1 \
  --project vigil-md-1792696816 --format="table(metadata.name, status.conditions[0].lastTransitionTime)"
```

## Verify with curl, not the browser

**The frontend registers a service worker.** It caches the app shell and serves it with no network
request at all, so the site keeps loading normally in your browser long after the service has gone
private. Incognito does not help: all incognito windows share one session, and the worker is
registered within it.

This has already caused one false alarm — the site appeared public after a correct rollback.

Always check with:

```bash
curl -sI 'https://vigil-md-dzkyxiwfvq-uc.a.run.app/api/health' | head -3
```

`HTTP/2 403` with `server: Google Frontend` means the service is private: Google rejects the
request before it reaches the container. `200` means it is public.

A browser can never authenticate to a private Cloud Run service — that needs a `Bearer` identity
token, which browsers do not send. So a page that renders while curl returns 403 is being served
from your machine, not from Cloud Run.

To clear it in Chrome: DevTools → Application → Service Workers → **Unregister**, then hard-reload.

## Configuration

**This repository is public.** Before running anything:

```bash
cp .env.example .env     # then fill in VIGIL_BILLING_ACCOUNT
```

`.env` is already ignored by the repo's `.gitignore` (any file named `.env`, at any depth), so it
never reaches the public repository. The script sources it automatically.

| Variable | Default | In git? |
|---|---|---|
| `VIGIL_BILLING_ACCOUNT` | **none — required for `budget`** | no, set it in `.env` |
| `VIGIL_PROJECT` | `vigil-md-1792696816` | yes |
| `VIGIL_REGION` | `us-central1` | yes |
| `VIGIL_SERVICE` | `vigil-md` | yes |
| `VIGIL_QUOTA_MB` | `52429` | yes |
| `VIGIL_BUDGET_USD` | `25` | yes |

Only the billing account is withheld. The project, region and service names are **not secrets** —
they already appear in `.github/workflows/`, `.dvc/config` and the pipeline docs, and none of them
grants access to anything. GCP access is controlled by IAM, not by keeping identifiers quiet.
Treating them as secrets would mean scrubbing a dozen committed files for no security gain.

`budget` refuses to run without a billing account rather than falling back to a default, so a
teammate who has not set up `.env` gets a clear error instead of touching the wrong account.

## Permissions each subcommand needs

| Subcommand | Needs |
|---|---|
| `status` | `roles/run.viewer`, and Service Usage read for the quota line |
| `quota` | `roles/serviceusage.serviceUsageAdmin` to change it |
| `budget` | `roles/billing.costsManager` on the billing account |
| `publish` / `rollback` | `roles/run.admin` (or `run.developer` + `iam.serviceAccountUser`) |

## What this does not do

No load balancer, no Cloud Armor, no VPC. The service is published on its `run.app` URL directly.

That means **there is no per-client rate limiting you can trust.** The app's own limiter keys on
the last `X-Forwarded-For` entry (the one Cloud Run adds), but its state is per-process so it
does not hold across instances. Abuse is bounded by the daily quota, not by the limiter — one determined visitor
can exhaust the day's BigQuery allowance for everybody.

The reverse problem: the search limit (60/min) and the question limit (30/min) count per visitor
IP. On shared Wi-Fi (the expo venue) everyone probably shares one public IP and so one budget, and
several people searching at once can get "Too many searches". If that happens, raise
`VIGIL_SEARCH_RATE_LIMIT_PER_MINUTE` for the demo day only.

Fixing that properly means an external Application Load Balancer with Cloud Armor in front,
roughly $18-25/month, plus disabling the default `run.app` URL (otherwise visitors route around
Cloud Armor) and updating the CI smoke test in `.github/workflows/chatbot-publish.yml`. Worth
doing if the URL gets a custom domain or starts seeing real traffic. Not worth it before then.

The data side needs nothing further: BigQuery has no public endpoint, the runtime service account
holds only `bigquery.jobUser` plus READER on `vigil_md_prod`, and `assert_read_only()` rejects any
non-`SELECT` before it runs.
