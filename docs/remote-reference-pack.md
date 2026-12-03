# Reference implementation pack (slice 2)

Companion to `remote-integration-prompt.md`. These are the reference pipeline files
from our copy of the platform (`athena-ecosystem/AIPC/jenkins-ai-platform`), tested on
30 Nov 2026 with dry runs, a fake Control Tower and a local end-to-end run against the
real Control Tower. Names (`AIP/`, `AIPC/`, `cloudrun-athena-<env>`, `devx-cimb-ct-poc`)
come from the reference copy; the real platform can use other names.

Generated from the files below; regenerate after they change.

## `lib.sh`

```bash
# Shared helpers for the Athena scripts. Source this file; do not run it.

ATHENA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
JENKINS_DIR="${ATHENA_ROOT}/AIPC/jenkins-ai-platform"
IAC_DIR="${JENKINS_DIR}/iac"

die() { echo "ERROR: $*" >&2; exit 1; }
log() { echo "===> $*"; }

# load_env <env>: validate the env name, set CONFIG_DIR, export env.conf.
# ATHENA_CONFIG_DIR overrides the folder (used by the script tests).
load_env() {
  ENV="$1"
  case "${ENV}" in
    dev|uat|prod) ;;
    *) die "ENV must be dev, uat, or prod (got '${ENV}')" ;;
  esac
  CONFIG_DIR="${ATHENA_CONFIG_DIR:-${ATHENA_ROOT}/AIPC/cloudrun-athena-${ENV}}"
  [[ -d "${CONFIG_DIR}" ]] || die "config directory not found: ${CONFIG_DIR}"
  [[ -f "${CONFIG_DIR}/env.conf" ]] || die "missing ${CONFIG_DIR}/env.conf"
  set -a
  # shellcheck disable=SC1091
  source "${CONFIG_DIR}/env.conf"
  set +a
  export ENV CONFIG_DIR
}

# require <cmd>...: fail when a command is missing.
require() {
  local cmd
  for cmd in "$@"; do
    command -v "${cmd}" >/dev/null 2>&1 || die "${cmd} is not installed"
  done
}

# app_image <app_dir>: first container image in service/job/workerpool yaml.
app_image() {
  local file
  for file in service.yaml job.yaml workerpool.yaml; do
    if [[ -f "$1/${file}" ]]; then
      yq eval '.spec.template.spec.containers[0].image // .spec.template.spec.template.spec.containers[0].image // ""' "$1/${file}"
      return
    fi
  done
}

# iac_py <script> [args]: Python with the iac project (vertexai, pyyaml).
iac_py() {
  uv run --quiet --project "${IAC_DIR}" python "$@"
}
```

## `ct-gate.sh`

```bash
#!/usr/bin/env bash
# Control Tower client for the pipelines (machine API, slice 2). It never
# builds or deploys anything itself.
#
# BUILD pipeline (git tag):
#   ct-gate.sh commit <env> <app> <commit> [git_ref]
#       Before the build: may this commit be built (staging) or promoted
#       (production)? Production answers with the image digest that passed
#       staging. Blocked -> exit 2 (enforce) or a warning (advisory).
#   ct-gate.sh build  <env> <app> <sha256:digest> <commit> [image_tag]
#       After the build: report digest + commit + the allowed commit check +
#       the eval cases file (CT_EVAL_CASES_URI, CT_EVAL_CASES_SHA256).
# DEPLOY pipeline (merge of the image PR):
#   ct-gate.sh check  <env> <app>
#       Ask the gate. Sends the digest pinned in service.yaml, the account and
#       key secret from service.yaml, and the account's LIVE IAM (read-iam.sh).
#       Allowed -> deploy token + OTel attributes in $CT_STATE_DIR.
#   ct-gate.sh report <succeeded|failed> [deploy_url]
#       Report the deploy (single-use token) with the runtime facts that
#       deploy-agent.sh wrote. Control Tower then starts the eval.
#   ct-gate.sh wait   [release_id]
#       Poll the release until Control Tower says switch, done, or stop.
#       Exit 0 on switch/done, 2 on stop (eval or sanity failed).
#   ct-gate.sh kick   [release_id]
#       Ask Control Tower to start the eval job again.
#   ct-gate.sh switch <env> <app> [release_id]
#       Production: take the one-time switch token, move 100% of traffic to the
#       candidate (deploy-agent.sh switch), report the result.
# IaC pipeline (merge of an agent's Terraform):
#   ct-gate.sh record <env> <app> <ct_record.json>
#       Send the Terraform values to Control Tower as a proposal for the
#       Platform Engineer (stage 8 / 12).
#
# Settings (environment):
#   CT_API_URL           Control Tower machine API base URL (required)
#   CT_GATE_MODE         enforce (default) | advisory (warn, never block)
#   CT_ENV_MAP           Athena env -> Control Tower env
#                        (default dev=staging,uat=staging,prod=production)
#   CT_REPO_PREFIX       repository id = <prefix><app> (default AIP/)
#   CT_STATE_DIR         files passed between steps (default .ct)
#   CT_IAM_FILE          read-iam.sh output to send (default: run read-iam.sh)
#   CT_FIRST_DEPLOY      true when the service does not exist yet (deploy-release.sh sets it)
#   CT_CONFIG_COMMIT     config repo commit being deployed / applied
#   CT_WAIT_INTERVAL     seconds between polls (default 10)
#   CT_WAIT_TIMEOUT      seconds before wait gives up (default 2700)
#   CT_IMPERSONATE_SA    mint the ID token as this service account (local runs)
#   CT_DEV_MACHINE       local Control Tower only: X-CT-Dev-Machine header, no token
#   PIPELINE_RUN_ID      build id / URL, stored with every record
#   PIPELINE_NAME        stored with the gate record (default athena-deploy)
#   DRY_RUN=1            print the requests, call nothing
# Dependencies: bash, curl, jq, yq v4, gcloud.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

CT_GATE_MODE="${CT_GATE_MODE:-enforce}"
CT_ENV_MAP="${CT_ENV_MAP:-dev=staging,uat=staging,prod=production}"
CT_REPO_PREFIX="${CT_REPO_PREFIX:-AIP/}"
CT_STATE_DIR="${CT_STATE_DIR:-.ct}"
PIPELINE_NAME="${PIPELINE_NAME:-athena-deploy}"
DRY_RUN="${DRY_RUN:-0}"
API=/api/machine/v1

usage() {
  die "usage: ct-gate.sh commit <env> <app> <commit> [git_ref]
                   | build <env> <app> <sha256:digest> <commit> [tag]
                   | check <env> <app>
                   | report <succeeded|failed> [deploy_url]
                   | wait [release_id] | kick [release_id]
                   | switch <env> <app> [release_id]
                   | record <env> <app> <ct_record.json>"
}

[[ "${CT_GATE_MODE}" == enforce || "${CT_GATE_MODE}" == advisory ]] \
  || die "CT_GATE_MODE must be enforce or advisory"
require curl jq
mkdir -p "${CT_STATE_DIR}"

# soft_fail <exit code> <message>: block in enforce mode, warn in advisory mode.
soft_fail() {
  if [[ "${CT_GATE_MODE}" == advisory ]]; then
    echo "WARNING (advisory mode, not blocking): $2" >&2
    exit 0
  fi
  echo "ERROR: $2" >&2
  exit "$1"
}

ct_env_for() {
  local pair
  IFS=',' read -ra pairs <<<"${CT_ENV_MAP}"
  for pair in "${pairs[@]}"; do
    [[ "${pair%%=*}" == "$1" ]] && { echo "${pair#*=}"; return; }
  done
  die "no Control Tower environment for '$1' in CT_ENV_MAP=${CT_ENV_MAP}"
}

id_token() {
  if [[ -n "${CT_IMPERSONATE_SA:-}" ]]; then
    gcloud auth print-identity-token --impersonate-service-account="${CT_IMPERSONATE_SA}" \
      --audiences="${CT_API_URL}" --include-email 2>/dev/null
    return
  fi
  # Cloud Run, GCE, Jenkins on GCE: the metadata server gives the runtime account's token.
  local tok
  tok="$(curl -sf -H 'Metadata-Flavor: Google' \
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity?audience=${CT_API_URL}&format=full" \
    2>/dev/null || true)"
  if [[ "${tok}" == eyJ* ]]; then echo "${tok}"; return; fi
  # Cloud Build with a user-specified service account has no metadata identity
  # endpoint: ask IAM Credentials for an ID token of the runtime account
  # (it needs roles/iam.serviceAccountOpenIdTokenCreator on itself).
  local sa at
  sa="$(curl -sf -H 'Metadata-Flavor: Google' \
    http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/email 2>/dev/null \
    || gcloud config get-value account 2>/dev/null)"
  at="$(gcloud auth print-access-token 2>/dev/null || true)"
  if [[ -n "${sa}" && -n "${at}" ]]; then
    tok="$(curl -sf -X POST -H "Authorization: Bearer ${at}" -H 'Content-Type: application/json' \
      --data-binary "$(jq -n --arg a "${CT_API_URL}" '{audience:$a, includeEmail:true}')" \
      "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/${sa}:generateIdToken" \
      | jq -r '.token // empty' 2>/dev/null || true)"
    if [[ "${tok}" == eyJ* ]]; then echo "${tok}"; return; fi
  fi
  gcloud auth print-identity-token --audiences="${CT_API_URL}" 2>/dev/null
}

# call <METHOD> <path> [json body] [extra header]: call Control Tower.
# Sets RESP_CODE and RESP_BODY. Never prints the ID token.
call() {
  local method="$1" path="$2" body="${3:-}" extra="${4:-}" tmp auth=() hdr=()
  if [[ "${DRY_RUN}" == "1" ]]; then
    echo "   + ${method} ${CT_API_URL:-<CT_API_URL>}${path} ${extra}"
    [[ -z "${body}" ]] || jq . <<<"${body}" | sed 's/^/     /'
    RESP_CODE=000; RESP_BODY='{}'
    return 0
  fi
  [[ -n "${CT_API_URL:-}" ]] || die "CT_API_URL is required"
  if [[ -n "${CT_DEV_MACHINE:-}" ]]; then
    auth=(-H "X-CT-Dev-Machine: ${CT_DEV_MACHINE}")
  else
    local tok
    tok="$(id_token)" || true
    [[ -n "${tok}" ]] || soft_fail 3 "could not get a Google ID token for ${CT_API_URL}"
    auth=(-H "Authorization: Bearer ${tok}")
  fi
  [[ -z "${extra}" ]] || hdr=(-H "${extra}")
  [[ -z "${body}" ]] || hdr+=(-H 'Content-Type: application/json' --data-binary "${body}")
  tmp="$(mktemp)"
  RESP_CODE="$(curl -sS -o "${tmp}" -w '%{http_code}' -X "${method}" "${CT_API_URL%/}${path}" \
    "${auth[@]}" ${hdr[@]+"${hdr[@]}"} || echo 000)"
  RESP_BODY="$(cat "${tmp}")"
  rm -f "${tmp}"
}

# expect <what> <code>...: stop unless RESP_CODE is one of the codes.
expect() {
  local what="$1" code; shift
  [[ "${DRY_RUN}" == "1" ]] && return 0
  for code in "$@"; do [[ "${RESP_CODE}" == "${code}" ]] && return 0; done
  soft_fail 3 "${what} refused (HTTP ${RESP_CODE}): ${RESP_BODY}"
}

print_checks() {
  jq -r '.checks[]? | "     [" + (if .passed then "pass" else "FAIL" end) + "] " + .name
    + (if .passed then "" else ": " + (.message // "") end)' <<<"${RESP_BODY}" || true
}

check_digest() { [[ "$1" =~ ^sha256:[0-9a-f]{64}$ ]] || die "invalid digest '$1' (want sha256:<64 hex>)"; }
check_commit() { [[ "$1" =~ ^[0-9a-f]{40}$ ]] || die "commit must be the full 40-character Git commit ID"; }
null_if_empty() { jq -n --arg v "$1" 'if $v == "" then null else $v end'; }

# release_id [id]: the argument, else the release from the deploy report, else the gate request.
release_id() {
  local rid="${1:-}"
  [[ -n "${rid}" ]] || rid="$(jq -r '.release_id // empty' "${CT_STATE_DIR}/release.json" 2>/dev/null || true)"
  [[ -n "${rid}" ]] || rid="$(jq -r '.request_id // empty' "${CT_STATE_DIR}/gate.json" 2>/dev/null || true)"
  [[ -n "${rid}" || "${DRY_RUN}" == "1" ]] || soft_fail 3 "no release id (no deploy report in ${CT_STATE_DIR})"
  echo "${rid:-<release_id>}"
}

cmd="${1:-}"; shift || true
case "${cmd}" in
  commit)
    [[ $# -ge 3 ]] || usage
    load_env "$1"; APP="$2"; COMMIT="$3"; REF="${4:-}"
    check_commit "${COMMIT}"
    CT_ENVIRONMENT="$(ct_env_for "${ENV}")"
    body="$(jq -n --arg repo "${CT_REPO_PREFIX}${APP}" --arg env "${CT_ENVIRONMENT}" --arg c "${COMMIT}" \
      --argjson ref "$(null_if_empty "${REF}")" --argjson run "$(null_if_empty "${PIPELINE_RUN_ID:-}")" \
      '{source_repo:$repo, environment:$env, commit_id:$c, git_ref:$ref, pipeline_run_id:$run}')"
    log "Control Tower: may ${CT_REPO_PREFIX}${APP} ${COMMIT:0:12} go to ${CT_ENVIRONMENT}?"
    call POST "${API}/commit-checks" "${body}"
    [[ "${DRY_RUN}" == "1" ]] && exit 0
    expect "commit check" 200 201
    print_checks
    echo "${RESP_BODY}" > "${CT_STATE_DIR}/commit-check.json"
    if [[ "$(jq -r .decision <<<"${RESP_BODY}")" != allowed ]]; then
      soft_fail 2 "commit BLOCKED by Control Tower: $(jq -r '.reason // "see checks"' <<<"${RESP_BODY}")"
    fi
    jq -r '"     ALLOWED (" + (.mode // "-") + ")" + (if .image_digest then "; staging image " + .image_digest else "" end)' \
      <<<"${RESP_BODY}"
    ;;

  build)
    [[ $# -ge 4 ]] || usage
    load_env "$1"; APP="$2"; DIGEST="$3"; COMMIT="$4"; TAG="${5:-}"
    check_digest "${DIGEST}"
    check_commit "${COMMIT}"
    CHECK_ID="$(jq -r 'select(.decision == "allowed") | .check_id // empty' "${CT_STATE_DIR}/commit-check.json" 2>/dev/null || true)"
    body="$(jq -n --arg d "${DIGEST}" --arg r "${CT_REPO_PREFIX}${APP}" --arg c "${COMMIT}" \
      --argjson t "$(null_if_empty "${TAG}")" --argjson p "$(null_if_empty "${PIPELINE_RUN_ID:-}")" \
      --argjson k "$(null_if_empty "${CHECK_ID}")" \
      --argjson u "$(null_if_empty "${CT_EVAL_CASES_URI:-}")" --argjson s "$(null_if_empty "${CT_EVAL_CASES_SHA256:-}")" \
      '{image_digest:$d, repo:$r, commit_id:$c, image_tag:$t, pipeline_run_id:$p,
        commit_check_id:$k, eval_cases_uri:$u, eval_cases_sha256:$s}')"
    log "Control Tower: report build ${CT_REPO_PREFIX}${APP} ${COMMIT:0:12} -> ${DIGEST:0:19}..."
    call POST "${API}/builds" "${body}"
    [[ "${DRY_RUN}" == "1" ]] && exit 0
    expect "build report" 200 201
    echo "     build recorded"
    ;;

  check)
    [[ $# -ge 2 ]] || usage
    load_env "$1"; APP="$2"
    require yq
    CT_ENVIRONMENT="$(ct_env_for "${ENV}")"
    MANIFEST="${CONFIG_DIR}/${APP}/service.yaml"
    [[ -f "${MANIFEST}" ]] || die "no ${MANIFEST}"
    IMAGE="$(yq eval '.spec.template.spec.containers[0].image // ""' "${MANIFEST}")"
    [[ "${IMAGE}" == *@sha256:* ]] || die "${MANIFEST}: the image is not pinned to a digest (${IMAGE})"
    DIGEST="${IMAGE##*@}"
    check_digest "${DIGEST}"
    SA="$(yq eval '.spec.template.spec.serviceAccountName // ""' "${MANIFEST}")"
    KEY_SECRET="$(yq eval '[.spec.template.spec.containers[0].env[] | select(.name == "LITELLM_API_KEY") | .valueFrom.secretKeyRef.name][0] // ""' "${MANIFEST}")"
    [[ -n "${SA}" ]] || die "${MANIFEST}: no serviceAccountName"
    [[ -n "${KEY_SECRET}" ]] || die "${MANIFEST}: no LITELLM_API_KEY secret"
    IAM_FILE="${CT_IAM_FILE:-${CT_STATE_DIR}/iam.json}"
    [[ -s "${IAM_FILE}" ]] || bash "${JENKINS_DIR}/read-iam.sh" "${ENV}" "${APP}" > "${IAM_FILE}"
    body="$(jq -n --arg repo "${CT_REPO_PREFIX}${APP}" --arg env "${CT_ENVIRONMENT}" --arg d "${DIGEST}" \
      --arg sa "${SA}" --arg key "${KEY_SECRET}" --arg pipe "${PIPELINE_NAME}" \
      --arg folder "AIPC/cloudrun-athena-${ENV}/${APP}" --argjson commit "$(null_if_empty "${CT_CONFIG_COMMIT:-}")" \
      --argjson first "$([[ "${CT_FIRST_DEPLOY:-false}" == true ]] && echo true || echo false)" \
      --slurpfile iam "${IAM_FILE}" \
      '{source_repo:$repo, environment:$env, image_digest:$d, service_account_email:$sa,
        iam_roles:$iam[0].project_roles, litellm_key_secret_name:$key,
        iam:($iam[0] | {project_id, project_number, bindings, incomplete, read_at}),
        first_deploy:$first, pipeline_name:$pipe, config_repo_folder:$folder, config_commit_id:$commit}')"
    IDEM="${CT_IDEMPOTENCY_KEY:-${PIPELINE_RUN_ID:-local}-${CT_ENVIRONMENT}-${DIGEST:7:12}}"
    log "Control Tower gate: ${CT_REPO_PREFIX}${APP} -> ${CT_ENVIRONMENT} (${CT_GATE_MODE})"
    echo "     image ${DIGEST:0:19}...; runs as ${SA}; key secret ${KEY_SECRET}"
    call POST "${API}/gate-requests" "${body}" "Idempotency-Key: ${IDEM}"
    [[ "${DRY_RUN}" == "1" ]] && exit 0
    expect "gate request" 200 201
    print_checks
    rm -f "${CT_STATE_DIR}/deploy-token"
    jq '{request_id, decision}' <<<"${RESP_BODY}" > "${CT_STATE_DIR}/gate.json"
    if [[ "$(jq -r .decision <<<"${RESP_BODY}")" != allowed ]]; then
      soft_fail 2 "deploy BLOCKED by Control Tower: $(jq -r '.reason // "see checks"' <<<"${RESP_BODY}")"
    fi
    (umask 077; jq -r .deploy_token <<<"${RESP_BODY}" > "${CT_STATE_DIR}/deploy-token")
    jq -r '.otel_resource_attributes // {} | to_entries | map("\(.key)=\(.value)") | join(",")' \
      <<<"${RESP_BODY}" > "${CT_STATE_DIR}/otel-attributes"
    echo "     ALLOWED. Release $(jq -r .request_id <<<"${RESP_BODY}") (token valid until $(jq -r .token_expires_at <<<"${RESP_BODY}"))"
    ;;

  report)
    [[ $# -ge 1 ]] || usage
    RESULT="$1"; URL="${2:-}"
    [[ "${RESULT}" == succeeded || "${RESULT}" == failed ]] || usage
    TOKEN_FILE="${CT_STATE_DIR}/deploy-token"
    if [[ ! -s "${TOKEN_FILE}" ]]; then
      [[ "${DRY_RUN}" == "1" ]] && { echo "   + (no deploy token: dry run)"; exit 0; }
      soft_fail 3 "no deploy token in ${TOKEN_FILE}; nothing to report"
    fi
    RUNTIME='null'
    [[ ! -s "${CT_STATE_DIR}/runtime.json" ]] || RUNTIME="$(jq -c '{service, project, region, revision, tag,
      candidate_url, traffic_percent, previous_revision, first_deploy}' "${CT_STATE_DIR}/runtime.json")"
    body="$(jq -n --rawfile t "${TOKEN_FILE}" --arg r "${RESULT}" --argjson u "$(null_if_empty "${URL}")" \
      --argjson rt "${RUNTIME}" '{deploy_token:($t|rtrimstr("\n")), result:$r, deploy_url:$u, runtime:$rt}')"
    log "Control Tower: deploy ${RESULT}"
    call POST "${API}/deployments" "${body}"
    [[ "${DRY_RUN}" == "1" ]] && exit 0
    expect "deploy report" 200 201
    rm -f "${TOKEN_FILE}"
    jq '{release_id, state: .release_state}' <<<"${RESP_BODY}" > "${CT_STATE_DIR}/release.json"
    jq -r '"     release " + (.release_id // "-") + ": " + (.release_state // "-")
      + "; ticket stage " + (.ticket_stage // "-") + ", status " + (.ticket_status // "-")' <<<"${RESP_BODY}"
    ;;

  wait)
    RID="$(release_id "${1:-}")"
    INTERVAL="${CT_WAIT_INTERVAL:-10}"; TIMEOUT="${CT_WAIT_TIMEOUT:-2700}"
    log "Control Tower: wait for release ${RID}"
    started="$(date +%s)"; last=""; kicks=0
    while true; do
      call GET "${API}/releases/${RID}"
      [[ "${DRY_RUN}" == "1" ]] && exit 0
      expect "release status" 200
      state="$(jq -r .state <<<"${RESP_BODY}")"; next="$(jq -r .next <<<"${RESP_BODY}")"
      if [[ "${state}" != "${last}" ]]; then
        jq -r --arg t "$(date -u +%H:%M:%S)" '"     \($t) \(.state) (next: \(.next))"
          + (if .eval and .eval.pass_rate != null then "; pass rate \(.eval.pass_rate) / threshold \(.eval.threshold)" else "" end)' \
          <<<"${RESP_BODY}"
        last="${state}"
      fi
      case "${next}" in
        done|switch)
          jq '{release_id, state, next}' <<<"${RESP_BODY}" > "${CT_STATE_DIR}/release.json"
          exit 0 ;;
        stop)
          jq -r '.sanity[]? | select(.result != "passed") | "     sanity " + .check + ": " + .result + " " + (.detail // "")' \
            <<<"${RESP_BODY}" || true
          soft_fail 2 "release stopped by Control Tower (${state}): $(jq -r '.reason // "-"' <<<"${RESP_BODY}")" ;;
        kick_eval)
          if (( kicks < 3 )); then
            kicks=$((kicks + 1))
            echo "     the eval job did not start; ask Control Tower again (${kicks}/3)"
            call POST "${API}/releases/${RID}/eval:kick"
          fi ;;
      esac
      (( $(date +%s) - started < TIMEOUT )) || soft_fail 3 "release ${RID} still ${state} after ${TIMEOUT}s"
      sleep "${INTERVAL}"
    done
    ;;

  kick)
    RID="$(release_id "${1:-}")"
    log "Control Tower: start the eval of release ${RID} again"
    call POST "${API}/releases/${RID}/eval:kick"
    [[ "${DRY_RUN}" == "1" ]] && exit 0
    expect "eval kick" 200 201
    jq -r '"     " + .state + " (next: " + .next + ")"' <<<"${RESP_BODY}"
    ;;

  switch)
    [[ $# -ge 2 ]] || usage
    ENV_NAME="$1"; APP="$2"
    RID="$(release_id "${3:-}")"
    log "Control Tower: switch traffic for release ${RID}"
    call GET "${API}/releases/${RID}"
    if [[ "${DRY_RUN}" == "1" ]]; then
      bash "${JENKINS_DIR}/deploy-agent.sh" switch "${ENV_NAME}" "${APP}" "<candidate-revision>"
      call POST "${API}/releases/${RID}/traffic" \
        '{"switch_token":"<one-time token>","result":"succeeded","observed":{"revision":"<candidate-revision>","percent":100}}'
      exit 0
    fi
    expect "release status" 200
    [[ "$(jq -r .next <<<"${RESP_BODY}")" == switch ]] \
      || soft_fail 2 "Control Tower does not allow the switch: state $(jq -r .state <<<"${RESP_BODY}")"
    TOKEN="$(jq -r .switch.token <<<"${RESP_BODY}")"; REV="$(jq -r .switch.revision <<<"${RESP_BODY}")"
    if OBSERVED="$(bash "${JENKINS_DIR}/deploy-agent.sh" switch "${ENV_NAME}" "${APP}" "${REV}" | tail -1)" \
      && [[ "$(jq -r .percent <<<"${OBSERVED}")" == 100 ]]; then
      RESULT=succeeded
    else
      RESULT=failed; OBSERVED="$(jq -n --arg r "${REV}" '{revision:$r, percent:0}')"
    fi
    body="$(jq -n --arg t "${TOKEN}" --arg r "${RESULT}" --argjson o "${OBSERVED}" \
      '{switch_token:$t, result:$r, observed:$o}')"
    call POST "${API}/releases/${RID}/traffic" "${body}"
    expect "traffic report" 200 201
    jq -r '"     release " + (.release_state // "-") + "; ticket " + (.ticket_status // "-")' <<<"${RESP_BODY}"
    [[ "${RESULT}" == succeeded ]] || soft_fail 2 "traffic switch failed; the old revision keeps serving"
    ;;

  record)
    [[ $# -ge 3 ]] || usage
    load_env "$1"; APP="$2"; RECORD="$3"
    [[ -s "${RECORD}" ]] || die "no Terraform record in ${RECORD}"
    CT_ENVIRONMENT="$(ct_env_for "${ENV}")"
    body="$(jq -n --arg repo "${CT_REPO_PREFIX}${APP}" --arg env "${CT_ENVIRONMENT}" --slurpfile rec "${RECORD}" \
      --argjson run "$(null_if_empty "${PIPELINE_RUN_ID:-}")" --argjson commit "$(null_if_empty "${CT_CONFIG_COMMIT:-}")" \
      '{source_repo:$repo, environment:$env, record:$rec[0], terraform:{run_id:$run, config_commit:$commit}}')"
    log "Control Tower: Terraform values for ${CT_REPO_PREFIX}${APP} (${CT_ENVIRONMENT})"
    call POST "${API}/environment-records" "${body}"
    [[ "${DRY_RUN}" == "1" ]] && exit 0
    expect "environment record" 200 201
    jq -r '"     proposal " + .proposal_id + " on " + (.ticket_ref // "-") + ": " + .status' <<<"${RESP_BODY}"
    ;;

  *) usage ;;
esac
```

## `read-iam.sh`

```bash
#!/usr/bin/env bash
# Read the LIVE IAM of one agent's service account (deploy pipeline, before the
# Control Tower gate). The roles come from GCP, never from a person.
#
#   read-iam.sh <env> <app>
#
# Prints one JSON object:
#   {project_id, project_number, project_roles[], bindings[], incomplete[], read_at}
#   project_roles  unconditional project-level roles of the account (gate field iam_roles)
#   bindings       every other binding where the account is a member, as
#                  {resource, role, condition}: conditional project bindings and
#                  bindings on resources in the project
#   incomplete     what could not be read; Control Tower blocks the deploy when
#                  this list is not empty
#
# How: project get-iam-policy, then Cloud Asset search for every resource whose
# policy names the account, then a direct get-iam-policy of each resource found
# and of the manifest's key secret, Cloud Run service and the account itself.
# A direct read replaces the (possibly minutes old) Asset search rows of that
# resource. Resource names use the project ID, not the project number.
#
# Settings: GCLOUD=<path> replaces gcloud (tests). DRY_RUN=1 prints the reads
# and outputs empty lists.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[[ $# -eq 2 ]] || die "usage: read-iam.sh <env> <app>"
load_env "$1"; APP="$2"
require jq yq
GCLOUD="${GCLOUD:-gcloud}"
MANIFEST="${CONFIG_DIR}/${APP}/service.yaml"
[[ -f "${MANIFEST}" ]] || die "no ${MANIFEST}"
SA="$(yq eval '.spec.template.spec.serviceAccountName // ""' "${MANIFEST}")"
KEY_SECRET="$(yq eval '[.spec.template.spec.containers[0].env[] | select(.name == "LITELLM_API_KEY") | .valueFrom.secretKeyRef.name][0] // ""' "${MANIFEST}")"
SERVICE="$(yq eval '.metadata.name' "${MANIFEST}")"
[[ -n "${SA}" ]] || die "${MANIFEST}: no serviceAccountName"
MEMBER="serviceAccount:${SA}"
P="${PROJECT_ID}"
NOW="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

if [[ "${DRY_RUN:-0}" == "1" ]]; then
  {
    echo "   + ${GCLOUD} projects get-iam-policy ${P} --format=json"
    echo "   + ${GCLOUD} asset search-all-iam-policies --scope=projects/${P} --query=policy:${MEMBER} --format=json"
    echo "   + ${GCLOUD} secrets get-iam-policy ${KEY_SECRET} --project=${P} --format=json"
    echo "   + ${GCLOUD} run services get-iam-policy ${SERVICE} --region=${REGION} --project=${P} --format=json"
    echo "   + ${GCLOUD} iam service-accounts get-iam-policy ${SA} --project=${P} --format=json"
  } >&2
  jq -n --arg p "${P}" --arg t "${NOW}" \
    '{project_id:$p, project_number:"", project_roles:[], bindings:[], incomplete:[], read_at:$t}'
  exit 0
fi

INCOMPLETE='[]'
incomplete() { INCOMPLETE="$(jq -c --arg r "$1" '. + [$r]' <<<"${INCOMPLETE}")"; }

# Bindings of one policy (JSON on stdin) where the account is a member.
member_bindings() {  # member_bindings <resource>
  jq -c --arg m "${MEMBER}" --arg r "$1" \
    '[.bindings[]? | select(.members | index($m)) | {resource:$r, role, condition:(.condition.expression // null)}]'
}

NUMBER="$(${GCLOUD} projects describe "${P}" --format='value(projectNumber)' 2>/dev/null || true)"
PROJECT_RES="//cloudresourcemanager.googleapis.com/projects/${P}"

# 1. Project policy -----------------------------------------------------------
PROJECT_ROLES='[]'; BINDINGS='[]'
if policy="$(${GCLOUD} projects get-iam-policy "${P}" --format=json 2>/dev/null)"; then
  rows="$(member_bindings "${PROJECT_RES}" <<<"${policy}")"
  PROJECT_ROLES="$(jq -c '[.[] | select(.condition == null) | .role] | unique' <<<"${rows}")"
  BINDINGS="$(jq -c '[.[] | select(.condition != null)]' <<<"${rows}")"
else
  incomplete "${PROJECT_RES}"
fi

# normalise <full resource name>: project number -> project ID.
normalise() {
  local r="$1"
  [[ -n "${NUMBER}" ]] && r="${r//projects\/${NUMBER}\//projects/${P}/}"
  echo "${r}"
}

# 2. Cloud Asset search: every resource whose policy names the account ---------
ASSET='[]'
if found="$(${GCLOUD} asset search-all-iam-policies --scope="projects/${P}" \
    --query="policy:${MEMBER}" --format=json 2>/dev/null)"; then
  while IFS= read -r item; do
    res="$(normalise "$(jq -r .resource <<<"${item}")")"
    [[ "${res}" == //cloudresourcemanager.googleapis.com/projects/* ]] && continue
    ASSET="$(jq -c --argjson add "$(jq '.policy' <<<"${item}" | member_bindings "${res}")" '. + $add' <<<"${ASSET}")"
  done < <(jq -c '.[]?' <<<"${found}")
else
  incomplete "asset-search:projects/${P}"
fi

# 3. Direct reads -------------------------------------------------------------
# direct_policy <full resource name>: the resource's policy JSON on stdout.
# Exit 0 = read, 3 = the resource does not exist, 4 = no reader for this type, 1 = error.
direct_policy() {
  local r="$1" out err rc=0
  err="$(mktemp)"
  case "${r}" in
    //secretmanager.googleapis.com/projects/*/secrets/*)
      out="$(${GCLOUD} secrets get-iam-policy "${r##*/}" --project="${P}" --format=json 2>"${err}")" || rc=$? ;;
    //run.googleapis.com/projects/*/locations/*/services/*)
      local loc="${r#*/locations/}"; loc="${loc%%/*}"
      out="$(${GCLOUD} run services get-iam-policy "${r##*/}" --region="${loc}" --project="${P}" --format=json 2>"${err}")" || rc=$? ;;
    //iam.googleapis.com/projects/*/serviceAccounts/*)
      out="$(${GCLOUD} iam service-accounts get-iam-policy "${r##*/}" --project="${P}" --format=json 2>"${err}")" || rc=$? ;;
    //storage.googleapis.com/projects/_/buckets/*)
      out="$(${GCLOUD} storage buckets get-iam-policy "gs://${r##*/}" --format=json 2>"${err}")" || rc=$? ;;
    //pubsub.googleapis.com/projects/*/topics/*)
      out="$(${GCLOUD} pubsub topics get-iam-policy "${r##*/}" --project="${P}" --format=json 2>"${err}")" || rc=$? ;;
    //pubsub.googleapis.com/projects/*/subscriptions/*)
      out="$(${GCLOUD} pubsub subscriptions get-iam-policy "${r##*/}" --project="${P}" --format=json 2>"${err}")" || rc=$? ;;
    *) rm -f "${err}"; return 4 ;;
  esac
  if (( rc != 0 )); then
    grep -qiE 'NOT_FOUND|not found|does not exist|could not be found' "${err}" && rc=3 || rc=1
  fi
  rm -f "${err}"
  (( rc == 0 )) && echo "${out}"
  return "${rc}"
}

KNOWN=("//iam.googleapis.com/projects/${P}/serviceAccounts/${SA}"
       "//run.googleapis.com/projects/${P}/locations/${REGION}/services/${SERVICE}")
[[ -n "${KEY_SECRET}" ]] && KNOWN+=("//secretmanager.googleapis.com/projects/${P}/secrets/${KEY_SECRET}")
DIRECT='[]'
while IFS= read -r res; do
  [[ -n "${res}" ]] || continue
  rc=0; policy="$(direct_policy "${res}")" || rc=$?
  case "${rc}" in
    0) DIRECT="$(jq -c --argjson add "$(member_bindings "${res}" <<<"${policy}")" '. + $add' <<<"${DIRECT}")"
       ASSET="$(jq -c --arg r "${res}" '[.[] | select(.resource != $r)]' <<<"${ASSET}")" ;;
    3) ASSET="$(jq -c --arg r "${res}" '[.[] | select(.resource != $r)]' <<<"${ASSET}")" ;;  # not created yet
    4) ;;  # no direct reader: keep the Asset search rows
    *) incomplete "${res}" ;;
  esac
done < <({ printf '%s\n' "${KNOWN[@]}"; jq -r '.[].resource' <<<"${ASSET}"; } | sort -u)

jq -n --arg p "${P}" --arg n "${NUMBER}" --arg t "${NOW}" --argjson roles "${PROJECT_ROLES}" \
  --argjson b "$(jq -c -n --argjson a "${BINDINGS}" --argjson d "${DIRECT}" --argjson s "${ASSET}" \
    '$a + $d + $s | unique_by([.resource, .role, .condition]) | sort_by(.resource, .role)')" \
  --argjson inc "${INCOMPLETE}" \
  '{project_id:$p, project_number:$n, project_roles:$roles, bindings:$b, incomplete:$inc, read_at:$t}'
```

## `deploy-agent.sh`

```bash
#!/usr/bin/env bash
# Deploy ONE agent service after the Control Tower gate allowed it.
#
#   deploy-agent.sh deploy <env> <app>
#       Render a temporary copy of cloudrun-athena-<env>/<app>/service.yaml (the
#       merged manifest is never changed) and apply it:
#         - revision name <service>-r<8 hex of the release id>, tag c<same 8 hex>
#         - OTEL_RESOURCE_ATTRIBUTES from the gate answer
#         - staging (dev/uat): the new revision gets 100% of traffic
#         - production: today's traffic stays as it is, the new revision gets 0%
#           and a tag (the candidate URL for the eval). A brand-new service
#           first gets the parking image (CT_PARKING_IMAGE), so the agent never
#           takes traffic before Control Tower allows the switch.
#       Writes the runtime facts to $CT_STATE_DIR/runtime.json and prints them.
#   deploy-agent.sh switch <env> <app> <revision>
#       Move 100% of traffic to <revision> and remove the other candidate tags.
#       Prints {"revision": ..., "percent": ...} read back from Cloud Run.
#   deploy-agent.sh exists <env> <app>
#       Exit 0 (prints true) when the service exists, else exit 1 (prints false).
#
# Reads $CT_STATE_DIR/gate.json and otel-attributes (written by ct-gate.sh check).
# Settings: CT_STATE_DIR (default .ct), CT_PARKING_IMAGE (first production
# deploy only, by digest), GCLOUD=<path> replaces gcloud for the read calls
# (tests), DRY_RUN=1 prints the changes instead of making them.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { die "usage: deploy-agent.sh deploy <env> <app> | switch <env> <app> <revision> | exists <env> <app>"; }
[[ $# -ge 3 ]] || usage
ACTION="$1"; load_env "$2"; APP="$3"
require yq jq
GCLOUD="${GCLOUD:-gcloud}"
CT_STATE_DIR="${CT_STATE_DIR:-.ct}"
DRY_RUN="${DRY_RUN:-0}"
MANIFEST="${CONFIG_DIR}/${APP}/service.yaml"
[[ -f "${MANIFEST}" ]] || die "no ${MANIFEST}"
SERVICE="$(yq eval '.metadata.name' "${MANIFEST}")"
WHERE=(--region="${REGION}" --project="${PROJECT_ID}")

# run <cmd...>: change something (printed instead in DRY_RUN).
run() {
  if [[ "${DRY_RUN}" == "1" ]]; then echo "   + $*" >&2; else "$@" >&2; fi
}

# describe: the live service as JSON, or nothing when it does not exist.
describe() { ${GCLOUD} run services describe "${SERVICE}" "${WHERE[@]}" --format=json 2>/dev/null || true; }

case "${ACTION}" in
  exists)
    if [[ -n "$(describe)" ]]; then echo true; else echo false; exit 1; fi
    ;;

  deploy)
    IMAGE="$(yq eval '.spec.template.spec.containers[0].image' "${MANIFEST}")"
    [[ "${IMAGE}" == *@sha256:* ]] || die "${MANIFEST}: the image is not pinned to a digest (${IMAGE})"
    RID="$(jq -r '.request_id // empty' "${CT_STATE_DIR}/gate.json" 2>/dev/null || true)"
    [[ -n "${RID}" ]] || die "no allowed gate request in ${CT_STATE_DIR}/gate.json (run ct-gate.sh check first)"
    HEX="$(tr -d '-' <<<"${RID}" | cut -c1-8)"
    REV="${SERVICE}-r${HEX}"; TAG="c${HEX}"
    OTEL="$(cat "${CT_STATE_DIR}/otel-attributes" 2>/dev/null || true)"
    LIVE="$(describe)"
    FIRST=false
    PREVIOUS="$(jq -r '[.status.traffic[]? | select(.percent > 0)] | max_by(.percent) | .revisionName // empty' \
      <<<"${LIVE:-null}")"
    TMP="$(mktemp -d)"; trap 'rm -rf "${TMP}"' EXIT

    # render <out> <image> <revision> <traffic json>
    render() {
      export R_IMAGE="$2" R_REV="$3" R_TRAFFIC="$4" R_OTEL="${OTEL}"
      yq eval '
        .spec.template.metadata.name = strenv(R_REV)
        | .spec.template.spec.containers[0].image = strenv(R_IMAGE)
        | .spec.template.spec.containers[0].env |= ((. // []) | map(select(.name != "OTEL_RESOURCE_ATTRIBUTES"))
            + [{"name": "OTEL_RESOURCE_ATTRIBUTES", "value": strenv(R_OTEL)}])
        | .spec.traffic = (strenv(R_TRAFFIC) | from_json)' "${MANIFEST}" > "$1"
    }

    if [[ "${ENV}" == prod ]]; then
      if [[ -z "${LIVE}" ]]; then
        FIRST=true
        [[ -n "${CT_PARKING_IMAGE:-}" ]] || die "the first production deploy needs CT_PARKING_IMAGE (the parking image by digest)"
        PREVIOUS="${SERVICE}-parking"
        log "First production deploy: parking revision ${PREVIOUS} takes the traffic"
        render "${TMP}/parking.yaml" "${CT_PARKING_IMAGE}" "${PREVIOUS}" \
          "$(jq -cn --arg r "${PREVIOUS}" '[{revisionName:$r, percent:100}]')"
        run gcloud run services replace "${TMP}/parking.yaml" "${WHERE[@]}"
        CURRENT="$(jq -cn --arg r "${PREVIOUS}" '[{revisionName:$r, percent:100}]')"
      else
        CURRENT="$(jq -c '[.status.traffic[] | select(.percent > 0) | {revisionName, percent}]' <<<"${LIVE}")"
      fi
      TRAFFIC="$(jq -c --arg r "${REV}" --arg t "${TAG}" '. + [{revisionName:$r, percent:0, tag:$t}]' <<<"${CURRENT}")"
      PERCENT=0
    else
      TRAFFIC="$(jq -cn --arg r "${REV}" --arg t "${TAG}" '[{revisionName:$r, percent:100, tag:$t}]')"
      PERCENT=100
    fi

    log "Deploy ${SERVICE} revision ${REV} at ${PERCENT}% (tag ${TAG})"
    render "${TMP}/service.yaml" "${IMAGE}" "${REV}" "${TRAFFIC}"
    [[ "${DRY_RUN}" == "1" ]] && sed 's/^/     | /' "${TMP}/service.yaml" >&2
    run gcloud run services replace "${TMP}/service.yaml" "${WHERE[@]}"

    if [[ "${DRY_RUN}" == "1" ]]; then
      URL="https://${SERVICE}-DRY-RUN.a.run.app"; CANDIDATE="https://${TAG}---${SERVICE}-DRY-RUN.a.run.app"
    else
      LIVE="$(describe)"
      URL="$(jq -r '.status.url // empty' <<<"${LIVE}")"
      CANDIDATE="$(jq -r --arg t "${TAG}" '[.status.traffic[]? | select(.tag == $t) | .url][0] // empty' <<<"${LIVE}")"
      [[ -n "${CANDIDATE}" ]] || die "Cloud Run shows no URL for tag ${TAG}"
    fi
    mkdir -p "${CT_STATE_DIR}"
    jq -n --arg s "${SERVICE}" --arg p "${PROJECT_ID}" --arg r "${REGION}" --arg rev "${REV}" --arg t "${TAG}" \
      --arg c "${CANDIDATE}" --argjson pct "${PERCENT}" --arg prev "${PREVIOUS}" --argjson first "${FIRST}" \
      --arg u "${URL}" \
      '{service:$s, project:$p, region:$r, revision:$rev, tag:$t, candidate_url:$c, traffic_percent:$pct,
        previous_revision:(if $prev == "" then null else $prev end), first_deploy:$first, service_url:$u}' \
      | tee "${CT_STATE_DIR}/runtime.json"
    ;;

  switch)
    [[ $# -ge 4 ]] || usage
    REV="$4"
    log "Switch ${SERVICE}: 100% to ${REV}"
    run gcloud run services update-traffic "${SERVICE}" "${WHERE[@]}" --to-revisions="${REV}=100"
    if [[ "${DRY_RUN}" == "1" ]]; then
      jq -cn --arg r "${REV}" '{revision:$r, percent:100}'
      exit 0
    fi
    LIVE="$(describe)"
    OLD_TAGS="$(jq -r --arg r "${REV}" '[.status.traffic[]? | select(.tag != null and .revisionName != $r
      and (.tag | test("^c[0-9a-f]{8}$"))) | .tag] | join(",")' <<<"${LIVE}")"
    [[ -z "${OLD_TAGS}" ]] || run gcloud run services update-traffic "${SERVICE}" "${WHERE[@]}" --remove-tags="${OLD_TAGS}"
    jq -c --arg r "${REV}" '{revision:$r, percent:([.status.traffic[]? | select(.revisionName == $r) | .percent] | add // 0)}' \
      <<<"$(describe)"
    ;;

  *) usage ;;
esac
```

## `deploy-release.sh`

```bash
#!/usr/bin/env bash
# DEPLOY pipeline for ONE agent, after the Platform Engineer merged its image PR.
# Same steps in Cloud Build (pipelines/cloudbuild/deploy.yaml) and Jenkins
# (pipelines/cloudrun/cloudRunDeployPipeline.groovy):
#   1 read-iam.sh          the account's LIVE IAM (project + resources)
#   2 ct-gate.sh check     ask the gate (digest from service.yaml, identity, roles)
#   3 deploy-agent.sh      staging: 100%; production: 0% candidate (parking first time)
#   4 ct-gate.sh report    Control Tower starts the eval job
#   5 ct-gate.sh wait      staging: eval decides; production: eval, then sanity
#   6 ct-gate.sh switch    production only: 100% to the candidate, then live
#
# Usage: deploy-release.sh <env> <app>
# Needs CT_API_URL (see ct-gate.sh for the other CT_* settings).
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[[ $# -eq 2 ]] || die "usage: deploy-release.sh <env> <app>"
ENV_NAME="$1"; APP="$2"
load_env "${ENV_NAME}"
export CT_STATE_DIR="${CT_STATE_DIR:-.ct}/${ENV_NAME}/${APP}"
rm -rf "${CT_STATE_DIR}"; mkdir -p "${CT_STATE_DIR}"
GATE="${JENKINS_DIR}/ct-gate.sh"
DEPLOY="${JENKINS_DIR}/deploy-agent.sh"

export CT_FIRST_DEPLOY=false
if [[ "${ENV_NAME}" == prod ]] && ! bash "${DEPLOY}" exists "${ENV_NAME}" "${APP}" >/dev/null; then
  CT_FIRST_DEPLOY=true
fi

log "1/6 Live IAM of the agent's account"
bash "${JENKINS_DIR}/read-iam.sh" "${ENV_NAME}" "${APP}" > "${CT_STATE_DIR}/iam.json"
jq -r '"     project roles: " + (.project_roles | join(", ")) + "; other bindings: \(.bindings | length)"
  + (if (.incomplete | length) > 0 then "; NOT READ: " + (.incomplete | join(", ")) else "" end)' \
  "${CT_STATE_DIR}/iam.json"

log "2/6 Control Tower gate"
bash "${GATE}" check "${ENV_NAME}" "${APP}"
if [[ "${DRY_RUN:-0}" == "1" ]]; then
  echo '{"request_id":"00000000-0000-0000-0000-000000000000","decision":"allowed"}' > "${CT_STATE_DIR}/gate.json"
fi
# Advisory mode lets a blocked or failed gate call pass with a warning; nothing is deployed then.
if [[ "$(jq -r '.decision // empty' "${CT_STATE_DIR}/gate.json" 2>/dev/null)" != allowed ]]; then
  echo "WARNING: no allowed gate answer; nothing deployed" >&2
  exit 0
fi

log "3/6 Deploy"
if ! bash "${DEPLOY}" deploy "${ENV_NAME}" "${APP}"; then
  bash "${GATE}" report failed || true
  die "deploy failed"
fi

log "4/6 Report the deploy"
bash "${GATE}" report succeeded "$(jq -r '.service_url // empty' "${CT_STATE_DIR}/runtime.json")"

log "5/6 Wait for Control Tower (eval$([[ "${ENV_NAME}" == prod ]] && echo ", sanity"))"
bash "${GATE}" wait

if [[ "${ENV_NAME}" == prod ]]; then
  log "6/6 Switch traffic"
  bash "${GATE}" switch "${ENV_NAME}" "${APP}"
fi
log "Release of ${APP} to ${ENV_NAME} done"
```

## `open-config-pr.sh`

```bash
#!/usr/bin/env bash
# BUILD pipeline, last step: open a PR on the platform (config) repo that pins
# one app's image to a digest. The Platform Engineer reviews and merges it; the
# merge starts the DEPLOY pipeline.
#
#   open-config-pr.sh <env> <app> <sha256:digest> <version>
#
# Branch deploy/<env>/<app>/<version>. The edit is made on a temporary copy
# with update-manifest.sh digest and written through the GitHub API, so the
# local checkout stays unchanged. Prints the PR URL (also in $CT_STATE_DIR/pr-url).
#
# Settings: GITHUB_TOKEN, GITHUB_REPO, GITHUB_BASE, GITHUB_API (see github.sh);
#   SOURCE_COMMIT   the agent commit the image came from (PR text)
#   CT_UI_URL       Control Tower web URL (PR text)
#   CT_STATE_DIR    reads commit-check.json for the ticket ref (default .ct)
#   DRY_RUN=1       print the GitHub calls, change nothing
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
# shellcheck source=github.sh
source "${JENKINS_DIR}/github.sh"

[[ $# -eq 4 ]] || die "usage: open-config-pr.sh <env> <app> <sha256:digest> <version>"
load_env "$1"; APP="$2"; DIGEST="$3"; VERSION="$4"
[[ "${DIGEST}" =~ ^sha256:[0-9a-f]{64}$ ]] || die "invalid digest '${DIGEST}'"
[[ "${VERSION}" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}$ ]] || die "invalid version '${VERSION}'"
require jq yq curl
CT_STATE_DIR="${CT_STATE_DIR:-.ct}"
# Path of the config folder inside the repository.
REPO_DIR="AIPC/cloudrun-athena-${ENV}"

TMP="$(mktemp -d)"; trap 'rm -rf "${TMP}"' EXIT
cp -R "${CONFIG_DIR}/." "${TMP}/"
ATHENA_CONFIG_DIR="${TMP}" bash "${JENKINS_DIR}/update-manifest.sh" "${ENV}" "${APP}" digest "${DIGEST}" | sed 's/^/     /'

CHANGED=()
for f in service.yaml workerpool.yaml job.yaml; do
  if [[ -f "${TMP}/${APP}/${f}" ]] && ! cmp -s "${CONFIG_DIR}/${APP}/${f}" "${TMP}/${APP}/${f}"; then
    CHANGED+=("${f}")
  fi
done
if [[ ${#CHANGED[@]} -eq 0 ]]; then
  echo "     ${REPO_DIR}/${APP} already pins ${DIGEST}; no PR"
  exit 0
fi

TICKET="$(jq -r '.ticket.ref // empty' "${CT_STATE_DIR}/commit-check.json" 2>/dev/null || true)"
BRANCH="deploy/${ENV}/${APP}/${VERSION}"
TITLE="deploy(${ENV}): ${APP} ${VERSION}"
BODY="$(cat <<EOF
Pins \`${APP}\` in \`${REPO_DIR}\` to the image that the build pipeline reported to Control Tower.

| | |
|---|---|
| Ticket | ${TICKET:-not known}${CT_UI_URL:+ (${CT_UI_URL})} |
| Agent commit | \`${SOURCE_COMMIT:-not known}\` |
| Image digest | \`${DIGEST}\` |
| Files | ${CHANGED[*]} |

Merge starts the DEPLOY pipeline. The Control Tower gate checks the commit, the
identity and the live IAM roles again before anything is deployed.
EOF
)"

log "PR ${BRANCH} on ${GITHUB_REPO:-<GITHUB_REPO>}"
gh_create_branch "${BRANCH}"
for f in "${CHANGED[@]}"; do
  gh_put_file "${BRANCH}" "${REPO_DIR}/${APP}/${f}" "${TMP}/${APP}/${f}" "${TITLE} -> ${DIGEST:0:19}"
done
URL="$(gh_open_pr "${BRANCH}" "${TITLE}" "${BODY}")"
mkdir -p "${CT_STATE_DIR}"
echo "${URL}" | tee "${CT_STATE_DIR}/pr-url"
```

## `github.sh`

```bash
# GitHub REST helpers for the pipelines. Source this file; do not run it.
#
# Settings (environment):
#   GITHUB_TOKEN   token with contents + pull-request write on GITHUB_REPO
#   GITHUB_REPO    owner/name of the platform (config) repository
#   GITHUB_BASE    base branch (default main)
#   GITHUB_API     API base URL (default https://api.github.com)
#   DRY_RUN=1      print each call (stderr), change nothing
# Every function sets GH_CODE (HTTP status) and GH_BODY (response body).

GITHUB_BASE="${GITHUB_BASE:-main}"
GITHUB_API="${GITHUB_API:-https://api.github.com}"

# gh_api <METHOD> <path> [json body]
gh_api() {
  local method="$1" path="$2" body="${3:-}" tmp
  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    echo "   + ${method} ${GITHUB_API}${path}" >&2
    [[ -z "${body}" ]] || jq -c 'if .content then .content = "<base64 \(.content | length) chars>" else . end' \
      <<<"${body}" | sed 's/^/     /' >&2
    GH_CODE=000; GH_BODY='{}'
    return 0
  fi
  [[ -n "${GITHUB_TOKEN:-}" && -n "${GITHUB_REPO:-}" ]] || die "GITHUB_TOKEN and GITHUB_REPO are required"
  tmp="$(mktemp)"
  GH_CODE="$(curl -sS -o "${tmp}" -w '%{http_code}' -X "${method}" "${GITHUB_API}${path}" \
    -H "Authorization: Bearer ${GITHUB_TOKEN}" -H 'Accept: application/vnd.github+json' \
    -H 'X-GitHub-Api-Version: 2022-11-28' ${body:+--data-binary "${body}"} || echo 000)"
  GH_BODY="$(cat "${tmp}")"
  rm -f "${tmp}"
}

gh_fail() { die "GitHub $1 failed (HTTP ${GH_CODE}): $(head -c 300 <<<"${GH_BODY}")"; }

# gh_create_branch <branch>: new branch from the head of GITHUB_BASE (an existing branch is kept).
gh_create_branch() {
  local sha
  gh_api GET "/repos/${GITHUB_REPO}/git/ref/heads/${GITHUB_BASE}"
  [[ "${GH_CODE}" == 200 || "${GH_CODE}" == 000 ]] || gh_fail "read ${GITHUB_BASE}"
  sha="$(jq -r '.object.sha // "<base-sha>"' <<<"${GH_BODY}")"
  gh_api POST "/repos/${GITHUB_REPO}/git/refs" \
    "$(jq -n --arg r "refs/heads/$1" --arg s "${sha}" '{ref:$r, sha:$s}')"
  [[ "${GH_CODE}" == 201 || "${GH_CODE}" == 422 || "${GH_CODE}" == 000 ]] || gh_fail "create branch $1"
}

# gh_put_file <branch> <repo path> <local file> <commit message>
gh_put_file() {
  local branch="$1" path="$2" file="$3" msg="$4" sha body
  gh_api GET "/repos/${GITHUB_REPO}/contents/${path}?ref=${branch}"
  sha="$(jq -r '.sha // empty' <<<"${GH_BODY}")"
  body="$(jq -n --arg m "${msg}" --arg c "$(base64 <"${file}" | tr -d '\n')" --arg b "${branch}" \
    --arg s "${sha}" '{message:$m, content:$c, branch:$b} + (if $s == "" then {} else {sha:$s} end)')"
  gh_api PUT "/repos/${GITHUB_REPO}/contents/${path}" "${body}"
  [[ "${GH_CODE}" == 200 || "${GH_CODE}" == 201 || "${GH_CODE}" == 000 ]] || gh_fail "write ${path}"
}

# gh_open_pr <branch> <title> <body markdown>: prints the PR URL (an open PR for the branch is reused).
gh_open_pr() {
  local branch="$1"
  gh_api POST "/repos/${GITHUB_REPO}/pulls" \
    "$(jq -n --arg h "${branch}" --arg b "${GITHUB_BASE}" --arg t "$2" --arg d "$3" \
      '{head:$h, base:$b, title:$t, body:$d}')"
  case "${GH_CODE}" in
    201) jq -r .html_url <<<"${GH_BODY}" ;;
    000) echo "https://github.com/${GITHUB_REPO:-<repo>}/pull/<new>" ;;
    422)
      gh_api GET "/repos/${GITHUB_REPO}/pulls?state=open&head=${GITHUB_REPO%%/*}:${branch}"
      jq -er '.[0].html_url' <<<"${GH_BODY}" || gh_fail "find the open PR for ${branch}"
      ;;
    *) gh_fail "open PR" ;;
  esac
}

# gh_comment <issue or PR number> <file>: post the file as a comment (cut to 60000 characters).
gh_comment() {
  gh_api POST "/repos/${GITHUB_REPO}/issues/$1/comments" \
    "$(jq -n --rawfile b "$2" '{body: ($b | .[0:60000])}')"
  [[ "${GH_CODE}" == 201 || "${GH_CODE}" == 000 ]] || gh_fail "comment on #$1"
}
```

## `changed.sh`

```bash
#!/usr/bin/env bash
# What a commit (or a PR) changes, for the merge-triggered pipelines.
#
#   changed.sh manifests <env>   agent apps whose cloudrun-athena-<env>/<app>/service.yaml changed
#   changed.sh roots             Terraform roots iac/terraform/agents/<agent>/<env> that changed
#                                (a change to iac/terraform/modules/ means every root)
#
# Compared range: BASE_REF...HEAD when BASE_REF is set (a PR), else HEAD~1..HEAD
# (a merge on main). A commit whose message has [skip ci] changes nothing.
# Shallow clones are deepened (with GITHUB_TOKEN for a private GitHub repo).
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[[ $# -ge 1 ]] || die "usage: changed.sh manifests <env> | roots"
cd "${ATHENA_ROOT}"

# origin_url: the origin URL, with GITHUB_TOKEN for a private GitHub repository.
origin_url() {
  local url
  url="$(git remote get-url origin)"
  if [[ -n "${GITHUB_TOKEN:-}" && "${url}" == https://github.com/* ]]; then
    url="https://x-access-token:${GITHUB_TOKEN}@${url#https://}"
  fi
  echo "${url}"
}

if [[ -n "${BASE_REF:-}" ]]; then
  if [[ "$(git rev-parse --is-shallow-repository)" == true ]]; then
    git fetch --quiet --unshallow "$(origin_url)" HEAD
  fi
  git fetch --quiet "$(origin_url)" "+refs/heads/${BASE_REF}:refs/remotes/origin/${BASE_REF}"
  RANGE="origin/${BASE_REF}...HEAD"
else
  if git log -1 --pretty=%B | grep -qF '[skip ci]'; then exit 0; fi
  git rev-parse -q --verify HEAD~1 >/dev/null || git fetch --quiet --deepen=1 "$(origin_url)" HEAD
  RANGE="HEAD~1..HEAD"
fi
PATHS="$(git diff --name-only "${RANGE}")"

case "$1" in
  manifests)
    [[ $# -eq 2 ]] || die "usage: changed.sh manifests <env>"
    grep -E "^AIPC/cloudrun-athena-$2/[^/]+/service\.yaml$" <<<"${PATHS}" | cut -d/ -f3 \
      | grep -v '^aix-infra-' | sort -u || true
    ;;
  roots)
    TF=AIPC/jenkins-ai-platform/iac/terraform
    if grep -q "^${TF}/modules/" <<<"${PATHS}"; then
      find "${TF}/agents" -mindepth 2 -maxdepth 2 -type d | sort
    else
      grep -E "^${TF}/agents/[^/]+/[^/]+/" <<<"${PATHS}" | cut -d/ -f1-7 | sort -u \
        | while read -r d; do [[ -d "${d}" ]] && echo "${d}"; done
    fi
    ;;
  *) die "usage: changed.sh manifests <env> | roots" ;;
esac
```

## `iac-run.sh`

```bash
#!/usr/bin/env bash
# IaC pipeline for ONE agent Terraform root (Control Tower stage 8 / 12).
# Same steps in Cloud Build (iac-plan.yaml / iac-apply.yaml) and Jenkins
# (iac/Jenkinsfile-IAM). The Platform Engineer writes the Terraform.
#
#   iac-run.sh plan  <root>   PR: terraform plan; the plan text goes to
#                             $IAC_OUT/plan-<agent>-<env>.txt (and to the PR as a
#                             comment when PR_NUMBER and GITHUB_TOKEN are set)
#   iac-run.sh apply <root>   merge: terraform apply, then
#                             1 write the account and key secret into
#                               cloudrun-athena-<env>/<app>/service.yaml and commit
#                               it to main with [skip ci] (GitHub API)
#                             2 send the ct_record output to Control Tower
#                               (ct-gate.sh record): a proposal the Platform
#                               Engineer confirms with "Use Terraform values"
#
# <root> = AIPC/jenkins-ai-platform/iac/terraform/agents/<agent>/<env>
# Settings: IAC_OUT (default .iac), PR_NUMBER, GITHUB_* (github.sh), CT_* (ct-gate.sh),
# DRY_RUN=1 (print the terraform and GitHub calls, change nothing).
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
# shellcheck source=github.sh
source "${JENKINS_DIR}/github.sh"

[[ $# -eq 2 ]] || die "usage: iac-run.sh plan|apply <root>"
ACTION="$1"; ROOT="$(cd "$2" && pwd)"
[[ "${ACTION}" == plan || "${ACTION}" == apply ]] || die "action must be plan or apply"
[[ "${ROOT}" =~ /iac/terraform/agents/([a-z0-9-]+)/(dev|uat|prod)$ ]] || die "not an agent root: ${ROOT}"
AGENT="${BASH_REMATCH[1]}"; load_env "${BASH_REMATCH[2]}"
require terraform jq yq
IAC_OUT="${IAC_OUT:-.iac}"; mkdir -p "${IAC_OUT}"
TF=(terraform -chdir="${ROOT}")
tf() { if [[ "${DRY_RUN:-0}" == "1" ]]; then echo "   + terraform $*"; else "${TF[@]}" "$@"; fi; }

log "${ACTION} ${AGENT} (${ENV})"
tf init -input=false -no-color -backend-config="bucket=${TF_STATE_BUCKET}" \
  -backend-config="prefix=agents/${AGENT}/${ENV}"

if [[ "${ACTION}" == plan ]]; then
  PLAN="${IAC_OUT}/plan-${AGENT}-${ENV}.txt"
  tf plan -input=false -no-color -lock-timeout=5m -out=tfplan
  if [[ "${DRY_RUN:-0}" == "1" ]]; then echo "(dry run: no plan)" > "${PLAN}"; else "${TF[@]}" show -no-color tfplan > "${PLAN}"; fi
  if [[ -n "${PR_NUMBER:-}" ]]; then
    { echo "### terraform plan: \`agents/${AGENT}/${ENV}\`"; echo '```'; tail -c 58000 "${PLAN}"; echo '```'; } \
      > "${IAC_OUT}/comment.md"
    gh_comment "${PR_NUMBER}" "${IAC_OUT}/comment.md"
  fi
  tail -5 "${PLAN}"
  exit 0
fi

tf apply -input=false -no-color -lock-timeout=5m -auto-approve
RECORD="${IAC_OUT}/ct-record-${AGENT}-${ENV}.json"
if [[ "${DRY_RUN:-0}" == "1" ]]; then
  APP="$(sed -n 's/^ *app *= *"\(.*\)".*/\1/p' "${ROOT}/main.tf" | head -1)"
  jq -n '{service_account_email:"<from terraform>", litellm_key_secret_name:"<from terraform>"}' > "${RECORD}"
else
  APP="$("${TF[@]}" output -raw app)"
  "${TF[@]}" output -json ct_record > "${RECORD}"
fi
[[ -n "${APP}" ]] || die "the root has no app output"

log "Manifest ${APP} (${ENV}): account + key secret"
MANIFEST="${CONFIG_DIR}/${APP}/service.yaml"
[[ -f "${MANIFEST}" ]] || die "no ${MANIFEST}"
export SA KEY
SA="$(jq -r .service_account_email "${RECORD}")"; KEY="$(jq -r .litellm_key_secret_name "${RECORD}")"
TMP="$(mktemp)"; trap 'rm -f "${TMP}"' EXIT
yq eval '.spec.template.spec.serviceAccountName = strenv(SA)
  | (.spec.template.spec.containers[0].env[] | select(.name == "LITELLM_API_KEY") | .valueFrom.secretKeyRef.name) = strenv(KEY)' \
  "${MANIFEST}" > "${TMP}"
if cmp -s "${MANIFEST}" "${TMP}"; then
  echo "     manifest already has ${SA} and ${KEY}"
else
  gh_put_file "${GITHUB_BASE}" "AIPC/cloudrun-athena-${ENV}/${APP}/service.yaml" "${TMP}" \
    "iac(${ENV}): ${APP} runs as ${SA%@*}, key secret ${KEY} [skip ci]"
  echo "     manifest committed to ${GITHUB_BASE}"
fi

log "Control Tower: Terraform values"
bash "${JENKINS_DIR}/ct-gate.sh" record "${ENV}" "${APP}" "${RECORD}"
```

## `litellm-keyjob.sh`

```bash
#!/usr/bin/env bash
# Make or test one LiteLLM virtual key INSIDE the VPC. The Terraform module
# iac/terraform/modules/agent-identity calls it (local-exec) after it creates
# the agent's key secret.
#
#   litellm-keyjob.sh <env> generate|test
#
# Settings (environment):
#   KEY_ALIAS     LiteLLM key alias (for example ofin-dev)                 required
#   SECRET        Secret Manager secret that receives the key              required
#   MODELS        comma list of models the key may call                    required
#   BUDGET        USD per 30 days (default 50)
#   LITELLM_URL   gateway base URL                                         required
#   ROTATE=1      issue a new key even when the secret already has one
#   PROJECT_ID, REGION, RUNTIME_SA, VPC_CONNECTOR  default from cloudrun-athena-<env>/env.conf
#   DRY_RUN=1     print the gcloud commands
#
# The Cloud Run job athena-litellm-keyjob runs as the gateway account (which
# holds the master key), calls /key/generate and writes the key straight into
# Secret Manager. The master key and the agent key never reach this machine,
# the Terraform state or the logs.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[[ $# -eq 2 ]] || die "usage: litellm-keyjob.sh <env> generate|test"
load_env "$1"; ACTION="$2"
[[ "${ACTION}" == generate || "${ACTION}" == test ]] || die "action must be generate or test"
[[ -n "${KEY_ALIAS:-}" && -n "${SECRET:-}" && -n "${MODELS:-}" && -n "${LITELLM_URL:-}" ]] \
  || die "KEY_ALIAS, SECRET, MODELS and LITELLM_URL are required"
BUDGET="${BUDGET:-50}"; ROTATE="${ROTATE:-0}"
[[ "${BUDGET}" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "BUDGET must be a number"
KEYJOB=athena-litellm-keyjob
GATEWAY_SA="${RUNTIME_SA}@${PROJECT_ID}.iam.gserviceaccount.com"
G=(--project="${PROJECT_ID}" --region="${REGION}" --quiet)

run() { if [[ "${DRY_RUN:-0}" == "1" ]]; then echo "   + $*"; else "$@"; fi; }

# The job script runs in the google-cloud-cli:alpine image (bash, curl, python).
read -r -d '' JOB_SCRIPT <<'JOB' || true
set -euo pipefail
PY="$(gcloud info --format='value(basic.python_location)' 2>/dev/null || true)"; PY="${PY:-python3}"
api() { curl -sS -X "$1" "${LITELLM_URL%/}$2" -H "Authorization: Bearer $3" -H 'Content-Type: application/json' ${4:+--data-binary "$4"}; }
has_key() { gcloud secrets versions access latest --secret="$SECRET" --project="$PROJECT" >/dev/null 2>&1; }
case "$ACTION" in
  generate)
    if has_key && [[ "$ROTATE" != 1 ]]; then echo "key for $KEY_ALIAS already in $SECRET; unchanged"; exit 0; fi
    body=$("$PY" -c 'import json,os;print(json.dumps({"key_alias":os.environ["KEY_ALIAS"],"models":os.environ["MODELS"].split(":"),"max_budget":float(os.environ["BUDGET"]),"budget_duration":"30d","metadata":{"agent":os.environ["KEY_ALIAS"],"managed_by":"terraform"}}))')
    resp=$(api POST /key/generate "$LITELLM_MASTER_KEY" "$body")
    key=$("$PY" -c 'import json,sys;print(json.load(sys.stdin)["key"])' <<<"$resp") || { echo "LiteLLM refused: $(head -c 300 <<<"$resp")"; exit 1; }
    printf '%s' "$key" | gcloud secrets versions add "$SECRET" --project="$PROJECT" --data-file=- >/dev/null
    echo "key for $KEY_ALIAS created (models ${MODELS//:/,}, budget \$$BUDGET / 30d) and stored in $SECRET"
    ;;
  test)
    key=$(gcloud secrets versions access latest --secret="$SECRET" --project="$PROJECT")
    model=${MODELS%%:*}
    body=$("$PY" -c 'import json,sys;print(json.dumps({"model":sys.argv[1],"messages":[{"role":"user","content":"Reply with exactly: gateway ok"}]}))' "$model")
    resp=$(api POST /v1/chat/completions "$key" "$body")
    "$PY" -c 'import json,sys;d=json.load(sys.stdin);print("TEST reply from", d["model"], ":", d["choices"][0]["message"]["content"].strip())' <<<"$resp" || { echo "TEST failed: $(head -c 300 <<<"$resp")"; exit 1; }
    info=$(curl -sS "${LITELLM_URL%/}/key/info" -H "Authorization: Bearer $key")
    "$PY" -c 'import json,sys;i=json.load(sys.stdin)["info"];print("TEST key", i.get("key_alias"), "models", i.get("models"), "spend", i.get("spend"), "of", i.get("max_budget"))' <<<"$info" || true
    ;;
  *) echo "unknown ACTION $ACTION"; exit 2 ;;
esac
JOB
SCRIPT_B64="$(printf '%s' "${JOB_SCRIPT}" | base64 | tr -d '\n')"

log "LiteLLM key ${KEY_ALIAS} (${ACTION}) via ${KEYJOB}"
run gcloud run jobs deploy "${KEYJOB}" "${G[@]}" \
  --image=gcr.io/google.com/cloudsdktool/google-cloud-cli:alpine \
  --service-account="${GATEWAY_SA}" --vpc-connector="${VPC_CONNECTOR}" --vpc-egress=all-traffic \
  --set-secrets=LITELLM_MASTER_KEY=litellm-master-key:latest \
  --set-env-vars="SCRIPT_B64=${SCRIPT_B64}" \
  --command=bash --args=-c,'echo "$SCRIPT_B64" | base64 -d | bash' \
  --max-retries=0 --task-timeout=300 --labels=team=athena-ai
if [[ "${DRY_RUN:-0}" == "1" ]]; then
  run gcloud run jobs execute "${KEYJOB}" "${G[@]}" --wait "--update-env-vars=ACTION=${ACTION},KEY_ALIAS=${KEY_ALIAS},..."
  exit 0
fi
EXEC="$(gcloud run jobs execute "${KEYJOB}" "${G[@]}" --wait --format='value(metadata.name)' \
  --update-env-vars="^##^ACTION=${ACTION}##KEY_ALIAS=${KEY_ALIAS}##MODELS=${MODELS//,/:}##BUDGET=${BUDGET}##SECRET=${SECRET}##PROJECT=${PROJECT_ID}##LITELLM_URL=${LITELLM_URL}##ROTATE=${ROTATE}")" \
  || FAILED=1
sleep 5
gcloud logging read "resource.type=cloud_run_job AND resource.labels.job_name=${KEYJOB} AND labels.\"run.googleapis.com/execution_name\"=\"${EXEC:-none}\" AND textPayload:*" \
  --project="${PROJECT_ID}" --freshness=15m --order=asc --format='value(textPayload)' 2>/dev/null | sed 's/^/     job: /'
[[ "${FAILED:-0}" == 0 ]] || die "job ${KEYJOB} (${ACTION}) failed; see the Cloud Run job logs"
```

## `update-manifest.sh`

```bash
#!/usr/bin/env bash
# Edit one app manifest in cloudrun-athena-<env>/<app>/. It never commits.
#
#   update-manifest.sh <env> <app> digest <sha256:...>
#       Pin the app's own image to an exact digest (<path>/<app>@sha256:...) in
#       service.yaml, job.yaml and workerpool.yaml. open-config-pr.sh uses it on
#       a temporary copy to build the image PR.
#   update-manifest.sh <env> <app> env <NAME> <value>
#       Set the value of env var NAME in service.yaml (first container).
#       bootstrap-athena.sh uses it for AGENT_ENGINE_ID and RAG_CORPUS_ID.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[[ $# -ge 4 ]] || die "usage: update-manifest.sh <env> <app> digest <sha256:...> | env <NAME> <value>"
load_env "$1"
APP="$2"; ACTION="$3"
APP_DIR="${CONFIG_DIR}/${APP}"
[[ -d "${APP_DIR}" ]] || die "no app folder ${APP_DIR}"
require yq

case "${ACTION}" in
  digest)
    [[ "$4" =~ ^sha256:[0-9a-f]{64}$ ]] || die "invalid digest '$4' (want sha256:<64 hex>)"
    export APP SUFFIX="@$4"
    # Image references of the app itself: <path>/<app>:<tag> or <path>/<app>@sha256:...
    sel='select(.image | test("/" + strenv(APP) + "[:@]"))'
    changed=0
    for f in service.yaml workerpool.yaml job.yaml; do
      file="${APP_DIR}/${f}"
      [[ -f "${file}" ]] || continue
      path='.spec.template.spec.containers[]'
      [[ "${f}" == job.yaml ]] && path='.spec.template.spec.template.spec.containers[]'
      [[ "$(yq eval "[${path} | ${sel}] | length" "${file}")" -gt 0 ]] || continue
      old=$(yq eval "[${path} | ${sel} | .image][0]" "${file}")
      # Drop any :tag or @digest after /<app>, then add the digest.
      yq eval -i "(${path} | ${sel} | .image) |= (sub(\"(@sha256:[0-9a-f]+|:[^:/@]+)\$\"; \"\") + strenv(SUFFIX))" "${file}"
      new=$(yq eval "[${path} | ${sel} | .image][0]" "${file}")
      echo "${f}: ${old} -> ${new}"
      changed=1
    done
    [[ "${changed}" == 1 ]] || die "no image for '${APP}' in ${APP_DIR}"
    ;;
  env)
    [[ $# -ge 5 ]] || die "usage: update-manifest.sh <env> <app> env <NAME> <value>"
    export NAME="$4" VALUE="$5"
    file="${APP_DIR}/service.yaml"
    [[ -f "${file}" ]] || die "no service.yaml in ${APP_DIR}"
    found=$(yq eval '[.spec.template.spec.containers[0].env[] | select(.name == strenv(NAME))] | length' "${file}")
    [[ "${found}" -gt 0 ]] || die "env var ${NAME} not in ${file}; add it to the manifest first"
    yq eval -i '(.spec.template.spec.containers[0].env[] | select(.name == strenv(NAME)) | .value) = strenv(VALUE)' "${file}"
    echo "service.yaml: ${NAME}=${VALUE}"
    ;;
  *) die "action must be digest or env" ;;
esac
```

## `ci-tools.sh`

```bash
#!/usr/bin/env bash
# Install the tools the Cloud Build steps need into a shared bin folder
# (default /workspace/bin, kept between steps). Linux amd64 only.
#
#   ci-tools.sh [terraform]
# Then in each step: export PATH=/workspace/bin:$PATH
set -euo pipefail

BIN="${CI_BIN:-/workspace/bin}"
YQ_VERSION=v4.44.3
JQ_VERSION=1.7.1
TERRAFORM_VERSION=1.9.8
mkdir -p "${BIN}"

fetch() {  # fetch <url> <dest>
  [[ -x "$2" ]] || { curl -sSfL -o "$2" "$1"; chmod +x "$2"; }
}

fetch "https://github.com/mikefarah/yq/releases/download/${YQ_VERSION}/yq_linux_amd64" "${BIN}/yq"
fetch "https://github.com/jqlang/jq/releases/download/jq-${JQ_VERSION}/jq-linux-amd64" "${BIN}/jq"
if [[ "${1:-}" == terraform && ! -x "${BIN}/terraform" ]]; then
  curl -sSfL -o /tmp/tf.zip \
    "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/terraform_${TERRAFORM_VERSION}_linux_amd64.zip"
  # The gcloud images keep Python inside the SDK, not always on PATH.
  PY="$(command -v python3 || gcloud info --format='value(basic.python_location)')"
  "${PY}" -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract("terraform", sys.argv[2])' /tmp/tf.zip "${BIN}"
  chmod +x "${BIN}/terraform"
fi
"${BIN}/yq" --version
"${BIN}/jq" --version
[[ ! -x "${BIN}/terraform" ]] || "${BIN}/terraform" version | head -1
```

## `pipelines/cloudbuild/build.yaml`

```yaml
# BUILD pipeline, staging. Cloud Build stand-in for
# pipelines/build/cloudNativeBuildPipeline.groovy (same scripts, same order).
#
# Trigger: tag ^staging-v.+$ on the agent repository (for example ofin-agent),
# service account ct-build. The build config is this file, read from the
# platform repository, so a developer cannot change the pipeline.
#   1 platform        clone the platform repo (the scripts) into platform/
#   2 commit-check    ct-gate.sh commit: is this the commit recorded at stage 9?
#                     blocked -> stop, nothing is built
#   3 pack-build      Cloud Native Buildpacks with uv, then push
#   4 build-report    evals/cases.yaml -> GCS; ct-gate.sh build (digest, commit,
#                     commit check, cases uri + sha256)
#   5 open-pr         open-config-pr.sh: PR that pins
#                     AIPC/cloudrun-athena-dev/<app>/service.yaml to the digest
#
# Substitutions:
#   _APP                  app folder name in AIPC/cloudrun-athena-dev/
#   _APP_PATH             agent code path in the agent repo (default .)
#   _PLATFORM_REPO        owner/name of the platform repo (GitHub)
#   _PLATFORM_REF         platform branch with the scripts (default main)
#   _REGISTRY             Artifact Registry Docker repository
#   _EVAL_CASES_BUCKET    bucket for the eval cases (name only)
#   _CT_API_URL           Control Tower machine API URL
#   _CT_UI_URL            Control Tower web URL (PR text)
#   _CT_GATE_MODE         enforce | advisory
#   _GITHUB_TOKEN_SECRET  Secret Manager secret with the GitHub token
# Built in: TAG_NAME, COMMIT_SHA, BUILD_ID, PROJECT_ID.
substitutions:
  _APP: aix-agent-financial-advisor
  _APP_PATH: "."
  _PLATFORM_REPO: ""
  _PLATFORM_REF: main
  _REGISTRY: asia-southeast2-docker.pkg.dev/devx-cimb-ct-poc/athena-docker-repo
  _EVAL_CASES_BUCKET: devx-cimb-ct-poc-ct-eval-cases
  _CT_API_URL: ""
  _CT_UI_URL: ""
  _CT_GATE_MODE: enforce
  _GITHUB_TOKEN_SECRET: athena-github-token

availableSecrets:
  secretManager:
    - versionName: projects/$PROJECT_ID/secrets/${_GITHUB_TOKEN_SECRET}/versions/latest
      env: GITHUB_TOKEN

options:
  logging: CLOUD_LOGGING_ONLY
  machineType: E2_HIGHCPU_8
  substitutionOption: ALLOW_LOOSE
  env:
    - CT_API_URL=${_CT_API_URL}
    - CT_GATE_MODE=${_CT_GATE_MODE}
    - CT_STATE_DIR=/workspace/.ct
    - PIPELINE_RUN_ID=cloudbuild/$BUILD_ID
    - PIPELINE_NAME=athena-build

timeout: 1800s

steps:
  - id: platform
    name: gcr.io/cloud-builders/git
    entrypoint: bash
    secretEnv: [GITHUB_TOKEN]
    args:
      - -c
      - git clone --quiet --depth=1 --branch="${_PLATFORM_REF}" "https://x-access-token:$${GITHUB_TOKEN}@github.com/${_PLATFORM_REPO}.git" platform

  - id: commit-check
    name: gcr.io/google.com/cloudsdktool/google-cloud-cli:slim
    entrypoint: bash
    args:
      - -c
      - |
        set -euo pipefail
        bash platform/AIPC/jenkins-ai-platform/ci-tools.sh >/dev/null
        export PATH=/workspace/bin:$$PATH
        [[ "$TAG_NAME" =~ ^staging-v[0-9A-Za-z._-]+$ ]] || { echo "tag $TAG_NAME is not staging-v<version>"; exit 1; }
        bash platform/AIPC/jenkins-ai-platform/ct-gate.sh commit dev "${_APP}" "$COMMIT_SHA" "refs/tags/$TAG_NAME"

  - id: pack-build
    name: gcr.io/k8s-skaffold/pack
    entrypoint: pack
    args:
      - build
      - ${_REGISTRY}/${_APP}:$TAG_NAME
      - --builder=gcr.io/buildpacks/builder:google-22
      - --path=${_APP_PATH}
      - --env=GOOGLE_PYTHON_PACKAGE_MANAGER=uv
      - --env=GOOGLE_PYTHON_VERSION=3.11
      - --default-process=web
      - --network=cloudbuild

  - id: push
    name: gcr.io/cloud-builders/docker
    args: [push, "${_REGISTRY}/${_APP}:$TAG_NAME"]

  - id: build-report
    name: gcr.io/google.com/cloudsdktool/google-cloud-cli:slim
    entrypoint: bash
    args:
      - -c
      - |
        set -euo pipefail
        export PATH=/workspace/bin:$$PATH
        DIGEST="$$(gcloud artifacts docker images describe "${_REGISTRY}/${_APP}:$TAG_NAME" --format='value(image_summary.digest)')"
        echo "$$DIGEST" > "$$CT_STATE_DIR/digest"
        CASES="${_APP_PATH}/evals/cases.yaml"
        [[ -f "$$CASES" ]] || { echo "no $$CASES: the eval needs the developer's test cases"; exit 1; }
        export CT_EVAL_CASES_URI="gs://${_EVAL_CASES_BUCKET}/AIP/${_APP}/$COMMIT_SHA/cases.yaml"
        export CT_EVAL_CASES_SHA256="$$(sha256sum "$$CASES" | cut -d' ' -f1)"
        gcloud storage cp --quiet "$$CASES" "$$CT_EVAL_CASES_URI"
        bash platform/AIPC/jenkins-ai-platform/ct-gate.sh build dev "${_APP}" "$$DIGEST" "$COMMIT_SHA" "$TAG_NAME"

  - id: open-pr
    name: gcr.io/google.com/cloudsdktool/google-cloud-cli:slim
    entrypoint: bash
    secretEnv: [GITHUB_TOKEN]
    env:
      - GITHUB_REPO=${_PLATFORM_REPO}
      - SOURCE_COMMIT=$COMMIT_SHA
      - CT_UI_URL=${_CT_UI_URL}
    args:
      - -c
      - |
        set -euo pipefail
        export PATH=/workspace/bin:$$PATH
        VERSION="$TAG_NAME"
        bash platform/AIPC/jenkins-ai-platform/open-config-pr.sh dev "${_APP}" "$$(cat "$$CT_STATE_DIR/digest")" "$${VERSION#staging-v}"
```

## `pipelines/cloudbuild/promote.yaml`

```yaml
# BUILD pipeline, production (no build). Cloud Build stand-in for the
# production branch of pipelines/build/cloudNativeBuildPipeline.groovy.
#
# Trigger: tag ^prod-v.+$ on the agent repository, service account ct-build,
# build config read from the platform repository. The developer puts this tag
# on the SAME commit that passed staging.
#   1 platform   clone the platform repo (the scripts) into platform/
#   2 promote    ct-gate.sh commit: is this the commit approved at stage 11?
#                Control Tower answers with the image digest that passed
#                staging; open-config-pr.sh opens a PR that pins
#                AIPC/cloudrun-athena-prod/<app>/service.yaml to that digest.
#                Nothing is rebuilt: production runs the tested image.
#
# Substitutions: _APP, _PLATFORM_REPO, _PLATFORM_REF, _CT_API_URL, _CT_UI_URL,
# _CT_GATE_MODE, _GITHUB_TOKEN_SECRET (as in build.yaml).
# Built in: TAG_NAME, COMMIT_SHA, BUILD_ID, PROJECT_ID.
substitutions:
  _APP: aix-agent-financial-advisor
  _PLATFORM_REPO: ""
  _PLATFORM_REF: main
  _CT_API_URL: ""
  _CT_UI_URL: ""
  _CT_GATE_MODE: enforce
  _GITHUB_TOKEN_SECRET: athena-github-token

availableSecrets:
  secretManager:
    - versionName: projects/$PROJECT_ID/secrets/${_GITHUB_TOKEN_SECRET}/versions/latest
      env: GITHUB_TOKEN

options:
  logging: CLOUD_LOGGING_ONLY
  substitutionOption: ALLOW_LOOSE
  env:
    - CT_API_URL=${_CT_API_URL}
    - CT_GATE_MODE=${_CT_GATE_MODE}
    - CT_STATE_DIR=/workspace/.ct
    - PIPELINE_RUN_ID=cloudbuild/$BUILD_ID
    - PIPELINE_NAME=athena-promote

timeout: 600s

steps:
  - id: platform
    name: gcr.io/cloud-builders/git
    entrypoint: bash
    secretEnv: [GITHUB_TOKEN]
    args:
      - -c
      - git clone --quiet --depth=1 --branch="${_PLATFORM_REF}" "https://x-access-token:$${GITHUB_TOKEN}@github.com/${_PLATFORM_REPO}.git" platform

  - id: promote
    name: gcr.io/google.com/cloudsdktool/google-cloud-cli:slim
    entrypoint: bash
    secretEnv: [GITHUB_TOKEN]
    env:
      - GITHUB_REPO=${_PLATFORM_REPO}
      - SOURCE_COMMIT=$COMMIT_SHA
      - CT_UI_URL=${_CT_UI_URL}
    args:
      - -c
      - |
        set -euo pipefail
        bash platform/AIPC/jenkins-ai-platform/ci-tools.sh >/dev/null
        export PATH=/workspace/bin:$$PATH
        [[ "$TAG_NAME" =~ ^prod-v[0-9A-Za-z._-]+$ ]] || { echo "tag $TAG_NAME is not prod-v<version>"; exit 1; }
        bash platform/AIPC/jenkins-ai-platform/ct-gate.sh commit prod "${_APP}" "$COMMIT_SHA" "refs/tags/$TAG_NAME"
        DIGEST="$$(jq -r 'select(.mode == "reuse") | .image_digest // empty' "$$CT_STATE_DIR/commit-check.json" 2>/dev/null || true)"
        [[ -n "$$DIGEST" ]] || { echo "Control Tower gave no staging image for this commit; nothing to promote"; exit 1; }
        VERSION="$TAG_NAME"
        bash platform/AIPC/jenkins-ai-platform/open-config-pr.sh prod "${_APP}" "$$DIGEST" "$${VERSION#prod-v}"
```

## `pipelines/cloudbuild/deploy.yaml`

```yaml
# DEPLOY pipeline. Cloud Build stand-in for
# pipelines/cloudrun/cloudRunDeployPipeline.groovy (same scripts, same order).
#
# Triggers on the platform repository, push to main (the Platform Engineer
# merged an image PR), one per environment:
#   deploy-staging  included files AIPC/cloudrun-athena-dev/**   _ENV=dev   service account ct-deploy-stg
#   deploy-prod     included files AIPC/cloudrun-athena-prod/**  _ENV=prod  service account ct-deploy-prod
# Commits with [skip ci] (the IaC manifest writes) do not start a build.
#
# For each agent whose service.yaml changed in the merge (changed.sh), run
# deploy-release.sh: live IAM -> gate -> deploy (staging 100%, production 0%
# candidate, parking first time) -> report -> wait for eval (+ sanity) ->
# production: switch traffic.
#
# Substitutions:
#   _ENV                  dev | prod
#   _CT_API_URL           Control Tower machine API URL
#   _CT_GATE_MODE         enforce | advisory
#   _PARKING_IMAGE        parking image by digest (first production deploy)
#   _GITHUB_TOKEN_SECRET  Secret Manager secret with the GitHub token (to read history)
# Built in: COMMIT_SHA, BUILD_ID, PROJECT_ID.
substitutions:
  _ENV: dev
  _CT_API_URL: ""
  _CT_GATE_MODE: enforce
  _PARKING_IMAGE: ""
  _GITHUB_TOKEN_SECRET: athena-github-token

availableSecrets:
  secretManager:
    - versionName: projects/$PROJECT_ID/secrets/${_GITHUB_TOKEN_SECRET}/versions/latest
      env: GITHUB_TOKEN

options:
  logging: CLOUD_LOGGING_ONLY
  substitutionOption: ALLOW_LOOSE

timeout: 3600s

steps:
  - id: release
    name: gcr.io/google.com/cloudsdktool/google-cloud-cli:slim
    entrypoint: bash
    secretEnv: [GITHUB_TOKEN]
    env:
      - CT_API_URL=${_CT_API_URL}
      - CT_GATE_MODE=${_CT_GATE_MODE}
      - CT_STATE_DIR=/workspace/.ct
      - CT_PARKING_IMAGE=${_PARKING_IMAGE}
      - CT_CONFIG_COMMIT=$COMMIT_SHA
      - PIPELINE_RUN_ID=cloudbuild/$BUILD_ID
      - PIPELINE_NAME=athena-deploy-${_ENV}
    args:
      - -c
      - |
        set -euo pipefail
        bash AIPC/jenkins-ai-platform/ci-tools.sh >/dev/null
        export PATH=/workspace/bin:$$PATH
        APPS="$$(bash AIPC/jenkins-ai-platform/changed.sh manifests "${_ENV}")"
        [[ -n "$$APPS" ]] || { echo "no agent manifest changed in AIPC/cloudrun-athena-${_ENV}"; exit 0; }
        for app in $$APPS; do
          bash AIPC/jenkins-ai-platform/deploy-release.sh "${_ENV}" "$$app"
        done
```

## `pipelines/cloudbuild/iac-plan.yaml`

```yaml
# IaC pipeline, plan. Cloud Build stand-in for the PR branch of
# iac/Jenkinsfile-IAM (same script).
#
# Trigger: pull request to main on the platform repository, included files
# AIPC/jenkins-ai-platform/iac/terraform/agents/** and .../modules/**,
# service account ct-iac. For each changed agent root, iac-run.sh plan runs
# terraform plan and posts the plan text as a PR comment. The Platform Engineer
# reads it before the merge.
#
# Substitutions:
#   _PLATFORM_REPO        owner/name of the platform repo (for the PR comment)
#   _GITHUB_TOKEN_SECRET  Secret Manager secret with the GitHub token
# Built in (PR triggers): _PR_NUMBER, _BASE_BRANCH, BUILD_ID, PROJECT_ID.
substitutions:
  _PLATFORM_REPO: ""
  _GITHUB_TOKEN_SECRET: athena-github-token

availableSecrets:
  secretManager:
    - versionName: projects/$PROJECT_ID/secrets/${_GITHUB_TOKEN_SECRET}/versions/latest
      env: GITHUB_TOKEN

options:
  logging: CLOUD_LOGGING_ONLY
  substitutionOption: ALLOW_LOOSE

timeout: 1200s

steps:
  - id: plan
    name: gcr.io/google.com/cloudsdktool/google-cloud-cli:slim
    entrypoint: bash
    secretEnv: [GITHUB_TOKEN]
    env:
      - GITHUB_REPO=${_PLATFORM_REPO}
      - PR_NUMBER=${_PR_NUMBER}
      - BASE_REF=${_BASE_BRANCH}
      - IAC_OUT=/workspace/.iac
    args:
      - -c
      - |
        set -euo pipefail
        bash AIPC/jenkins-ai-platform/ci-tools.sh terraform >/dev/null
        export PATH=/workspace/bin:$$PATH
        ROOTS="$$(bash AIPC/jenkins-ai-platform/changed.sh roots)"
        [[ -n "$$ROOTS" ]] || { echo "no agent Terraform root changed"; exit 0; }
        for root in $$ROOTS; do
          bash AIPC/jenkins-ai-platform/iac-run.sh plan "$$root"
        done
```

## `pipelines/cloudbuild/iac-apply.yaml`

```yaml
# IaC pipeline, apply. Cloud Build stand-in for the main branch of
# iac/Jenkinsfile-IAM (same script).
#
# Trigger: push to main on the platform repository (the Platform Engineer
# merged the Terraform PR), included files
# AIPC/jenkins-ai-platform/iac/terraform/agents/** and .../modules/**,
# service account ct-iac. For each changed agent root, iac-run.sh apply:
#   terraform apply (account, roles, key secret, LiteLLM key via the key job)
#   -> account + key secret into cloudrun-athena-<env>/<app>/service.yaml,
#      committed to main with [skip ci]
#   -> ct_record to Control Tower (POST /environment-records): a proposal the
#      Platform Engineer confirms at stage 8 / 12
#
# Substitutions:
#   _PLATFORM_REPO        owner/name of the platform repo (manifest commit)
#   _CT_API_URL           Control Tower machine API URL
#   _GITHUB_TOKEN_SECRET  Secret Manager secret with the GitHub token
# Built in: COMMIT_SHA, BUILD_ID, PROJECT_ID.
substitutions:
  _PLATFORM_REPO: ""
  _CT_API_URL: ""
  _GITHUB_TOKEN_SECRET: athena-github-token

availableSecrets:
  secretManager:
    - versionName: projects/$PROJECT_ID/secrets/${_GITHUB_TOKEN_SECRET}/versions/latest
      env: GITHUB_TOKEN

options:
  logging: CLOUD_LOGGING_ONLY
  substitutionOption: ALLOW_LOOSE

timeout: 1800s

steps:
  - id: apply
    name: gcr.io/google.com/cloudsdktool/google-cloud-cli:slim
    entrypoint: bash
    secretEnv: [GITHUB_TOKEN]
    env:
      - GITHUB_REPO=${_PLATFORM_REPO}
      - CT_API_URL=${_CT_API_URL}
      - CT_CONFIG_COMMIT=$COMMIT_SHA
      - PIPELINE_RUN_ID=cloudbuild/$BUILD_ID
      - IAC_OUT=/workspace/.iac
    args:
      - -c
      - |
        set -euo pipefail
        bash AIPC/jenkins-ai-platform/ci-tools.sh terraform >/dev/null
        export PATH=/workspace/bin:$$PATH
        ROOTS="$$(bash AIPC/jenkins-ai-platform/changed.sh roots)"
        [[ -n "$$ROOTS" ]] || { echo "no agent Terraform root changed"; exit 0; }
        for root in $$ROOTS; do
          bash AIPC/jenkins-ai-platform/iac-run.sh apply "$$root"
        done
```

## `pipelines/cloudbuild/ct-switch.yaml`

```yaml
# Production traffic switch, started by hand. Used when the DEPLOY run already
# ended before Control Tower allowed the switch (for example after the
# Platform Engineer fixed a sanity failure and Control Tower ran the check
# again). Same step as the end of deploy-release.sh.
#
# Trigger: manual, service account ct-deploy-prod (the account that asked the
# gate for this release).
# Substitutions:
#   _RELEASE_ID   Control Tower release id (shown on the ticket)
#   _ENV          prod
#   _APP          app folder name in AIPC/cloudrun-athena-prod/
#   _CT_API_URL   Control Tower machine API URL
substitutions:
  _RELEASE_ID: ""
  _ENV: prod
  _APP: aix-agent-financial-advisor
  _CT_API_URL: ""

options:
  logging: CLOUD_LOGGING_ONLY
  substitutionOption: ALLOW_LOOSE

timeout: 600s

steps:
  - id: switch
    name: gcr.io/google.com/cloudsdktool/google-cloud-cli:slim
    entrypoint: bash
    env:
      - CT_API_URL=${_CT_API_URL}
      - PIPELINE_RUN_ID=cloudbuild/$BUILD_ID
    args:
      - -c
      - |
        set -euo pipefail
        bash AIPC/jenkins-ai-platform/ci-tools.sh >/dev/null
        export PATH=/workspace/bin:$$PATH
        [[ -n "${_RELEASE_ID}" ]] || { echo "set _RELEASE_ID"; exit 1; }
        bash AIPC/jenkins-ai-platform/ct-gate.sh switch "${_ENV}" "${_APP}" "${_RELEASE_ID}"
```

## `pipelines/build/cloudNativeBuildPipeline.groovy`

```groovy
// BUILD pipeline: one git tag -> Control Tower asked first -> image -> PR on
// the config repo. It never deploys: the Platform Engineer merges the PR and
// the merge starts pipelines/cloudrun/cloudRunDeployPipeline.groovy.
// Cloud Build runs the same scripts in pipelines/cloudbuild/build.yaml
// (staging) and promote.yaml (production).
//
// Trigger: tag push on the agent repository.
//   staging-v<version>   commit check -> build -> build report -> PR on cloudrun-athena-dev
//   prod-v<version>      commit check (Control Tower returns the digest that passed
//                        staging) -> PR on cloudrun-athena-prod; nothing is rebuilt
// Agents need: bash, git, uv, yq v4, jq, curl, gcloud (+ pack, optional).
// Credential athena-github-token: token that may open PRs on the config repo.
pipeline {
    agent any

    parameters {
        string(name: 'APP', defaultValue: 'aix-agent-financial-advisor', description: 'App folder of this agent repo')
        string(name: 'CT_API_URL', defaultValue: '', description: 'Control Tower machine API URL')
        string(name: 'CT_UI_URL', defaultValue: '', description: 'Control Tower web URL (PR text)')
        string(name: 'CONFIG_REPO', defaultValue: '', description: 'owner/name of the config repo for the PR')
        string(name: 'EVAL_CASES_BUCKET', defaultValue: '', description: 'Bucket for evals/cases.yaml')
        choice(name: 'CT_GATE_MODE', choices: ['enforce', 'advisory'],
               description: 'enforce: a blocked commit stops the build; advisory: it only warns')
    }

    options {
        disableConcurrentBuilds()
        timeout(time: 60, unit: 'MINUTES')
    }

    environment {
        CT_API_URL = "${params.CT_API_URL}"
        CT_GATE_MODE = "${params.CT_GATE_MODE}"
        CT_STATE_DIR = '.ct'
        PIPELINE_RUN_ID = "${env.BUILD_URL}"
        PIPELINE_NAME = "${env.JOB_NAME}"
        SCRIPTS = 'AIPC/jenkins-ai-platform'
    }

    stages {
        stage('Checkout') {
            steps { checkout scm }
        }

        stage('Resolve tag') {
            steps {
                script {
                    def m = (env.TAG_NAME ?: '') =~ /^(staging|prod)-v([0-9A-Za-z._-]+)$/
                    if (!m) { error("Tag '${env.TAG_NAME}' is not staging-v<version> or prod-v<version>") }
                    env.ATHENA_ENV = m[0][1] == 'staging' ? 'dev' : 'prod'
                    env.VERSION = m[0][2]
                    env.SOURCE_COMMIT = sh(returnStdout: true, script: 'git rev-parse HEAD').trim()
                    if (!(params.APP ==~ /[a-z0-9][a-z0-9-]{0,62}/)) { error("Bad app name: ${params.APP}") }
                    echo "${params.APP} ${env.VERSION} (${env.SOURCE_COMMIT}) -> ${env.ATHENA_ENV}"
                }
            }
        }

        stage('Commit check (Control Tower)') {
            steps {
                sh "bash ${SCRIPTS}/ct-gate.sh commit ${env.ATHENA_ENV} ${params.APP} ${env.SOURCE_COMMIT} refs/tags/${env.TAG_NAME}"
            }
        }

        stage('Validate') {
            when { environment name: 'ATHENA_ENV', value: 'dev' }
            steps { sh "bash ${SCRIPTS}/pr-validate.sh dev ${params.APP}" }
        }

        stage('Build & Push') {
            when { environment name: 'ATHENA_ENV', value: 'dev' }
            steps {
                script {
                    def utils = load "${SCRIPTS}/pipelines/utilities/packBuildPush.groovy"
                    utils.packBuildPush(env: 'dev', service: params.APP, tag: env.TAG_NAME)
                }
            }
        }

        stage('IAST Instrumentation') {
            when { environment name: 'ATHENA_ENV', value: 'dev' }
            steps {
                script {
                    def seeker = load "${SCRIPTS}/pipelines/utilities/installIASTSeeker.groovy"
                    seeker.injectSeeker(service: params.APP)
                }
            }
        }

        stage('Build report (Control Tower)') {
            when { environment name: 'ATHENA_ENV', value: 'dev' }
            steps {
                sh """
                    set -eu
                    . AIPC/cloudrun-athena-dev/env.conf
                    IMAGE="\${REGION}-docker.pkg.dev/\${PROJECT_ID}/\${ARTIFACT_REPO}/${params.APP}:${env.TAG_NAME}"
                    gcloud artifacts docker images describe "\${IMAGE}" --format='value(image_summary.digest)' > .ct/digest
                    CASES=AIP/${params.APP}/evals/cases.yaml
                    export CT_EVAL_CASES_URI="gs://${params.EVAL_CASES_BUCKET}/AIP/${params.APP}/${env.SOURCE_COMMIT}/cases.yaml"
                    export CT_EVAL_CASES_SHA256=\$(sha256sum "\${CASES}" | cut -d' ' -f1)
                    gcloud storage cp --quiet "\${CASES}" "\${CT_EVAL_CASES_URI}"
                    bash ${SCRIPTS}/ct-gate.sh build dev ${params.APP} "\$(cat .ct/digest)" ${env.SOURCE_COMMIT} ${env.TAG_NAME}
                """
            }
        }

        stage('Staging digest (Control Tower)') {
            when { environment name: 'ATHENA_ENV', value: 'prod' }
            steps {
                sh "jq -er 'select(.mode == \"reuse\") | .image_digest' .ct/commit-check.json > .ct/digest"
            }
        }

        stage('Open config PR') {
            steps {
                withCredentials([string(credentialsId: 'athena-github-token', variable: 'GITHUB_TOKEN')]) {
                    withEnv(["GITHUB_REPO=${params.CONFIG_REPO}", "CT_UI_URL=${params.CT_UI_URL}"]) {
                        sh "bash ${SCRIPTS}/open-config-pr.sh ${env.ATHENA_ENV} ${params.APP} \"\$(cat .ct/digest)\" ${env.VERSION}"
                    }
                }
            }
        }
    }
}
```

## `pipelines/cloudrun/cloudRunDeployPipeline.groovy`

```groovy
// DEPLOY pipeline: the Platform Engineer merged an image PR on main. For each
// agent whose cloudrun-athena-<env>/<app>/service.yaml changed, deploy-release.sh
// asks the Control Tower gate (live IAM, digest, identity), deploys (staging
// 100%, production 0% candidate), reports, waits for the eval (+ sanity) and,
// in production, switches traffic only when Control Tower allows it.
// Cloud Build runs the same scripts in pipelines/cloudbuild/deploy.yaml.
//
// Trigger: push to main on the config repo touching AIPC/cloudrun-athena-<env>/.
// Commits with [skip ci] (the IaC manifest writes) deploy nothing.
// One job per environment (ATHENA_ENV), each with its own service account.
// Agents need: bash, git, yq v4, jq, curl, gcloud.
pipeline {
    agent any

    parameters {
        choice(name: 'ATHENA_ENV', choices: ['dev', 'prod'], description: 'Environment this job deploys')
        string(name: 'CT_API_URL', defaultValue: '', description: 'Control Tower machine API URL')
        string(name: 'PARKING_IMAGE', defaultValue: '', description: 'Parking image by digest (first production deploy)')
        choice(name: 'CT_GATE_MODE', choices: ['enforce', 'advisory'],
               description: 'enforce: a blocked gate stops the deploy; advisory: it only warns (nothing deployed)')
    }

    options {
        disableConcurrentBuilds()
        timeout(time: 60, unit: 'MINUTES')
    }

    environment {
        CT_API_URL = "${params.CT_API_URL}"
        CT_GATE_MODE = "${params.CT_GATE_MODE}"
        CT_PARKING_IMAGE = "${params.PARKING_IMAGE}"
        CT_STATE_DIR = '.ct'
        PIPELINE_RUN_ID = "${env.BUILD_URL}"
        PIPELINE_NAME = "${env.JOB_NAME}"
    }

    stages {
        stage('Checkout') {
            steps { checkout scm }
        }

        stage('Deploy changed agents') {
            steps {
                script {
                    env.CT_CONFIG_COMMIT = sh(returnStdout: true, script: 'git rev-parse HEAD').trim()
                    def apps = sh(returnStdout: true,
                                  script: "bash AIPC/jenkins-ai-platform/changed.sh manifests ${params.ATHENA_ENV}")
                                 .trim().tokenize('\n')
                    if (apps.isEmpty()) {
                        echo "No agent manifest changed in AIPC/cloudrun-athena-${params.ATHENA_ENV}"
                        return
                    }
                    def deploy = load 'AIPC/jenkins-ai-platform/pipelines/cloudrun/servicePipeline.groovy'
                    apps.each { app -> deploy.deployAgent(env: params.ATHENA_ENV, app: app) }
                }
            }
        }
    }
}
```

## `pipelines/cloudrun/servicePipeline.groovy`

```groovy
// Deploy step for ONE agent: live IAM -> Control Tower gate -> deploy ->
// report -> wait for the eval (+ sanity) -> production: switch traffic.
// Loaded with `load` from cloudRunDeployPipeline.groovy.
def deployAgent(Map cfg) {
    def envName = cfg.env ?: error('deployAgent: env is required')
    def app = cfg.app ?: error('deployAgent: app is required')
    sh "bash AIPC/jenkins-ai-platform/deploy-release.sh '${envName}' '${app}'"
}

return this
```

## `iac/Jenkinsfile-IAM`

```groovy
// IaC pipeline for agent identities (Control Tower stage 8 / 12). The Platform
// Engineer writes the agent's Terraform in iac/terraform/agents/<agent>/<env>.
//   PR to main     terraform plan for each changed root; the plan is posted on the PR
//   merge to main  terraform apply -> account + key secret into the manifest
//                  ([skip ci] commit) -> values to Control Tower as a proposal
// Cloud Build runs the same script in pipelines/cloudbuild/iac-plan.yaml and iac-apply.yaml.
//
// Jenkins: multibranch job on the config repo, Script Path =
// AIPC/jenkins-ai-platform/iac/Jenkinsfile-IAM, filtered to changes under iac/terraform/.
// Agents need: bash, git, terraform, gcloud, yq v4, jq, curl.
// Credential athena-github-token: token that may comment on PRs and write to main.
pipeline {
    agent any

    parameters {
        string(name: 'CT_API_URL', defaultValue: '', description: 'Control Tower machine API URL')
        string(name: 'CONFIG_REPO', defaultValue: '', description: 'owner/name of this repo (PR comments, manifest commit)')
    }

    options {
        disableConcurrentBuilds()
        timeout(time: 45, unit: 'MINUTES')
    }

    environment {
        CT_API_URL = "${params.CT_API_URL}"
        GITHUB_REPO = "${params.CONFIG_REPO}"
        PIPELINE_RUN_ID = "${env.BUILD_URL}"
        IAC_OUT = '.iac'
    }

    stages {
        stage('Checkout') {
            steps { checkout scm }
        }

        stage('Plan') {
            when { changeRequest() }
            steps {
                withCredentials([string(credentialsId: 'athena-github-token', variable: 'GITHUB_TOKEN')]) {
                    withEnv(["BASE_REF=${env.CHANGE_TARGET}", "PR_NUMBER=${env.CHANGE_ID}"]) {
                        sh '''
                            set -eu
                            for root in $(bash AIPC/jenkins-ai-platform/changed.sh roots); do
                              bash AIPC/jenkins-ai-platform/iac-run.sh plan "$root"
                            done
                        '''
                    }
                }
                archiveArtifacts artifacts: '.iac/plan-*.txt', allowEmptyArchive: true
            }
        }

        stage('Apply') {
            when { branch 'main' }
            steps {
                withCredentials([string(credentialsId: 'athena-github-token', variable: 'GITHUB_TOKEN')]) {
                    sh '''
                        set -eu
                        export CT_CONFIG_COMMIT=$(git rev-parse HEAD)
                        for root in $(bash AIPC/jenkins-ai-platform/changed.sh roots); do
                          bash AIPC/jenkins-ai-platform/iac-run.sh apply "$root"
                        done
                    '''
                }
            }
        }
    }
}
```

## `iac/terraform/modules/agent-identity/main.tf`

```hcl
# One agent's runtime identity for one environment (Control Tower stage 8 / 12):
#   service account  agt-<short>-<env>          the agent runs as it; no model access
#   project roles    var.roles                  approved roles only
#   key secret       litellm-key-<short>-<env>  the agent's LiteLLM virtual key
#   LiteLLM key      alias <short>-<env>        made inside the VPC by litellm-keyjob.sh
# The key value never enters the Terraform state: the key job writes it straight
# into the secret.

locals {
  account_id = "agt-${var.short}-${var.environment}"
  secret_id  = "litellm-key-${var.short}-${var.environment}"
  key_alias  = "${var.short}-${var.environment}"
  member     = "serviceAccount:${google_service_account.agent.email}"
  labels = {
    team        = "athena-ai"
    environment = var.environment
    agent       = var.short
  }
}

resource "google_service_account" "agent" {
  project      = var.project_id
  account_id   = local.account_id
  display_name = "Agent ${var.app} (${var.environment})"
  description  = "Runtime identity; recorded on the Control Tower ticket. No model access."
}

resource "google_project_iam_member" "roles" {
  for_each = toset(var.roles)
  project  = var.project_id
  role     = each.value
  member   = local.member
}

# The DEPLOY pipeline deploys the service as this account.
resource "google_service_account_iam_member" "deployers" {
  for_each           = toset(var.deployer_service_accounts)
  service_account_id = google_service_account.agent.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${each.value}"
}

resource "google_secret_manager_secret" "key" {
  project   = var.project_id
  secret_id = local.secret_id
  labels    = local.labels
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_iam_member" "agent" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = local.member
}

resource "google_secret_manager_secret_iam_member" "gateway" {
  for_each  = toset(["roles/secretmanager.secretVersionAdder", "roles/secretmanager.secretAccessor"])
  project   = var.project_id
  secret_id = google_secret_manager_secret.key.secret_id
  role      = each.value
  member    = "serviceAccount:${var.gateway_service_account}"
}

# New key on create and when the alias, models, budget or key_version change.
# The old key stays valid in LiteLLM until someone revokes it there.
resource "terraform_data" "litellm_key" {
  count            = var.make_key ? 1 : 0
  triggers_replace = [local.key_alias, local.secret_id, join(",", var.models), var.budget, var.key_version]

  provisioner "local-exec" {
    command = "bash '${abspath("${path.module}/../../../../litellm-keyjob.sh")}' ${var.environment} generate"
    environment = {
      KEY_ALIAS     = local.key_alias
      SECRET        = local.secret_id
      MODELS        = join(",", var.models)
      BUDGET        = tostring(var.budget)
      LITELLM_URL   = var.litellm_url
      ROTATE        = "1"
      PROJECT_ID    = var.project_id
      REGION        = var.region
      RUNTIME_SA    = split("@", var.gateway_service_account)[0]
      VPC_CONNECTOR = var.vpc_connector
    }
  }

  depends_on = [google_secret_manager_secret_iam_member.gateway]
}
```

## `iac/terraform/modules/agent-identity/outputs.tf`

```hcl
output "app" {
  description = "App folder name; iac-run.sh writes the manifest of this app."
  value       = var.app
}

# The record for Control Tower (POST /environment-records). iam_roles are the
# project roles; iam_bindings are the roles of the account on resources, with
# the same full resource names that read-iam.sh reports at deploy time.
output "ct_record" {
  value = {
    runtime               = "cloud_run"
    gcp_project           = var.project_id
    service_account_email = google_service_account.agent.email
    iam_roles             = sort(var.roles)
    iam_bindings = [{
      resource  = "//secretmanager.googleapis.com/projects/${var.project_id}/secrets/${local.secret_id}"
      role      = "roles/secretmanager.secretAccessor"
      condition = null
    }]
    litellm_key_secret_name = local.secret_id
    litellm_key_alias       = local.key_alias
    budget                  = var.budget
    config_repo_folder      = "AIPC/cloudrun-athena-${var.environment}/${var.app}"
  }
}
```

## `iac/terraform/modules/agent-identity/variables.tf`

```hcl
variable "project_id" {
  description = "Project the agent runs in."
  type        = string
}

variable "region" {
  description = "Region of the LiteLLM key job (Cloud Run)."
  type        = string
}

variable "environment" {
  description = "Athena environment: dev, uat or prod."
  type        = string
  validation {
    condition     = contains(["dev", "uat", "prod"], var.environment)
    error_message = "environment must be dev, uat or prod."
  }
}

variable "short" {
  description = "Short agent name used in resource names (for example ofin)."
  type        = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,18}$", var.short))
    error_message = "short must be 2-19 characters: a-z, 0-9, -."
  }
}

variable "app" {
  description = "App folder name in cloudrun-athena-<env>/ (for example aix-agent-financial-advisor)."
  type        = string
}

variable "roles" {
  description = "Project roles of the agent account. Never a model role: agents call models only through LiteLLM."
  type        = list(string)
  default     = ["roles/cloudtrace.agent"]
  validation {
    condition = alltrue([
      for r in var.roles : !can(regex("^roles/(aiplatform|ml)\\.", r)) && !contains(["roles/owner", "roles/editor"], r)
    ])
    error_message = "roles must not include roles/aiplatform.*, roles/ml.*, roles/owner or roles/editor."
  }
}

variable "models" {
  description = "LiteLLM models the agent's key may call."
  type        = list(string)
}

variable "budget" {
  description = "LiteLLM key budget in USD per 30 days."
  type        = number
}

variable "key_version" {
  description = "Raise by one to issue a new LiteLLM key (rotation). A change of models or budget also issues a new key."
  type        = number
  default     = 1
}

variable "gateway_service_account" {
  description = "LiteLLM gateway account email (holds the master key, writes the agent key into the secret)."
  type        = string
}

variable "litellm_url" {
  description = "LiteLLM gateway base URL."
  type        = string
}

variable "vpc_connector" {
  description = "Serverless VPC Access connector of the key job (LiteLLM has internal ingress)."
  type        = string
}

variable "deployer_service_accounts" {
  description = "Accounts that deploy the agent's Cloud Run service as this account (the DEPLOY pipeline)."
  type        = list(string)
  default     = []
}

variable "make_key" {
  description = "Run the LiteLLM key job after the secret exists. Set false to plan or test without the gateway."
  type        = bool
  default     = true
}
```

## `iac/terraform/modules/agent-identity/versions.tf`

```hcl
terraform {
  required_version = ">= 1.5"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}
```

## `iac/terraform/agents/ofin/dev/main.tf`

```hcl
# Ofin (aix-agent-financial-advisor), staging identity: Control Tower stage 8.
# The Platform Engineer owns this file. PR -> terraform plan (posted on the PR);
# merge -> terraform apply -> manifest + values to Control Tower (iac-run.sh).
terraform {
  required_version = ">= 1.5"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }

  # Partial config; iac-run.sh passes the bucket and prefix agents/ofin/dev.
  backend "gcs" {}
}

provider "google" {
  project = "devx-cimb-ct-poc"
  region  = "asia-southeast2"
}

module "agent" {
  source = "../../../modules/agent-identity"

  project_id  = "devx-cimb-ct-poc"
  region      = "asia-southeast2"
  environment = "dev"
  short       = "ofin"
  app         = "aix-agent-financial-advisor"

  roles  = ["roles/cloudtrace.agent"]
  models = ["gemini-3.5-flash-sg"]
  budget = 50

  gateway_service_account   = "sa-athena-litellm-dev@devx-cimb-ct-poc.iam.gserviceaccount.com"
  litellm_url               = "https://aix-infra-litellm-66036035638.asia-southeast2.run.app"
  vpc_connector             = "athena-connector"
  deployer_service_accounts = ["ct-deploy-stg@devx-cimb-ct-poc.iam.gserviceaccount.com"]
}

output "app" {
  value = module.agent.app
}

output "ct_record" {
  value = module.agent.ct_record
}
```

## `parking/Dockerfile`

```
# Parking image for the first production deploy (see app.py).
# Build once per project, then give its digest to the DEPLOY pipeline
# (_PARKING_IMAGE) and to Control Tower (setting parking_image_digest):
#   gcloud builds submit AIPC/jenkins-ai-platform/parking \
#     --tag=asia-southeast2-docker.pkg.dev/<project>/athena-docker-repo/athena-parking:1
FROM python:3.12-slim
WORKDIR /app
COPY app.py .
USER nobody
CMD ["python", "app.py"]
```

## `parking/app.py`

```python
"""Parking revision for a brand-new production service.

Cloud Run cannot create a service with 0% traffic, so the first production
deploy puts this image in front: /health answers 200 (the startup probe
passes), every other path answers 503. The real agent then deploys at 0% and
takes traffic only after Control Tower allows the switch.
"""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer


class Parking(BaseHTTPRequestHandler):
    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _answer(self) -> None:
        if self.path.split("?", 1)[0] == "/health":
            self._send(200, {"status": "ok", "revision": os.environ.get("K_REVISION", "")})
        else:
            self._send(
                503, {"error": "not live yet", "detail": "waiting for the Control Tower switch"}
            )

    do_GET = do_POST = do_PUT = do_DELETE = _answer

    def log_message(self, *args) -> None:  # keep the logs quiet
        pass


if __name__ == "__main__":
    HTTPServer(("", int(os.environ.get("PORT", "8080"))), Parking).serve_forever()
```

