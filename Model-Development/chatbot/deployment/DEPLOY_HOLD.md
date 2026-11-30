# Deploy hold — for review

A change to how `chatbot-publish.yml` promotes traffic. **Nothing to configure** — no secret, no
repository variable, no repository setting. Review and merge is the whole of it.

This doubles as the pull request description.

## The problem

The deploy job promotes every successful deploy to 100% traffic automatically:

```yaml
# .github/workflows/chatbot-publish.yml, "Move all traffic to the new revision"
gcloud run services update-traffic "$SERVICE" --to-revisions "$REVISION=100" ...
```

There is no `environment:` key in any workflow, so there is no approval step. That is fine on a
good day, and it is the behaviour we want to keep.

The problem is rollback. The documented recovery (`README.md:802-809`) is:

```bash
gcloud run services update-traffic vigil-md --to-revisions <revision>=100 ...
```

That holds only until the next merge to `main` touching `Model-Development/chatbot/**`. That merge
builds, smoke-tests and promotes unconditionally — **silently re-shipping the revision we rolled
back from.** Nobody is told; the deploy looks like a normal green run.

While the service was private this was survivable. The service can now be made publicly reachable
(`public_access.sh`, in this same directory), so a rollback that quietly reverts itself is a real
incident risk.

## What changes

One guard at the top of the existing promote step. If a tracked file
`Model-Development/chatbot/deployment/HOLD` is present in the commit being deployed, the step emits
a warning and a run summary, then exits without moving traffic:

```bash
# relative to the default working-directory (Model-Development/chatbot)
HOLD=deployment/HOLD
if [ -f "$HOLD" ]; then
  echo "::warning::Deploy hold in place - traffic NOT moved to $REVISION."
  ... run summary naming the revision, its tag URL, and how to release ...
  exit 0
fi
```

**When no `HOLD` file exists, the deploy path is unchanged.** Every normal merge behaves exactly as
it does today: build, deploy with `--no-traffic --tag`, smoke-test, promote, drop stale tags. The
guard is the only new control flow.

Everything still runs while held — build, push, deploy, `api/deploy_check.py`. Only the traffic
move is skipped, and the old `ci-*` tags are deliberately kept so the un-promoted revision stays
reachable at its tag URL for inspection.

Also in this change:

- `public_access.sh status` gains a `hold :` line, so a hold is visible to whoever is looking at
  the service. It is a local file check — no API call.
- `deployment/README.md` gains a "Rolling back a bad deploy safely" procedure.
- The run summary no longer hard-codes `### Deployed to Cloud Run (private)`. That line becomes
  wrong the moment the service is published.

## Why a file rather than a repository variable

A repository variable (`vars.DEPLOY_HOLD`) is the more conventional answer and reads more cleanly
in a workflow `if:`. Two reasons it lost:

1. **Setting one requires repo admin.** The person implementing this has write access, not admin,
   so every hold would have to go through you — during an incident, which is when you least want a
   handoff. A tracked file needs only write access.
2. **A variable is invisible** outside the Settings page. A file shows up in `git log` and in the
   pull request: who held, when, and the reason they wrote down.

A label on the Cloud Run service was also considered and rejected on a documented fact — *"when you
set a label on a Cloud Run service, a new revision with this label is created for this service."*
Setting a hold that way would deploy a revision, which is precisely what a hold exists to prevent.

The obvious objection to a file is that committing one triggers a deploy. It does — and that run
checks out the commit containing the hold, so it honours it. Holding does not need to be instant;
the traffic rollback is the instant part, and that needs only Cloud Run permissions the team
already has.

**If you would rather use a repository variable**, say so and it is a small change: swap the shell
guard for `if: vars.DEPLOY_HOLD != '1'` on the same step. It would need you to grant admin on
`NainicaD/Vigil-MD` to whoever is expected to set holds, or to set every hold yourself.

## Steps for you

1. Review the diff — the guard, the `status` line, the two docs.
2. Merge.

There is no configuration step. If this section looks too short, that is the point of the design.

## Checks

**Before merging**, confirm the guard tests the right path (the step runs inside the default
working-directory, so the path is resolved against it) and the stale label is gone:

```bash
python -c "
import yaml, os
d = yaml.safe_load(open('.github/workflows/chatbot-publish.yml'))
wd = d['defaults']['run']['working-directory']
s = [x for x in d['jobs']['deploy']['steps'] if x.get('name','').startswith('Move all traffic')][0]
assert 'working-directory' not in s, 'step overrides the working directory; recheck the path'
line = [l.strip() for l in s['run'].splitlines() if l.strip().startswith('HOLD=')][0]
path = os.path.join(wd, line.split('=', 1)[1].split()[0])
assert path == 'Model-Development/chatbot/deployment/HOLD', path
assert '(private)' not in s['run'], 'stale (private) label still present'
print('ok: hold checks', path)
"
```

**After merging, with no `HOLD` file**, the next normal merge should deploy and promote exactly as
before. The run summary should read `### Deployed to Cloud Run` and name the new revision.

**To prove the hold works** (do this deliberately, not during an incident):

1. Note the currently serving revision:
   ```bash
   gcloud run services describe vigil-md --region us-central1 \
     --project vigil-md-1792696816 --format='value(status.traffic)'
   ```
2. Commit `Model-Development/chatbot/deployment/HOLD` with a one-line reason, plus any no-op change
   under `Model-Development/chatbot/`, and merge.
3. The run should go green, log a `Deploy hold in place` warning, and show a summary with the new
   revision and its tag URL. Re-run the command from step 1 — **the same revision should still be
   serving.**
4. Open the tag URL from the summary to confirm the new revision is live but unrouted. If the
   service is private this needs an identity token:
   ```bash
   curl -H "Authorization: Bearer $(gcloud auth print-identity-token)" <TAG_URL>/api/health
   ```
5. Delete `HOLD`, merge, and confirm that run promotes and the serving revision changes.

## Known limits

- **Fail-open.** No file means promote. That is deliberate — a typo must never wedge deploys — but
  it means a hold is only as good as someone noticing it. Hence the status line and the warning on
  every held run.
- **Builds still run while held**, so images keep accumulating in Artifact Registry.
- **The hold governs traffic, not exposure.** Once the service is public, a held revision is still
  reachable at its tag URL, as every CI revision already is.
- **Removing `HOLD` releases it silently.** Treat a diff that deletes that file as a deploy
  decision when reviewing.
