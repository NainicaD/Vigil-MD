# Open issues and pending work

This file lists all open issues, known limitations and pending items for the whole project. The
READMEs describe what is built and how it works; anything still open is listed here.

- Data pipeline issue history (numbered, with fixes): [`Data-Pipeline/docs/issue.md`](Data-Pipeline/docs/issue.md)
- Data pipeline changes: [`Data-Pipeline/CHANGELOG.md`](Data-Pipeline/CHANGELOG.md)

Last reviewed: 2026-12-03.

---

## Open issues

### Data pipeline

| Issue | Effect | Fix idea |
|---|---|---|
| Parallel fetch tasks can overwrite `manifests/manifest_state.json` ([#5](Data-Pipeline/docs/issue.md)) | A lost export date makes the next run fetch again; no data is corrupted | Write with `if_generation_match` and retry |
| One BigQuery load job per file ([#17](Data-Pipeline/docs/issue.md)) | A full load (`vigil_md_full_load`) can exceed the daily query quota; daily MAUDE loads only changed reports | One load job per run ("B") |
| GUDID lists one product line under several labeler names (for example PENTAX, four names) | Its reports become possible matches on several device pages instead of being counted on one | Group site devices across labeler names |

### Matching model

| Issue | Effect | Fix idea |
|---|---|---|
| `ci/champion_metrics.json` is not updated after a publish (T2) | v1.1.3 was gated against v1.1.0's numbers (same model files, so no harm this time) | Keep the champion's metrics inside the published bundle |
| Drift baseline is still v1.1.0's | `check_drift` skips until it is rebuilt | Rebuild the baseline for v1.1.3 |
| The weekly UDI check (s14) measures model groups | Precision per site device, after the possible-match split, is not measured yet | Score s14 per site device |
| Gate rules C1 and M1 were written from the errors they fix, and there is one hand-labelled sheet | The hand-sheet precision (1.000) and the UDI-check 0.992 are optimistic | A second, independent hand-labelled sheet |
| The retraining loop has not run end to end live | Training, the gate, publishing and `sync_bundle`'s switch to v1.1.3 ran live; the Airflow trigger, the shared 7-day cooldown, the drift trigger and its e-mail are covered by tests only | One live loop on `vigil_md_dev` (T7) |

### Assistant (router and answers)

| Issue | Effect | Fix idea |
|---|---|---|
| Router B refuses some plain patient wordings | On the held-out set 68 of 136 patient-worded factual questions get the refusal note (86% of them still get the facts); for example "Tell me about the Luna G3 CPAP" | New templates and a fresh test set before the next router change |
| Device-type false-refusal gap is 0.30, above the 0.25 limit | 3 of 10 app/software questions refused; promoted as a documented exception ([`gate.json`](Model-Development/chatbot/query_router/gate.json)) | More app/software templates |
| Device search decides which entries a comparison uses | "AirSense 10" matches third-party filters; "Omnipod 5 vs t:slim X2" resolves to product code QFG | Better splitting of names that contain numbers |
| Answers that query BigQuery for two devices are slow on Cloud Run | 8 to 21 s measured on 2 Dec (comparisons, some device answers) | Check `latency_ms` in the router events; cache or combine the queries |
| Whole-answer evaluation (`answer/evaluate.py`) not re-run with router B | The 87.5% end-to-end figure is from the earlier router | Re-run it |
| The router is not retrained automatically (by design) | Router drift opens a GitHub issue for review instead | None planned: real questions need a human review before they become training data |

### Website, accounts and deployment

| Issue | Effect | Fix idea |
|---|---|---|
| The search index is built only at deploy | Search lists and the recall finder can be days behind the device pages (daily tables) | Scheduled index rebuild after the daily summary build |
| Accounts have no password reset or e-mail confirmation of the account address | A forgotten password means a new account | Reset by e-mail |
| Log-in, sign-up and confirmation-e-mail limits are counted in memory, per instance and per address | Users on one network share the limits; a restart resets the counts; any logged-in account can have 3 confirmation e-mails an hour sent to any address | Shared counter (for example in the users bucket) |
| A history entry still being written when the user deletes the history can reappear | Rare (a few milliseconds after the previous request) | Make the delete wait for writes still in progress |
| The budget "vigil-md credits" covers this project only | The credits are shared by three projects | Extend the budget to all three projects |
| `router-monitoring.yml` checks only when the repository variable `GCP_MONITOR_SA` is set | Without it the daily run passes without checking | Confirm the variable is set |
| Question text is not stored | Router drift on real questions cannot be reviewed from text | Storing it needs notice to users, redaction, expiry and a privacy review first; search terms are already in Cloud Run's request log |
| No cleanup rule for the `vigil-md` image repository | Images accumulate | A rule that keeps the images of rollback revisions |
| Phone-width layout works but is not designed in detail; `src/mocks/` holds made-up example responses | Cosmetic | Design pass; real example responses |
| The deployment has not been replicated on a fresh machine | Replication steps in [`Deployment/README.md`](Deployment/README.md) are untested end to end | Run them on a clean machine |
| The app is slower and uses more memory than on 30 Nov (load test of 3 Dec, [`Deployment/Load-Testing/README.md`](Deployment/Load-Testing/README.md)) | Search and the recall finder carry about 40 visitors in run A instead of 60; the largest Excel file (all recalls) timed out (504) with 5 at once and with 3 during 50 visitors; memory peaked at 89 % of 2 GiB; a cold start plus that file took 57.4 s of the 60 s. The SQLite fix holds: no server errors, no wrong files | Find the cause: #69 (per-thread connections), router B or #77/#78. A local run of `8a11b57` and `14c3acd` with the same visitors, after the demo days (8 Dec) |

---

## Pending items

### Operations

- [ ] Cloud Scheduler: create the Monday 08:00 (New York) job for `vigil-md-digest`, then run the job once by hand.
- [ ] Airflow: unpause `vigil_md_matching` (a run from the 2 Dec load is queued), then `vigil_md_acquisition`.
- [ ] Set the BigQuery daily quota back to 52,429 MiB by 2026-12-04 (raised to 0.1 TiB for the 2 Dec rollout).
- [ ] Rebuild the matching drift baseline for v1.1.3; run the weekly matching check and regenerate `MODEL_METRICS.md`.
- [ ] Disable version 1 of the secret `vigil-smtp-password`.
- [ ] A teammate on another network signs up and logs in on the live site.
- [ ] Check one router event in Logs Explorer (trace field format).
- [ ] Renew `VIGIL_GITHUB_TOKEN` before it expires (30 to 60 days from 2026-11-24).
- [ ] `npm audit` fixes for dev-only packages after 2026-12-11 (two-week rule for new versions).
- [x] Remove the load-test service `vigil-md-loadtest`, its image and the local worktree when no longer needed.
- [ ] Delete the branch `matching-backfill-ready` after Hitika confirms nothing is left on her copy.

### Demo days (7 and 8 December)

- [ ] Cloud Run min instances 1 on recording and demo days, back to 0 after.
- [ ] Raise the `VIGIL_AUTH_*` sign-up and login limits (venue Wi-Fi shares one address); set them back after.
- [ ] No full loads or re-scores on those days.
- [ ] Demo with filtered recall lists (a class, a year range or a company), not the full recall Excel file: all 59,705 recalls take about 20 s alone and timed out (504) with several at once in the load test of 3 Dec.

### Team (owners as assigned on 2026-11-27)

- [ ] Hitika: a test that `LINK_KIND_ORDER` is the same in `load_model_links.py` and s12; remaining deployment items (firewalls).
- [ ] Abhishek: data poisoning; encryption at rest and in transit; key management (Cloud KMS); sensitivity analysis and random attacks.
- [ ] Satwik: validating retraining; horizontal against vertical scaling (now at most 2 instances, 1 vCPU).
