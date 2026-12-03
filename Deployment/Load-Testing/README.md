# Load testing (Locust)

A one-time load test of the Vigil MD website and API with up to 200 simulated visitors. It
finds how many visitors the Cloud Run settings carry (2 instances × 20 requests, 1 CPU, 2 GiB,
60 s timeout) and what breaks first. It follows Nainica's plan "Vigil MD: one-time load test
(200 visitors)", v3 of 29 Nov 2026. It ran on 30 Nov and again on 3 Dec, after the fixes
(results at the end).

| File | What it is |
|---|---|
| `locustfile.py` | The simulated visitors, one class per run (below), and the load shapes of runs A and C |
| `requirements.txt` | Locust only (`locust==2.47.0`; needs Python 3.11 or newer) |
| `README.md` | How to run each run, the rules and the results |

## Rules

- **Never test the live service `vigil-md`.** Only the temporary service `vigil-md-loadtest`,
  which Nainica deploys from `deployment-pipeline` with all rate limits lifted, and deletes
  the same day.
- **Deploy and delete are Nainica's**, each command with her approval.
- **BigQuery: at most 20 GB for the test day.** Runs A, C and D use no BigQuery. Run B
  (10 visitors) is the only BigQuery run; check its bytes billed right after it, and stop
  BigQuery runs for the day if it is over 15 GB.
- **Stop any run** (Ctrl+C) if errors stay above 20 % for more than a minute: the limit is found.
- **The identity token lives only in an environment variable**, never in a file. It lasts
  about an hour: get a fresh one before each run.
- **Made-up questions only.** The questions in `locustfile.py` were checked against the
  router's test and training sets (`Model-Development/chatbot/data/test/`,
  `data/generated/`): none is in them.
- **Never from GitHub Actions.** Raw results (CSV, HTML) stay outside the repository; only the
  summary numbers go into the tables below.

## Visitors and runs

| Class | Run | Load | Requests |
|---|---|---|---|
| `Smoke` | S1 | 1 visitor, 2 min | every endpoint the runs use, in turn |
| `VisitorA` | A | `VIGIL_RUN=A`: 20 visitors, +20 a minute up to 200, then 200 until 15 min | search 50 %, recall finder 35 %, small filtered exports of the recall finder and the search list (PDF, Excel) 15 %. No device pages, answers or all-records files (they read BigQuery) |
| `VisitorB` | B | 10 visitors, 5 min | search 50 %, device pages 30 %, answers 20 % |
| `ExcelBurst` | C | `VIGIL_RUN=C`, 10 min: the largest Excel file (all recalls, no filters) 1× at 0 s, 3× at 120 s, 5× at 240 s, started together; 50 `VisitorA` from 360 s; 3× again at 420 s | |
| `ColdStart` | D | after 15 min with no requests: 1 largest Excel file, then it stops | |
| `RateLimits` | S5 | local only, normal limits: 10 files (5 allowed) and 35 device pages (30 allowed) in a minute, then it stops | |

- **Every response is checked**, not only its status. A search must return hits and a
  summary, the recall finder rows and a total, a file the right type and not empty, a device
  page its counts, and an answer a status that is not `error` or `budget`.
- **Expected answers get their own names**, so they are not counted as errors:
  - `... 413 expected`: a filter matched more recalls than a PDF holds (1,000). PDF filters
    use class I or III and 1 to 2 years, so these are rare.
  - `... 429 expected`: the rate limits in S5.
- **Wait times:** a visitor waits 2 to 6 s between clicks (about 4 s), as in the plan.
- **Device pages and answers** use the devices, companies and product codes found by the
  visitors' own searches.
- **Repeated requests are cached:** the app keeps up to 2,000 results in memory
  (`VIGIL_RESULT_CACHE`), so a repeated device page or question returns in milliseconds
  without BigQuery. Run B therefore bills less than one query per request.
- **Runs A and C stop by themselves.** Their length comes from the shape, and `-t` is ignored.

## Set-up (once)

Python 3.11 or newer. Keep the environment and the results outside the repository:

```powershell
py -3.12 -m venv $env:USERPROFILE\venv-locust
& $env:USERPROFILE\venv-locust\Scripts\Activate.ps1
pip install -r D:\Vigil-MD\Deployment\Load-Testing\requirements.txt
New-Item -ItemType Directory -Force D:\Vigil-MD-load-results | Out-Null
$R = "D:\Vigil-MD-load-results"
cd D:\Vigil-MD\Deployment\Load-Testing
```

## 1. Local checks (before the cloud runs)

The app from this branch on `vigil_md_dev` (a few MB of BigQuery). Build the dev search
index first if it is older than index version 4 (`python -m device_search.build_index
--dataset vigil_md_dev`, a dry run with `--estimate-only`; about 0.001 GB). In a second
terminal, from `Model-Development/chatbot`:

```powershell
$env:VIGIL_BQ_DATASET = "vigil_md_dev"
# S1: the limits lifted, as on the temporary service
$env:VIGIL_RATE_LIMIT_PER_MINUTE = "100000"; $env:VIGIL_EXPORT_RATE_LIMIT_PER_MINUTE = "100000"; $env:VIGIL_RECORDS_RATE_LIMIT_PER_MINUTE = "100000"
uvicorn api.app:app --port 8000
```

```powershell
locust -f locustfile.py Smoke --headless -u 1 -r 1 -t 2m --host http://127.0.0.1:8000 --csv $R\s1-local --html $R\s1-local.html
```

S5 needs the normal limits and a fresh start: stop the app, remove the three limit
variables (`Remove-Item Env:VIGIL_RATE_LIMIT_PER_MINUTE, Env:VIGIL_EXPORT_RATE_LIMIT_PER_MINUTE, Env:VIGIL_RECORDS_RATE_LIMIT_PER_MINUTE`),
start it again, then:

```powershell
locust -f locustfile.py RateLimits --headless -u 1 -r 1 -t 3m --host http://127.0.0.1:8000 --csv $R\s5-local --html $R\s5-local.html
```

## 2. The test day (29 to 30 Nov 2026; finish before 2 Dec)

Nainica sends the service URL once `vigil-md-loadtest` is up. All DAGs are paused, so the
BigQuery quota is free for the test.

**Health check with your own login.** It must show `model_version` `5d1584bb53b3-4b254b2`
and `dataset` `vigil_md_prod`. A 403 means no access yet: ask Nainica, who grants it on this
service only.

```powershell
$URL = "https://vigil-md-loadtest-....run.app"
$env:VIGIL_ID_TOKEN = gcloud auth print-identity-token
curl.exe -s -H "Authorization: Bearer $env:VIGIL_ID_TOKEN" "$URL/api/health"
```

**Runs, in this order.** Get a fresh token before each one, write down the UTC start and end
times (`(Get-Date).ToUniversalTime()`), and watch the Locust output for errors and for its
warning about high CPU on this laptop (a warning makes the numbers invalid).

```powershell
# S1 on the service: every request must pass before run A (2 min)
$env:VIGIL_ID_TOKEN = gcloud auth print-identity-token
locust -f locustfile.py Smoke --headless -u 1 -r 1 -t 2m --host $URL --csv $R\s1-cloud --html $R\s1-cloud.html

# Run A: 0 -> 200 visitors (15 min, no BigQuery)
$env:VIGIL_ID_TOKEN = gcloud auth print-identity-token
$env:VIGIL_RUN = "A"; locust -f locustfile.py --headless --host $URL --csv $R\run-a --html $R\run-a.html; $env:VIGIL_RUN = ""

# Run B: 10 visitors on the BigQuery pages (5 min, about 10 GB at most)
$env:VIGIL_ID_TOKEN = gcloud auth print-identity-token
locust -f locustfile.py VisitorB --headless -u 10 -r 2 -t 5m --host $URL --csv $R\run-b --html $R\run-b.html

# Run C: largest Excel files (10 min, no BigQuery)
$env:VIGIL_ID_TOKEN = gcloud auth print-identity-token
$env:VIGIL_RUN = "C"; locust -f locustfile.py --headless --host $URL --csv $R\run-c --html $R\run-c.html; $env:VIGIL_RUN = ""

# Run D (optional): first leave the service idle 15 min (no requests at all), then
$env:VIGIL_ID_TOKEN = gcloud auth print-identity-token
locust -f locustfile.py ColdStart --headless -u 1 -r 1 -t 3m --host $URL --csv $R\run-d --html $R\run-d.html
```

**BigQuery bytes billed after run B.** Use the job history in the console, or the query below
with run B's UTC start and end. The temporary and live services use the same service account,
so this includes any live-site queries in that window. The query itself bills about 10 MB.

```powershell
bq query --use_legacy_sql=false --project_id=vigil-md-1792696816 'SELECT ROUND(SUM(total_bytes_billed)/1e9, 3) AS gb_billed, COUNT(*) AS jobs FROM `region-us`.INFORMATION_SCHEMA.JOBS_BY_PROJECT WHERE creation_time BETWEEN TIMESTAMP("2026-11-30 10:00:00") AND TIMESTAMP("2026-11-30 10:06:00") AND user_email = "vigil-md-chatbot@vigil-md-1792696816.iam.gserviceaccount.com"'
```

**Cloud Run metrics** for each run window (console: Cloud Run → `vigil-md-loadtest` →
Metrics): request count by response code (5xx, 429), request latencies, container instance
count, CPU utilization and memory utilization.

**When the last run is done, tell Nainica.** She deletes the service, the test image and her
local build. `gcloud run services list` should then show only `vigil-md`.

## Pass limits

| Measure | Pass limit | Where |
|---|---|---|
| Search, recall finder | p95 under 1 s | Locust CSV |
| Device page | p95 under 5 s | Locust CSV (run B) |
| Chatbot answer | p95 under 10 s | Locust CSV (run B) |
| Small filtered exports | p95 under 10 s | Locust CSV |
| Largest Excel export | no timeout with 3 started together | Locust CSV (run C) |
| Errors | under 1 % of requests, not counting the expected 413s | Locust CSV; 5xx and 429 in Cloud Run metrics |
| Memory | peak under 1.5 GiB per instance | Cloud Run: memory utilization |
| CPU and instances | record, no limit | Cloud Run: CPU utilization, instance count |
| BigQuery | at most 20 GB for the day | job history, bytes billed |
| Visitors carried | record: the visitor count at which p95 first passes a limit | Locust CSV (run A) |

## Results

Measured numbers only; estimates are marked as such.

### Local checks (29 Nov 2026, laptop, `vigil_md_dev`, app from `deployment-pipeline` `8a11b57`)

| Check | Requests | Failures | Notes |
|---|---|---|---|
| S1, limits lifted | 207 (23 of each of 9 endpoints) | 0 | p95: search 92 ms, recall finder 33 ms, exports 180 ms to 1.1 s, device page 2.2 s, answer 4.7 s |
| S5, normal limits | 46 | 0 | files: 5 allowed, then 5 × 429 `rate_limited`; device pages: 30 allowed, then 5 × 429 |

### First test day (30 Nov 2026)

30 Nov 2026, from this laptop. Service: `vigil-md-loadtest`, image `app:loadtest-8a11b57`
(`deployment-pipeline`), router `5d1584bb53b3-4b254b2`, `vigil_md_prod` (index built
2026-11-29 22:58 UTC); 0 to 2 instances, 1 CPU, 2 GiB, 20 requests per instance, 60 s timeout,
rate limits lifted. Locust's numbers; CPU, memory and instances from Cloud Run metrics (p99
across instances, per minute). Locust gave no high-CPU warning in any run.

| Run | UTC start to end | Requests | Errors (%) | Result |
|---|---|---|---|---|
| S1 on the service | 01:06:18 to 01:08:19 | 149 | 0 (0 %) | pass: every endpoint |
| A | 01:08:31 to 01:23:33 | 13,840 | 30 (0.22 %) | about 60 visitors carried; CPU is the limit |
| B | 01:24:41 to 01:29:42 | 721 | 0 (0 %) | pass |
| C | 01:30:10 to 01:40:13 | 2,488 | 3 (0.12 %) | no timeouts, but 3 together take up to 53 s; one wrong file |
| D | 01:55:34 to 01:56:20 | 1 | 0 (0 %) | cold start plus the largest file: 43.6 s, under 60 s |

**Run A** (median of Locust's 10-s windows at each visitor count; ms):

| Visitors | Requests/s | p95 search | p95 recall finder | p95 small exports | Errors | Instances | CPU | Memory |
|---|---|---|---|---|---|---|---|---|
| 20 | 4.2 | 1,700 | 860 | 77 to 2,750 | 9 in the first 2 min | 1 | 42 % | 31 % |
| 40 | 8.0 | 2,600 | 1,700 | 1,400 to 4,000 | | 1 → 2 | 51 % | 33 % |
| 60 | 13.7 | **415** | **610** | 550 to 3,600 | 11 | 2 | 70 % | 33 % |
| 80 | 13.3 | 5,600 | 5,700 | 900 to 5,900 | 2 | 2 | 70 % | 34 % |
| 100 | 17.7 | 4,800 | 5,100 | 4,300 to 6,100 | 3 | 2 | 88 % | 34 % |
| 140 | 17.7 | 6,100 | 6,400 | 4,700 to 7,000 | 2 | 2 | 86 to 96 % | 34 % |
| 200 | 17.4 | 14,000 | 14,000 | 11,000 to 14,000 | 0 | 2 | 96 to 97 % | 34 % |

- **Visitors carried: about 60.** At 60 visitors, search and the recall finder were under
  their 1 s p95. From 80 visitors both were over it, at about 5.5 s, and at 200 at about
  14 s. The first two minutes (20 and 40 visitors) were slower: one instance was starting the
  second.
- **What failed first: CPU.** Throughput stopped at about 15 to 18 requests a second (2
  instances × 1 CPU) from 80 visitors on, while both instances ran at 95 to 97 % CPU. Response
  times then grew with the queue, and the slowest request took 29 s. There were no timeouts
  and no 429s from Cloud Run. Memory stayed at 31 to 35 % of 2 GiB.
- The plan's estimate of about 40 requests a second at 200 visitors assumed 1 s pages. The
  measured limit is less than half of that, because the PDF and Excel files (15 % of requests)
  take most of the CPU.
- **Errors: 30 HTTP 500s (0.22 %), under the 1 % limit**, all between 01:08:42 and 01:13:51
  and none after, even at 200 visitors.
  - Cloud Run's logs show the cause: `sqlite3.InterfaceError: bad parameter or other API
    misuse`, `TypeError: 'NoneType' object is not subscriptable` and an `IndexError`, in
    `/api/search` (`source_summary`) and the recall finder (`count_recalls`, `find_recalls`).
  - All API threads share one SQLite connection to the search index
    (`device_search/search.py`, `DeviceIndex.open`), and Python's `sqlite3` is not safe for
    queries from several threads at once on one connection.
  - The same errors appeared locally with 50 visitors (0.4 %). The fix belongs in a separate
    PR: one connection per thread, or a lock around each query.

**Run B** (10 visitors, 5 min):

| Request | Requests | p50 | p95 | Max | Errors |
|---|---|---|---|---|---|
| Search | 391 | 67 ms | 94 ms | 205 ms | 0 |
| Device page | 218 | 77 ms | 1.3 s | 3.2 s | 0 |
| Answer | 112 | 74 ms | 1.5 s | 2.7 s | 0 |

- Every request was within its limit (search 1 s, device page 5 s, answer 10 s). CPU stayed
  at 3 to 5 %.
- Most device pages and answers are repeats, which the app answers from its result cache, so
  the medians are low. The p95 shows the uncached ones.
- **BigQuery bytes billed, 01:06 to 01:30 UTC (S1 to B): 3.16 GB** in 309 queries, 46 of them
  from BigQuery's cache, and 0.48 GB processed. BigQuery bills at least 10 MB a query. This is
  under the 15 GB stop line, so the BigQuery runs could have continued. The window also holds
  any live-site queries, which use the same service account.

**Run C** (largest Excel file: all 59,705 PROD recalls, 15.9 MB):

| Started together | Requests | Fastest | p50 | Slowest | Timeouts (504) | Peak memory |
|---|---|---|---|---|---|---|
| 1 | 1 | 17.8 s | 17.8 s | 17.8 s | 0 | 38 % |
| 3 | 3 | 33.7 s | 36 s | 52.5 s | 0 | 47 % |
| 5 | 5 | 34.5 s | 39 s | 52.8 s | 0 | 54 % (about 1.1 GiB) |
| 3, with 50 visitors | 3 | see below | | 18.3 s | 0 | 39 % |

- **H1 (exports pile up on one CPU) holds.** One file takes 18 s. Three at once take up to
  53 s, close to the 60 s timeout, because they share one CPU.
  - Five did not time out, because Cloud Run spread them over 2 instances.
  - A third instance is not allowed (`--max-instances 2`). Six or more at once, or 3 on an
    instance that is already busy, would pass 60 s.
- **H2 (an export slows the other pages) holds.** The 50 visitors' search and recall finder
  p95 was 1.25 s before the last burst and 2.0 s during and after it.
- **H3 (memory):** about 1.1 GiB at most with 5 files, under the 1.5 GiB limit.
- **The last burst returned a wrong file.** Started together at 01:37:09 UTC, the three
  requests got:
  - one correct file (15.9 MB in 18 s);
  - one HTTP 500;
  - one **HTTP 200 with a 6.7 KB file in 23 ms**: an almost empty spreadsheet, given as
    success.

  This is the same SQLite connection bug. Here the query read wrong results instead of
  failing, so a visitor got an incomplete file with no error. Locust counted it as a
  success, because its check only tests the file type and that the file is not empty.
- Errors: 3 HTTP 500s (0.12 %), the same SQLite errors.

**Run D** (no requests from 01:40:13 to 01:55:34 UTC, then 1 largest Excel file):

- **43.6 s in Locust and 43.0 s in Cloud Run's log**: HTTP 200, 15.9 MB. That is under the
  60 s timeout by about 16 s.
- The request started a new container. Cloud Run's log shows the server process starting at
  01:55:39 and the app ready at 01:55:54: a warm-up of 15.3 s (opening the bot 8 s, a first
  search 7.3 s). The file itself took about 18 s, as in run C.
- **H4 (cold start plus a heavy request near 60 s) holds, with a 16 s margin.** A slower cold
  start would leave less, or a file built while another runs on the same instance (run C:
  up to 53 s).
- Locust's CSV for this run is empty: `ColdStart` stops Locust right after its request,
  before the CSV is written. The numbers above come from Locust's printed summary and Cloud
  Run's request log.

**BigQuery for the day:** 3.16 GB up to the end of run B (limit 20 GB); runs A, C and D read
none.

## Changes after the first test day

The results above are from the first test day (code of 29 Nov). Changed on 2026-11-30, before
the second test day below:

1. **Run D's CSV:** `ColdStart` waits 5 s before it stops Locust, so the CSV is written.
2. **The file check:** a recall Excel file must hold exactly as many recall rows as
   `/api/recalls` reports for the same filters (its last sheet, read with the standard library);
   one count request per filter set, made after the file so a cold start still falls on the file.
   File sizes are no measure (they compress well when recalls share their texts). PDFs keep the
   type and not-empty checks.
3. **The SQLite connection bug:** fixed in `Model-Development/chatbot/device_search/search.py`:
   each API thread reads the index through its own read-only connection. Checked locally on the
   PROD index (v4, 59,705 recalls) with the limits lifted, 40 `VisitorA` for 2 minutes: before the
   fix 3 failures (500s and dropped connections), after it 0 of 1,237 requests; a 24-thread script
   (1,200 requests) gave 8 errors and one class III Excel file with about half its rows before,
   none after. A unit test reproduces the bug with 16 threads (`tests/test_export.py`).

## Second test day (3 Dec 2026, after the fixes)

The same runs on Cloud Run with the code of 2 Dec: the SQLite fix above, router B and the
changes merged since (#67 to #78). From this laptop, 15:27 to 16:33 UTC. Service:
`vigil-md-loadtest`, revision `vigil-md-loadtest-00002-px6`, production image `app:14c3acd`,
router `55c5e4e448f5-14c3acd`, `vigil_md_prod` (index built 2026-12-02 14:54 UTC); the same
settings as on 30 Nov (0 to 2 instances, 1 CPU, 2 GiB, 20 requests per instance, 60 s timeout,
all four rate limits lifted, 0.25 GB per question). Raw results in
`D:\Vigil-MD-load-results\2026-12-03`. Locust gave no high-CPU warning.

**In short:** the SQLite fix holds (no server errors and no wrong files), but the app is
slower and uses more memory than on 30 Nov. Search and the recall finder carry about 40
visitors instead of 60, the largest Excel file now times out when several run at once, and
memory reached 89 % of 2 GiB. The cause is not known yet (see the end of this section).

| Run | UTC start to end | Requests | Errors | Result |
|---|---|---|---|---|
| S1 on the service | 15:27:06 to 15:29:08 | 114 | 0 | pass: every endpoint, the new file check included |
| A | 15:39:31 to 15:54:35 | 12,582 | 0 | about 40 visitors carried; CPU is the limit |
| B | 15:54:57 to 15:59:58 | 642 | 0 | pass, but answers are slower |
| C | 16:00:54 to 16:10:56 | 1,993 | 6 (0.3 %): six 504 timeouts | fail: largest Excel files time out |
| 25 visitors | 16:11:24 to 16:16:25 | 1,783 | 0 | pass |
| D | 16:31:44 to 16:32:49 | 2 | 0 | 57.4 s, 2.6 s under the timeout |

The first start of run A (15:29:26) was stopped at 15:39:21 and is not counted: the laptop
went into Modern Standby from 15:31:56 to 15:37:34, Locust froze at 80 visitors, and the 68
"failures" when it woke were dropped client connections (status 0). A keep-awake helper
(`SetThreadExecutionState`, no settings changed) ran for every run after that.

The 25-visitor run is the A mix at a fixed count, for the scaling decision:

```powershell
locust -f locustfile.py VisitorA --headless -u 25 -r 5 -t 5m --host $URL --csv $R\run-25 --html $R\run-25.html
```

**30 Nov against 3 Dec**

| Measure | Pass limit | 30 Nov (code of 29 Nov) | 3 Dec (code of 2 Dec) |
|---|---|---|---|
| Visitors carried (search and recall finder p95) | record | about 60 | **about 40** |
| p95 search / recall finder at 60 visitors | 1 s | 0.42 s / 0.61 s | 3.1 s / 3.0 s |
| p95 search / recall finder at 200 visitors | record | 14 s / 14 s | 19 s / 19 s |
| Requests/s at saturation (2 copies) | record | 15 to 18 | 14 to 18 |
| Server errors in run A | under 1 % | 30 HTTP 500s (0.22 %) | **0** |
| Memory under load (run A) | 1.5 GiB (75 %) | 31 to 35 % | 48 % |
| Run B: answer p95 | 10 s | 1.5 s | 6.6 s |
| Run B: device page p95 | 5 s | 1.3 s | 2.1 s |
| Run B: CPU | record | 3 to 5 % | about 20 to 40 % |
| BigQuery billed, S1 to B | 20 GB | 3.16 GB | 2.61 GB |
| Largest Excel file, alone | record | 17.8 s | 19.3 s |
| 3 started together | no timeout | up to 52.5 s | up to 48.8 s |
| 5 started together | record | up to 52.8 s, no timeout | **3 of 5 timed out (504)** |
| 3 with 50 visitors | record | up to 18.3 s | **3 of 3 timed out (504)** |
| Peak memory (run C) | 1.5 GiB (75 %) | 54 % (about 1.1 GiB) | **89 % (about 1.8 GiB)** |
| Wrong files | none | 1 (6.7 KB, HTTP 200) | 0 (row-count check) |
| Cold start plus largest file (run D) | 60 s | 43.6 s | **57.4 s** |
| App warm-up of a new copy | record | 15.3 s | 22.2 s |

Times of the largest Excel file are Cloud Run's (request log). Locust's are up to 18 s longer,
because they include the 15.9 MB download to this laptop.

**Run A** (median of Locust's 10-s windows at each visitor count; ms):

| Visitors | Requests/s | p95 search | p95 recall finder | p95 small exports | Errors | Instances | CPU | Memory |
|---|---|---|---|---|---|---|---|---|
| 20 | 5.0 | 120 | 360 | 120 to 2,700 | 0 | 2 | 22 % | 48 % |
| 40 | 9.4 | **795** | **910** | 580 to 2,800 | 0 | 2 | 70 % | 48 % |
| 60 | 12.1 | 3,100 | 3,000 | 1,200 to 4,100 | 0 | 2 | 77 % | 48 % |
| 80 | 14.9 | 4,350 | 5,400 | 3,100 to 5,500 | 0 | 2 | 83 % | 48 % |
| 100 | 12.5 | 6,800 | 6,300 | 4,900 to 6,300 | 0 | 2 | 94 % | 48 % |
| 140 | 17.5 | 7,400 | 6,800 | 4,200 to 8,300 | 0 | 2 | 93 % | 48 % |
| 200 | 14.2 | 19,000 | 19,000 | 16,000 to 21,000 | 0 | 2 | 93 to 96 % | 48 % |

- **Visitors carried: about 40.** At 40 visitors search and the recall finder were just under
  1 s (0.8 s and 0.9 s); at 60 both were about 3 s. The 25-visitor run confirms the lower
  end: 0 errors, p95 search 0.68 s, recall finder 0.88 s, PDF files up to 5.4 s.
- **CPU is still the limit:** 93 to 96 % on both copies from 100 visitors. The slowest
  request took 38 s; there were no timeouts.
- **No server errors** in 12,582 requests (30 on 30 Nov): the per-thread connections fix the
  SQLite bug under load.
- Cloud Run's per-minute metrics run about a minute behind Locust; each row uses the minute
  after the step started.

**Run B** (10 visitors, 5 min, router B):

| Request | Requests | p50 | p95 | Max | Errors |
|---|---|---|---|---|---|
| Search | 303 | 73 ms | 590 ms | 7.0 s | 0 |
| Device page | 227 | 100 ms | 2.1 s | 8.5 s | 0 |
| Answer | 112 | 400 ms | 6.6 s | 15.8 s | 0 |

- Every p95 is within its limit, but answers are four times slower than on 30 Nov (1.5 s),
  and the slowest took 15.8 s. CPU ran at about 20 to 40 % instead of 3 to 5 %. [`ISSUES.md`](../../ISSUES.md)
  already lists slow two-device answers (8 to 21 s on 2 Dec).
- **BigQuery bytes billed, 15:27 to 16:00:30 UTC (S1 to B): 2.61 GB** in 428 queries, 179 of
  them from BigQuery's cache, 0.025 GB processed; the largest query billed 10.5 MB. The whole
  project billed 2.65 GB that day up to then.

**Run C** (largest Excel file: all 59,705 PROD recalls, 15.9 MB; Cloud Run's times):

| Started together | Finished | Times | Timeouts (504) | Peak memory |
|---|---|---|---|---|
| 1 | 1 | 19.3 s | 0 | 53 % |
| 3 | 3 | 18.0 s, 46.3 s, 48.8 s | 0 | 60 % |
| 5 | 2 | 43.1 s, 44.9 s | 3 | 74 to 87 % |
| 3, with 50 visitors | 0 | | 3 | 89 % (about 1.8 GiB) |

- **H1 (exports pile up on one CPU) holds, and now goes over 60 s.** Of the 5 files, the 2 on
  one copy finished and the 3 on the other all timed out. The last 3 all went to one copy
  that was also serving the 50 visitors, and all timed out.
- **H2 (an export slows the other pages) holds.** The 50 visitors' p95 was 3.0 s for search
  and 3.5 s for the recall finder.
- **H3 (memory) fails: 89 % of 2 GiB, over the 1.5 GiB limit.** A 504 ends the request but
  most likely not the work: the app keeps building a timed-out file, so the 5-file burst was
  probably still using memory when the last 3 started. Not checked in the app's logs.
- No wrong files: every finished file held all 59,705 recall rows.

**Run D** (no requests from 16:16:25 to 16:31:44 UTC, then 1 largest Excel file):

- **57.4 s in Locust and 55.1 s in Cloud Run's log**: HTTP 200, 15.9 MB, 2.6 s under the 60 s
  timeout from this laptop (16 s on 30 Nov).
- Cloud Run started a new copy at 16:31:45.9, the server process at 16:31:53.3 and the app
  was ready at 16:32:15.5: a warm-up of 22.2 s (15.3 s on 30 Nov). The file itself took
  about 25 s after that.
- **H4 (cold start plus a heavy request near 60 s) holds, but only just.** A slightly slower
  start or a busier copy would pass 60 s. Run D's CSV is written now (the 5 s wait works).

**Cause: open.** Between the two days the per-thread connections (#69), router B and the other
merges (#77 model links on PROD, #78 assistant v2) all changed. These runs cannot tell them
apart. A local run of `8a11b57` and `14c3acd` on the same index with the same visitors would;
it is listed in [`ISSUES.md`](../../ISSUES.md), for after the demo days.
