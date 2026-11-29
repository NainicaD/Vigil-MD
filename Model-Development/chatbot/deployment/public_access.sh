#!/usr/bin/env bash
# Public access for the Vigil MD chatbot Cloud Run service.
#
#   ./public_access.sh status                  what is live now (read-only)
#   ./public_access.sh quota [--set MB]        BigQuery daily query ceiling
#   ./public_access.sh budget [--amount USD]   billing budget alert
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
  sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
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
    publish)  cmd_publish  "${args[@]+"${args[@]}"}" ;;
    rollback) cmd_rollback "${args[@]+"${args[@]}"}" ;;
    *)        warn "unknown command: $command"; usage 1 ;;
  esac
}

main "$@"
