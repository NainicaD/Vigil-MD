# Open issues and pending work

This file lists all open issues, known limitations and pending items for the whole project. The
READMEs describe what is built and how it works; anything still open is listed here.

- Data pipeline issue history (numbered, with fixes): [`Data-Pipeline/docs/issue.md`](Data-Pipeline/docs/issue.md)
- Data pipeline changes: [`Data-Pipeline/CHANGELOG.md`](Data-Pipeline/CHANGELOG.md)

Last reviewed: 2026-12-13.

---

## Open issues

### Data pipeline

| Issue | Effect | Fix idea |
|---|---|---|
| Parallel fetch tasks can overwrite `manifests/manifest_state.json` ([#5](Data-Pipeline/docs/issue.md)) | A lost export date makes the next run fetch again; no data is corrupted | Write with `if_generation_match` and retry |
| One BigQuery load job per file ([#17](Data-Pipeline/docs/issue.md)) | A full load (`vigil_md_full_load`) can exceed the daily query quota; daily MAUDE loads only changed reports | One load job per run ("B") |
| GUDID lists one product line under several labeler names (for example PENTAX, four names) | Its reports become possible matches on several device pages instead of being counted on one | Group site devices across labeler names |
| GUDID lists variants of one product as separate brands ending in a bracketed number (for example "Dexcom G7 GSS", "(1)", "(160)", "(161)") | Each becomes its own site device with its own page and counts; suggested questions skip such names since 3 Dec | Ignore a trailing "(number)" in the device grouping key, together with the labeler grouping above (changes device ids: summary and index rebuild, watchlists checked) |

### Matching model

| Issue | Effect | Fix idea |
|---|---|---|
| The weekly UDI check (s14) measures model groups | Precision per site device, after the possible-match split, is not measured yet | Score s14 per site device |
| Gate rules C1 and M1 were written from the errors they fix, and there is one hand-labelled sheet | The hand-sheet precision (1.000) and the dev UDI-check precision (0.992) are optimistic; on PROD the UDI check measured 0.941 (recall 0.701, 24 Nov) | A second, independent hand-labelled sheet |

### Assistant (router and answers)

| Issue | Effect | Fix idea |
|---|---|---|
| Router B refuses some plain patient wordings | On the held-out set 68 of 136 patient-worded factual questions get the refusal note (86% of them still get the facts); for example "Tell me about the Luna G3 CPAP" | New templates and a fresh test set before the next router change |
| Device-type false-refusal gap is 0.30, above the 0.25 limit | 3 of 10 app/software questions refused; promoted as a documented exception ([`gate.json`](Model-Development/chatbot/query_router/gate.json)) | More app/software templates |
| Device search decides which entries a comparison uses | "AirSense 10" matches third-party filters; "Omnipod 5 vs t:slim X2" resolves to product code QFG | Better splitting of names that contain numbers |
| Answers that query BigQuery for two devices are slow on Cloud Run | 8 to 21 s measured on 2 Dec (comparisons, some device answers) | Check `latency_ms` in the router events; cache or combine the queries |
| Whole-answer evaluation (`answer/evaluate.py`) not re-run with router B | The 87.5% end-to-end figure is from the earlier router | Re-run it |
| Router drift alert (GitHub issue, Dec 2026): question words PSI 2.10, refusal share 0.34 → 0.13 | The drift baseline is the hand-written test set (36% advice questions), not real traffic, so normal short questions look like drift | Real-traffic baseline built on 2026-12-13 (274 events, 28 days, approved model 15): replace `monitoring/baseline.json` on `main`, then close the issue. Rebuild again after the next router goes live (200 of its events) |
| The router is not retrained automatically (by design) | Router drift opens a GitHub issue for review instead | None planned: real questions need a human review before they become training data |

### Website, accounts and deployment

| Issue | Effect | Fix idea |
|---|---|---|
| The search index is built only at deploy, and at most once a week (cache key per ISO week) | Search lists and the recall finder can be days behind the device pages (daily tables); on 4 Dec they showed 2 Dec. For a fresh index now: delete the cache entry `search-index-…-<week>` and run `chatbot-publish` by hand from `main` | Scheduled index rebuild after the daily summary build |
| The log-in token is kept in the tab's `sessionStorage` (so a reload keeps you logged in) | A script running on the page could read it while it is valid (at most 60 minutes); the site shows no raw HTML and loads no third-party scripts. A browser that restores tabs after a restart can also restore the session, until the token expires | An `HttpOnly` cookie, which scripts cannot read (needs API changes and CSRF protection) |
| Accounts have no password reset or e-mail confirmation of the account address | A forgotten password means a new account | Reset by e-mail |
| Log-in, sign-up and confirmation-e-mail limits are counted in memory, per instance and per address | Users on one network share the limits; a restart resets the counts; any logged-in account can have 3 confirmation e-mails an hour sent to any address | Shared counter (for example in the users bucket) |
| With two Cloud Run instances, a history entry written on one instance in the same few milliseconds as a delete on the other can survive the delete | Very rare; within one instance a late write is skipped since 3 Dec (`WriteGuard`); the next delete removes it | A delete marker in the users bucket that writes check |
| The budget "vigil-md credits" covers this project only | The credits are shared by three projects | Extend the budget to all three projects |
| `router-monitoring.yml` checks only when the repository variable `GCP_MONITOR_SA` is set | Without it the daily run passes without checking | Confirm the variable is set |
| Question text is not stored | Router drift on real questions cannot be reviewed from text | Storing it needs notice to users, redaction, expiry and a privacy review first; search terms are already in Cloud Run's request log |
| No cleanup rule for the `vigil-md` image repository | Images accumulate | A rule that keeps the images of rollback revisions |
| Phone-width layout works but is not designed in detail; `src/mocks/` holds made-up example responses | Cosmetic | Design pass; real example responses |
| The recall finder's table is wider than its card on a laptop with the real data (long product and reason texts) | It scrolls sideways; "Recall number" is out of view at first | Cut the product text like the reason, or hide a column on narrower screens |
| The deployment has not been replicated on a fresh machine | Replication steps in [`Deployment/README.md`](Deployment/README.md) are untested end to end; the gaps found by reading them were fixed on 2026-12-05 (Linux and VM setup, test commands, no secrets needed, DAGs paused on a second machine, the matching runbook's stale branch line). First run on a new VM on 2026-12-05: steps 1–6, 8 and 9 passed; its findings were fixed on 2026-12-06 (the weekly check starts paused, `--no-launch-browser`, 4 vCPUs, test skips, Cloud Run's two URLs); the deploy step and a run that follows only the README are still to do | The recorded video run, after 8 Dec |
| The recall finder no longer offers all recalls in one Excel file: files hold at most 30,000 rows since 2026-12-04 (100,000 before) | Visitors split the list with filters (a year range or a class); the website warns above 10,000 rows | Build the full file in advance (once per index) and serve it; stop building a file once its request has timed out (today the work goes on after the 504) |
| The app is slower and uses more memory than on 30 Nov (load test of 3 Dec, [`Deployment/Load-Testing/README.md`](Deployment/Load-Testing/README.md)) | Search and the recall finder carry about 40 visitors in run A instead of 60; the largest Excel file (all recalls) timed out (504) with 5 at once and with 3 during 50 visitors; memory peaked at 89 % of 2 GiB; a cold start plus that file took 57.4 s of the 60 s. The SQLite fix holds: no server errors, no wrong files | Find the cause: #69 (per-thread connections), router B or #77/#78. A local run of `8a11b57` and `14c3acd` with the same visitors, after the demo days (8 Dec) |

---

## Pending items

### Operations

- [x] Cloud Scheduler: `vigil-md-digest-weekly` starts `vigil-md-digest` on Wednesdays 04:00 New York time (set up 2026-12-04; first run 2026-12-09).
- [x] Run the digest job once by hand before 2026-12-09 (done 2026-12-04: job OK, 2 subscribers, nothing new, so no e-mail sent).
- [x] Airflow: unpause `vigil_md_matching`, `vigil_md_load`, `vigil_md_acquisition` and `vigil_md_matching_check` (done 2026-12-04; `vigil_md_full_load` and `pull_samples` stay paused).
- [x] Set the BigQuery daily quota back to 52,429 MiB (done 2026-12-03).
- [ ] Run the weekly matching check and regenerate `MODEL_METRICS.md` (the check is unpaused; next scheduled run Monday 2026-12-07, 07:00 UTC, about 3 GB of BigQuery).
- [x] Disable version 1 of the secret `vigil-smtp-password` (checked 2026-12-04: disabled).
- [x] Send the alerts from the digest's Gmail account too, with one app password per system: Airflow (`AIRFLOW__SMTP__*` in `.env`) and GitHub (repository secrets `SMTP_USER`, `SMTP_PASSWORD`, `ALERT_EMAIL_TO`, set on 2026-12-04; GitHub e-mails were skipped before). Both tested.
- [x] Revoke the old Airflow app password (shared by mistake on 2026-12-03); remove the unused `AIRFLOW_CONN_SMTP_DEFAULT` from `.env` (done 2026-12-04).
- [ ] A teammate on another network signs up and logs in on the live site.
- [ ] Check one router event in Logs Explorer (trace field format).
- [x] Renew `VIGIL_GITHUB_TOKEN` (the fine-grained token `vigil-md-retrain-trigger`): regenerated on 2026-12-24, containers recreated, GitHub check returned 200.
- [ ] Renew `VIGIL_GITHUB_TOKEN` again before it expires on 2027-03-24 (GitHub → Settings → Developer settings → Fine-grained tokens → Regenerate; then `.env` and `docker compose up -d`).
- [x] `react-router-dom` 7.18.4 → 7.18.7 (done 2026-12-06): two high-severity advisories in a package the website ships (found by the clean machine test; both in React Router's server-rendering and data-loading features, which the site does not use: it routes in the browser with `BrowserRouter`). `npm audit --omit=dev`: 0.
- [x] `npm audit` fixes for dev-only packages (done 2027-01-01): eslint 10.13.0 → 10.17.0, typescript-eslint 8.72.0 → 8.76.0, vite 8.3.5 → 8.3.8 (critical GHSA-p4f5-76q4-ffq7: a dev server opened to the network allows remote code execution; found on 2027-01-01), cross-spawn 7.0.6 → 7.1.2 (via ESLint's range, no override). 11 findings (2 critical, 9 moderate) → 0; `--omit=dev` was 0 and stays 0. Each version at least 14 days old. Built website files byte-identical to before.
- [x] Remove the load-test service `vigil-md-loadtest`, its image and the local worktree when no longer needed.
- [ ] Delete the branch `matching-backfill-ready` after Hitika confirms nothing is left on her copy.
- [ ] After the demo: delete the test package `matching-same-device-test` (v0.0.1, from the retraining test of 3 Dec) from Artifact Registry and the folder `Model-Development/matching/models/matching-same-device-test-v0.0.1`.

### Demo days (7 and 8 December)

- [ ] Morning of 7 Dec (Hitika): min instances 2, max instances 4, 3 GiB per instance, and raised per-address limits (log-ins 30/min, sign-ups 100/h, searches 300/min, questions 120/min, downloads 10/min; the venue Wi-Fi shares one address). Traffic is pinned to one revision: after `gcloud run services update`, move traffic to the new revision. Set everything back after 8 Dec ([`Deployment/README.md`](Deployment/README.md) section 10.1).
- [ ] No merges to `Model-Development/chatbot/`, `Web-App/frontend/` or the workflow on 7 and 8 Dec: every deploy resets min, max and memory.
- [ ] No full loads or re-scores on those days.
- [ ] Demo with filtered recall lists (class I, a year range or a company). Since 2026-12-04 an Excel file holds at most 30,000 rows, so all recalls (59,937) and class II alone (35,924) are refused with "Narrow the filters".

### Team (owners as assigned on 2026-11-27)

- [x] Hitika: a test that `LINK_KIND_ORDER` is the same in `load_model_links.py` and s12 (it reads s12's list, 2026-12-04); firewalls decided: no load balancer, Cloud Armor or VPC for now ([`deployment/README.md`](Model-Development/chatbot/deployment/README.md), "What this does not do").
- [ ] Abhishek: data poisoning; encryption at rest and in transit; key management (Cloud KMS); sensitivity analysis and random attacks.
- [x] Satwik: validating retraining (the live test of 3 Dec, [`Deployment/README.md`](Deployment/README.md) section 7.1).
- [x] Satwik: horizontal against vertical scaling (decided 2026-12-04: horizontal; [`Deployment/README.md`](Deployment/README.md) section 10.1).
