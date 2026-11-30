#!/usr/bin/env bash
# Public access for the Vigil MD chatbot Cloud Run service.
#
#   ./public_access.sh status                  what is live now (read-only)
#   ./public_access.sh quota [--set MB]        BigQuery daily query ceiling
#   ./public_access.sh budget [--amount USD]   billing budget alert
#   ./public_access.sh uptime [--create]       health check every 5 min, alerting by e-mail
#   ./public_access.sh publish [--yes]         make the URL reachable by anyone
#   ./public_access.sh rollback                take it private again
#
# --print-only works on every subcommand: it prints the gcloud calls and makes none, the same
# contract the warehouse scripts use. Read the output before running anything for real.
#
# Every setting below can be overridden by an environment variable, so nobody has to edit this
# file to run it against a different project.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Local overrides, kept out of git (.gitignore already ignores any .env). Copy .env.example to
# .env and fill it in. Sourced before the defaults below so it can set any VIGIL_* variable.
ENV_FILE="${VIGIL_ENV_FILE:-$HERE/.env}"
if [ -f "$ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
fi

# The project, region and service names are not secrets - they are already throughout this repo
# and in the deploy workflow. The billing account has no default: it is the one identifier worth
# keeping out of a public repo, so it must come from .env or the environment.
PROJECT="${VIGIL_PROJECT:-vigil-md-1792696816}"
REGION="${VIGIL_REGION:-us-central1}"
SERVICE="${VIGIL_SERVICE:-vigil-md}"
BILLING_ACCOUNT="${VIGIL_BILLING_ACCOUNT:-}"
QUOTA_MB="${VIGIL_QUOTA_MB:-52429}"            # ~51 GiB/day; see README for what that buys
BUDGET_USD="${VIGIL_BUDGET_USD:-25}"
ALERT_EMAIL="${VIGIL_ALERT_EMAIL:-}"           # no default: an alert nobody reads is not an alert
UPTIME_NAME="${VIGIL_UPTIME_NAME:-vigil-md health}"

QUOTA_METRIC="bigquery.googleapis.com/quota/query/usage"
QUOTA_UNIT="1/d/{project}"
PUBLIC_MEMBER="allUsers"
INVOKER_ROLE="roles/run.invoker"

PRINT_ONLY=0
ASSUME_YES=0

say()  { printf '%s\n' "$*"; }
warn() { printf '%s\n' "$*" >&2; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

# Prints the command instead of running it when --print-only is set.
run() {
  if [ "$PRINT_ONLY" -eq 1 ]; then
    printf '  '
    printf '%q ' "$@"
    printf '\n'
    return 0
  fi
  "$@"
}

usage() {
  sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

need_gcloud() {
  command -v gcloud >/dev/null 2>&1 || die "gcloud is not installed or not on PATH."
}

# True when allUsers already holds the invoker role. Used to keep publish/rollback idempotent.
is_public() {
  gcloud run services get-iam-policy "$SERVICE" \
    --region "$REGION" --project "$PROJECT" --format=json 2>/dev/null \
    | grep -q "\"$PUBLIC_MEMBER\""
}

cmd_status() {
  say "project : $PROJECT"
  say "service : $SERVICE ($REGION)"
  # Local file, no API call: shown even with --print-only, and when gcloud cannot reach anything.
  if [ -f "$HERE/HOLD" ]; then
    say "hold    : SET - CI builds and smoke-tests, but will NOT move traffic"
    sed 's/^/          > /' "$HERE/HOLD"
  else
    say "hold    : none - CI promotes each successful deploy to 100% traffic"
  fi
  say ""
  if [ "$PRINT_ONLY" -eq 1 ]; then
    say "would run:"
    run gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT" \
      --format="value(status.url)"
    run gcloud run services get-iam-policy "$SERVICE" --region "$REGION" --project "$PROJECT"
    run gcloud alpha services quota list --service=bigquery.googleapis.com \
      --consumer="projects/$PROJECT" --filter="metric:$QUOTA_METRIC"
    return 0
  fi

  say "URL     : $(gcloud run services describe "$SERVICE" --region "$REGION" \
                    --project "$PROJECT" --format='value(status.url)' 2>/dev/null || echo '(not found)')"
  say "ingress : $(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT" \
                    --format='value(metadata.annotations."run.googleapis.com/ingress")' 2>/dev/null \
                    || echo '(unknown)')"
  say ""
  if is_public; then
    say "access  : PUBLIC - anyone on the internet can call this service"
  else
    say "access  : private - only the listed principals can call it"
  fi
  say ""
  say "invokers:"
  gcloud run services get-iam-policy "$SERVICE" --region "$REGION" --project "$PROJECT" \
    --flatten="bindings[].members" \
    --filter="bindings.role:$INVOKER_ROLE" \
    --format="value(bindings.members)" 2>/dev/null | sed 's/^/  /' || say "  (none readable)"
  say ""
  say "uptime checks:"
  gcloud monitoring uptime list-configs --project="$PROJECT" \
    --format="value(displayName)" 2>/dev/null | sed 's/^/  /' || say "  (not readable)"
  say ""
  say "BigQuery daily query quota (MB):"
  gcloud alpha services quota list --service=bigquery.googleapis.com \
    --consumer="projects/$PROJECT" \
    --filter="metric:$QUOTA_METRIC" \
    --format="value(consumerQuotaLimits.quotaBuckets.effectiveLimit)" 2>/dev/null \
    | head -1 | sed 's/^/  /' || say "  (not readable)"
}

cmd_quota() {
  local new=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --set) new="${2:-}"; [ -n "$new" ] || die "--set needs a value in MB per day"; shift 2 ;;
      *) die "unknown option for quota: $1" ;;
    esac
  done

  if [ -z "$new" ]; then
    say "Current BigQuery daily query quota for $PROJECT (MB/day):"
    run gcloud alpha services quota list --service=bigquery.googleapis.com \
      --consumer="projects/$PROJECT" \
      --filter="metric:$QUOTA_METRIC" \
      --format="table(metric, consumerQuotaLimits.quotaBuckets.effectiveLimit)"
    return 0
  fi

  case "$new" in
    ''|*[!0-9]*) die "--set takes a whole number of MB per day (e.g. 102400 for 100 GiB)" ;;
  esac

  say "Setting the daily query quota to ${new} MB/day on $PROJECT."
  say "Lowering takes effect within minutes; raising goes through Google's approval process."
  run gcloud alpha services quota update \
    --service=bigquery.googleapis.com \
    --consumer="projects/$PROJECT" \
    --metric="$QUOTA_METRIC" \
    --unit="$QUOTA_UNIT" \
    --value="$new" \
    --force
}

cmd_budget() {
  local amount="$BUDGET_USD"
  while [ $# -gt 0 ]; do
    case "$1" in
      --amount) amount="${2:-}"; [ -n "$amount" ] || die "--amount needs a value in USD"; shift 2 ;;
      *) die "unknown option for budget: $1" ;;
    esac
  done

  if [ -z "$BILLING_ACCOUNT" ]; then
    die "no billing account set. Copy .env.example to .env and set VIGIL_BILLING_ACCOUNT,
       or export it for this command. Find it with:
         gcloud billing projects describe $PROJECT --format='value(billingAccountName)'"
  fi

  say "Creating a \$${amount} monthly budget alert on billing account $BILLING_ACCOUNT"
  say "scoped to project $PROJECT, alerting at 50% and 90%."
  say ""
  say "This needs roles/billing.costsManager (or billing.admin) on the billing account."
  say "If it fails with PERMISSION_DENIED, grant it with:"
  say "  gcloud billing accounts add-iam-policy-binding $BILLING_ACCOUNT \\"
  say "    --member=\"user:YOUR_EMAIL\" --role=\"roles/billing.costsManager\""
  say ""

  run gcloud billing budgets create \
    --billing-account="$BILLING_ACCOUNT" \
    --display-name="vigil-md monthly" \
    --budget-amount="${amount}USD" \
    --threshold-rule=percent=0.5 \
    --threshold-rule=percent=0.9 \
    --filter-projects="projects/$PROJECT"
}

cmd_uptime() {
  local create=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --create) create=1; shift ;;
      *) die "unknown option for uptime: $1" ;;
    esac
  done

  if [ "$create" -eq 0 ]; then
    say "Uptime checks in $PROJECT:"
    run gcloud monitoring uptime list-configs --project="$PROJECT" \
      --format="table(displayName, httpCheck.path, period, timeout)"
    return 0
  fi

  if [ -z "$ALERT_EMAIL" ]; then
    die "no alert address set. Copy .env.example to .env and set VIGIL_ALERT_EMAIL,
       or export it for this command. An uptime check nobody is told about is not monitoring."
  fi

  local number host agent channel check_id policy
  if [ "$PRINT_ONLY" -eq 1 ]; then       # keep --print-only free of any API call
    number="PROJECT_NUMBER"; host="SERVICE_HOST"
    channel="CHANNEL_ID"; check_id="CHECK_ID"
  else
    number=$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')
    host=$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT" \
             --format='value(status.url)' | sed 's|^https://||')
    [ -n "$host" ] || die "could not read the service URL for $SERVICE in $REGION."
  fi

  # 0. Google creates the monitoring service agent only on first use, so in a project that has
  #    never used Monitoring it does not exist yet and the grant below fails with
  #    "Service account ... does not exist". This call is idempotent, and it reports the agent's
  #    real address, which beats assuming the naming convention.
  if [ "$PRINT_ONLY" -eq 1 ]; then
    agent="service-${number}@gcp-sa-monitoring-notification.iam.gserviceaccount.com"
    run gcloud beta services identity create --service=monitoring.googleapis.com \
      --project="$PROJECT"
  else
    agent=$(gcloud beta services identity create --service=monitoring.googleapis.com \
              --project="$PROJECT" --format='value(email)' 2>/dev/null | tr -d '[:space:]')
    [ -n "$agent" ] || agent="service-${number}@gcp-sa-monitoring-notification.iam.gserviceaccount.com"
    say "monitoring service agent: $agent"
  fi

  say "Creating an uptime check on https://${host}/api/health every 5 minutes."
  say "Failures will alert $ALERT_EMAIL."
  say ""
  say "/api/health runs no BigQuery query, so the check uses none of the daily quota."
  say "The check keeps a container warm, so the service will rarely scale to zero."
  say ""

  # 1. The monitoring service agent must be able to call the service while it is private.
  run gcloud run services add-iam-policy-binding "$SERVICE" \
    --region "$REGION" --project "$PROJECT" \
    --member="serviceAccount:${agent}" --role="$INVOKER_ROLE"

  # 2. The check. It targets the Cloud Run service, not a raw URL: service agent authentication
  #    is refused for "arbitrary URLs", and only cloud-run-revision accepts oidc-token. The
  #    labels name the service, not a revision, so the check follows deploys. The matcher
  #    catches a 200 from a process that is up but broken.
  run gcloud monitoring uptime create "$UPTIME_NAME" --project="$PROJECT" \
    --resource-type=cloud-run-revision \
    --resource-labels=project_id="$PROJECT",location="$REGION",service_name="$SERVICE" \
    --protocol=https --path=/api/health \
    --service-agent-auth=oidc-token \
    --period=5 --timeout=60 \
    --matcher-content='"status": "ok"' --matcher-type=contains-string

  if [ "$PRINT_ONLY" -eq 0 ]; then
    check_id=$(gcloud monitoring uptime list-configs --project="$PROJECT" \
      --filter="displayName='$UPTIME_NAME'" --format='value(name)' | head -1 | sed 's|.*/||')
    [ -n "$check_id" ] || die "the check was created but its id could not be read."
  fi

  # 3. Where a failure goes.
  if [ "$PRINT_ONLY" -eq 1 ]; then
    run gcloud beta monitoring channels create --project="$PROJECT" \
      --display-name="Vigil MD alerts" --type=email \
      --channel-labels=email_address="$ALERT_EMAIL"
  else
    channel=$(gcloud beta monitoring channels create --project="$PROJECT" \
      --display-name="Vigil MD alerts" --type=email \
      --channel-labels=email_address="$ALERT_EMAIL" --format='value(name)')
    [ -n "$channel" ] || die "the notification channel was not created."
  fi

  # 4. The policy, from the committed template with the two ids filled in.
  policy="$(mktemp)"
  sed -e "s|__CHECK_ID__|${check_id}|" -e "s|__CHANNEL__|${channel}|" \
    "$HERE/uptime-alert-policy.json" > "$policy"
  if [ "$PRINT_ONLY" -eq 1 ]; then
    say "  # built from uptime-alert-policy.json, with the check and channel ids filled in"
  fi
  run gcloud alpha monitoring policies create --project="$PROJECT" --policy-from-file="$policy"
  rm -f "$policy"

  if [ "$PRINT_ONLY" -eq 0 ]; then
    say ""
    say "Done. The check needs about 10 minutes to report from every region."
    say "Confirm it passes, and test the alert, with the steps in README.md."
  fi
}

cmd_publish() {
  if [ "$PRINT_ONLY" -eq 0 ] && is_public; then
    say "Already public - nothing to do."
    say "Run '$0 status' to see the current invokers."
    return 0
  fi

  say "About to make $SERVICE in $PROJECT ($REGION) callable by ANYONE on the internet."
  say ""
  say "  - $PUBLIC_MEMBER will be granted $INVOKER_ROLE"
  say "  - every route becomes reachable without credentials, including the export routes"
  say "  - BigQuery spend stays bounded by the daily quota; see '$0 quota'"
  say "  - undo at any time with: $0 rollback"
  say ""

  if [ "$PRINT_ONLY" -eq 0 ] && [ "$ASSUME_YES" -eq 0 ]; then
    if [ ! -t 0 ]; then
      die "publish needs confirmation on a terminal. Re-run with --yes if that is intended."
    fi
    local reply
    read -r -p "Type the service name ('$SERVICE') to continue: " reply
    if [ "$reply" != "$SERVICE" ]; then
      say "Aborted - nothing changed."
      exit 1
    fi
  fi

  run gcloud run services add-iam-policy-binding "$SERVICE" \
    --region "$REGION" --project "$PROJECT" \
    --member="$PUBLIC_MEMBER" --role="$INVOKER_ROLE"

  if [ "$PRINT_ONLY" -eq 0 ]; then
    say ""
    say "Done. Verify with:"
    say "  $0 status"
  fi
}

cmd_rollback() {
  if [ "$PRINT_ONLY" -eq 0 ] && ! is_public; then
    say "Already private - nothing to do."
    return 0
  fi

  say "Removing $PUBLIC_MEMBER from $INVOKER_ROLE on $SERVICE."
  run gcloud run services remove-iam-policy-binding "$SERVICE" \
    --region "$REGION" --project "$PROJECT" \
    --member="$PUBLIC_MEMBER" --role="$INVOKER_ROLE"
}

main() {
  local command="" args=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --print-only) PRINT_ONLY=1; shift ;;
      --yes|-y)     ASSUME_YES=1; shift ;;
      -h|--help)    usage 0 ;;
      -*)           args+=("$1"); shift ;;
      *)            if [ -z "$command" ]; then command="$1"; else args+=("$1"); fi; shift ;;
    esac
  done

  [ -n "$command" ] || usage 1
  need_gcloud

  if [ "$PRINT_ONLY" -eq 1 ]; then
    say "--print-only: showing the gcloud calls, running none."
    say ""
  fi

  case "$command" in
    status)   cmd_status   "${args[@]+"${args[@]}"}" ;;
    quota)    cmd_quota    "${args[@]+"${args[@]}"}" ;;
    budget)   cmd_budget   "${args[@]+"${args[@]}"}" ;;
    uptime)   cmd_uptime   "${args[@]+"${args[@]}"}" ;;
    publish)  cmd_publish  "${args[@]+"${args[@]}"}" ;;
    rollback) cmd_rollback "${args[@]+"${args[@]}"}" ;;
    *)        warn "unknown command: $command"; usage 1 ;;
  esac
}

main "$@"
