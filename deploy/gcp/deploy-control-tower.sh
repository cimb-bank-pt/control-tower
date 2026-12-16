#!/usr/bin/env bash
# Deploy Control Tower to Google Cloud. Idempotent: run it again to update.
#
#   PROJECT_ID=devx-cimb-ct-poc REGION=asia-southeast2 \
#   BOOTSTRAP_ADMINS=a@x.com,b@x.com \
#   IAP_MEMBERS=user:a@x.com \          (first people only; Admins add the rest on the Admin page)
#   BUILD_SA=ct-build@p... DEPLOY_STAGING_SA=ct-deploy-stg@p... DEPLOY_PROD_SA=ct-deploy-prod@p... \
#   EVAL_SA=ct-eval@p... SANITY_SA=ct-sanity@p... IAC_SA=ct-iac@p... \
#   bash deploy/gcp/deploy-control-tower.sh
#
# Creates (prefix cimb-tower-, label purpose=control-tower-poc):
#   Artifact Registry repo, runtime service account, Cloud SQL Postgres 16
#   instance, secrets (DB passwords and URLs, deploy-token signing key), the
#   uploads bucket, the image (Cloud Build), the DB setup job (roles, migration,
#   seed), the web service (IAP) and the API service (pipelines), the BigQuery
#   warehouse dataset with a Cloud SQL connection and a 15-minute copy of the
#   audit log and ticket tables.
# Options: SKIP_BUILD=1 (reuse IMAGE=...), SKIP_WAREHOUSE=1.
#   PREFIX=ct        names: ct-api, ct-run, ct-db-*, ct-token-key, Cloud SQL ct-pg
#   DB_HOST=<name>   the Cloud SQL instance exists already (aix-terraform-platform) and has no
#                    public IP: connect over TCP to this host (the PSC DNS name), TLS
#                    sslmode=${DB_SSLMODE:-require}, no Cloud SQL connector. The postgres password
#                    is read from the secret ${PREFIX}-db-admin.
#   NETWORK=<vpc> SUBNET=<subnet>   Direct VPC egress, all traffic (job and services)
#   SKIP_WEB=1       API only: no web service, no IAP (people use ClickUp)
#   MIN_SCALE=0      minimum instances of the services (default 1)
#   DEMO=1           demo deployment (CT_ENV=demo): the seeded demo people
#                    (@demo.local, roles approved) exist, and a real Admin can
#                    act as any of them, so one person walks the whole journey.
#                    Never for the bank's real deployment.
set -euo pipefail

P="${PROJECT_ID:?set PROJECT_ID}"; R="${REGION:-asia-southeast2}"
PREFIX="${PREFIX:-cimb-tower}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; ROOT="$(cd "${HERE}/../.." && pwd)"
NUM="$(gcloud projects describe "${P}" --format='value(projectNumber)')"
SQL="${PREFIX}-pg"; CONN="${P}:${R}:${SQL}"; DB=control_tower
REPO="${PREFIX}"; RUN_SA="${PREFIX}-run@${P}.iam.gserviceaccount.com"
BUCKET="${PREFIX}-uploads-${NUM}"
WEB="${PREFIX}-web"; API="${PREFIX}-api"
API_URL="https://${API}-${NUM}.${R}.run.app"; WEB_URL="https://${WEB}-${NUM}.${R}.run.app"
DATASET="${DATASET:-cimb_tower_warehouse}"
if [[ "${DEMO:-0}" == 1 ]]; then
  CT_ENV_VALUE=demo; ACT_AS=true; SEED_DEMO=1
else
  CT_ENV_VALUE=prod; ACT_AS=false; SEED_DEMO=0
fi
G=(--project="${P}" --quiet)
log() { echo "===> $*"; }
# retry <cmd...>: IAM needs a few seconds before a new account can get roles.
retry() { local i; for i in 1 2 3 4 5 6 7 8; do "$@" && return 0; sleep 10; done; "$@"; }
json_list() { python3 -c 'import json,sys;print(json.dumps([x for x in sys.argv[1].split(",") if x]))' "$1"; }

log "Control Tower -> ${P} / ${R} (CT_ENV=${CT_ENV_VALUE}, act as demo people: ${ACT_AS})"

log "1. Registry, runtime account, bucket"
[[ "${SKIP_BUILD:-0}" == 1 ]] || gcloud artifacts repositories describe "${REPO}" "${G[@]}" --location="${R}" >/dev/null 2>&1 \
  || gcloud artifacts repositories create "${REPO}" "${G[@]}" --location="${R}" --repository-format=docker \
       --labels=purpose=control-tower-poc >/dev/null
gcloud iam service-accounts describe "${RUN_SA}" "${G[@]}" >/dev/null 2>&1 \
  || gcloud iam service-accounts create "${PREFIX}-run" "${G[@]}" --display-name="Control Tower runtime" >/dev/null
# The Cloud SQL connector needs this role. Over PSC (DB_HOST) there is no connector.
[[ -n "${DB_HOST:-}" ]] || retry gcloud projects add-iam-policy-binding "${P}" --member="serviceAccount:${RUN_SA}" \
  --role=roles/cloudsql.client --condition=None --quiet >/dev/null
gcloud storage buckets describe "gs://${BUCKET}" "${G[@]}" >/dev/null 2>&1 \
  || gcloud storage buckets create "gs://${BUCKET}" "${G[@]}" --location="${R}" \
       --uniform-bucket-level-access --public-access-prevention >/dev/null
retry gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" "${G[@]}" \
  --member="serviceAccount:${RUN_SA}" --role=roles/storage.objectUser >/dev/null

log "2. Cloud SQL ${SQL} (Postgres 16)"
if [[ -n "${DB_HOST:-}" ]]; then
  gcloud sql instances describe "${SQL}" "${G[@]}" >/dev/null \
    || { echo "ERROR: ${SQL} not found; with DB_HOST it must exist (aix-terraform-platform)" >&2; exit 1; }
elif ! gcloud sql instances describe "${SQL}" "${G[@]}" >/dev/null 2>&1; then
  gcloud secrets describe "${PREFIX}-db-admin" "${G[@]}" >/dev/null 2>&1 || {
    gcloud secrets create "${PREFIX}-db-admin" "${G[@]}" --replication-policy=automatic >/dev/null
    openssl rand -hex 24 | tr -d '\n' | gcloud secrets versions add "${PREFIX}-db-admin" "${G[@]}" --data-file=- >/dev/null; }
  gcloud sql instances create "${SQL}" "${G[@]}" --region="${R}" --database-version=POSTGRES_16 \
    --edition=ENTERPRISE --tier=db-g1-small --storage-size=10 --no-deletion-protection \
    --root-password="$(gcloud secrets versions access latest --secret="${PREFIX}-db-admin" "${G[@]}")"
fi
until [[ "$(gcloud sql instances describe "${SQL}" "${G[@]}" --format='value(state)')" == RUNNABLE ]]; do
  echo "     waiting for ${SQL}..."; sleep 20
done

log "3. Secrets"
secret_put() {  # secret_put <name> <value>  (only when the secret has no version yet)
  gcloud secrets describe "$1" "${G[@]}" >/dev/null 2>&1 \
    || gcloud secrets create "$1" "${G[@]}" --replication-policy=automatic --labels=purpose=control-tower-poc >/dev/null
  if [[ -z "$(gcloud secrets versions list "$1" "${G[@]}" --filter=state=ENABLED --limit=1 --format='value(name)')" ]]; then
    printf '%s' "$2" | gcloud secrets versions add "$1" "${G[@]}" --data-file=- >/dev/null
    echo "     $1: set"
  else
    echo "     $1: unchanged"
  fi
}
secret_get() { gcloud secrets versions access latest --secret="$1" "${G[@]}"; }
for s in owner app reader; do secret_put "${PREFIX}-db-${s}-pw" "$(openssl rand -hex 24)"; done
ADMIN_PW="$(secret_get "${PREFIX}-db-admin")"; OWNER_PW="$(secret_get "${PREFIX}-db-owner-pw")"
APP_PW="$(secret_get "${PREFIX}-db-app-pw")"; READER_PW="$(secret_get "${PREFIX}-db-reader-pw")"
# at <database>: where the database is. Unix socket of the Cloud SQL connector, or TCP to DB_HOST.
if [[ -n "${DB_HOST:-}" ]]; then
  at() { echo "@${DB_HOST}:5432/$1?sslmode=${DB_SSLMODE:-require}"; }
else
  at() { echo "@/$1?host=/cloudsql/${CONN}"; }
fi
secret_put "${PREFIX}-db-url-admin" "postgresql+psycopg://postgres:${ADMIN_PW}$(at postgres)"
secret_put "${PREFIX}-db-url-owner" "postgresql+psycopg://ct_owner:${OWNER_PW}$(at "${DB}")"
secret_put "${PREFIX}-db-url-app" "postgresql+psycopg://ct_app:${APP_PW}$(at "${DB}")"
KEYFILE="$(mktemp)"; openssl ecparam -name prime256v1 -genkey -noout 2>/dev/null \
  | openssl pkcs8 -topk8 -nocrypt -out "${KEYFILE}" 2>/dev/null
secret_put "${PREFIX}-token-key" "$(cat "${KEYFILE}")"; rm -f "${KEYFILE}"
for s in db-url-admin db-url-owner db-url-app db-owner-pw db-app-pw db-reader-pw token-key; do
  retry gcloud secrets add-iam-policy-binding "${PREFIX}-${s}" "${G[@]}" --member="serviceAccount:${RUN_SA}" \
    --role=roles/secretmanager.secretAccessor >/dev/null
done

log "4. Image"
if [[ "${SKIP_BUILD:-0}" != 1 ]]; then
  IMAGE="${R}-docker.pkg.dev/${P}/${REPO}/control-tower:$(date -u +%Y%m%d-%H%M%S)"
  gcloud builds submit "${ROOT}" "${G[@]}" --region="${R}" --tag="${IMAGE}" --timeout=1800s \
    > "${LOG_DIR:-/tmp}/control-tower-build.log" 2>&1 || { tail -30 "${LOG_DIR:-/tmp}/control-tower-build.log"; exit 1; }
fi
: "${IMAGE:?set IMAGE when SKIP_BUILD=1}"
echo "     ${IMAGE}"

BOOT_JSON="$(json_list "${BOOTSTRAP_ADMINS:?set BOOTSTRAP_ADMINS}")"
# One service account per pipeline or job, one allow-list entry per machine API key.
ALLOW_JSON="$(python3 -c '
import json, os
e = lambda k: [x for x in [os.environ.get(k, "")] if x]
deployers = e("DEPLOY_STAGING_SA") + e("DEPLOY_PROD_SA")
print(json.dumps({
    "commit-checks": e("BUILD_SA"), "builds": e("BUILD_SA"),
    "gate:staging": e("DEPLOY_STAGING_SA"), "gate:production": e("DEPLOY_PROD_SA"),
    "deployments": deployers, "releases": deployers, "traffic": e("DEPLOY_PROD_SA"),
    "evals": e("EVAL_SA"), "sanity": e("SANITY_SA"), "terraform": e("IAC_SA"),
}))')"

# How the job and the services reach the database and the network.
DB_FLAGS=(); NET_FLAGS=()
if [[ -n "${DB_HOST:-}" ]]; then
  ANNOTATIONS=""
else
  DB_FLAGS=(--set-cloudsql-instances="${CONN}")
  ANNOTATIONS="        run.googleapis.com/cloudsql-instances: ${CONN}"
fi
if [[ -n "${NETWORK:-}" ]]; then
  NET_FLAGS=(--network="${NETWORK}" --subnet="${SUBNET:?set SUBNET with NETWORK}" --vpc-egress=all-traffic)
  ANNOTATIONS="${ANNOTATIONS:+${ANNOTATIONS}
}        run.googleapis.com/network-interfaces: '[{\"network\":\"${NETWORK}\",\"subnetwork\":\"${SUBNET}\"}]'
        run.googleapis.com/vpc-access-egress: all-traffic"
fi

log "5. Database setup job (roles, migration, seed)"
gcloud run jobs deploy "${PREFIX}-db-init" "${G[@]}" --region="${R}" --image="${IMAGE}" \
  --service-account="${RUN_SA}" ${DB_FLAGS[@]+"${DB_FLAGS[@]}"} ${NET_FLAGS[@]+"${NET_FLAGS[@]}"} \
  --set-secrets="CT_ADMIN_DATABASE_URL=${PREFIX}-db-url-admin:latest,CT_MIGRATION_DATABASE_URL=${PREFIX}-db-url-owner:latest,CT_DATABASE_URL=${PREFIX}-db-url-app:latest,CT_OWNER_PASSWORD=${PREFIX}-db-owner-pw:latest,CT_APP_PASSWORD=${PREFIX}-db-app-pw:latest,CT_READER_PASSWORD=${PREFIX}-db-reader-pw:latest" \
  --set-env-vars="^##^CT_ENV=${CT_ENV_VALUE}##CT_SEED_DEMO=${SEED_DEMO}##CT_BOOTSTRAP_ADMINS=${BOOT_JSON}" \
  --command=python --args=scripts/cloud_db_init.py --max-retries=0 --task-timeout=600 \
  --labels=purpose=control-tower-poc >/dev/null
gcloud run jobs execute "${PREFIX}-db-init" "${G[@]}" --region="${R}" --wait >/dev/null
echo "     database ready"

log "6. Services"
render() {  # render <service> <component> <invoker_iam_disabled>
  SERVICE="$1" COMPONENT="$2" INVOKER_IAM_DISABLED="$3" IMAGE="${IMAGE}" RUNTIME_SA="${RUN_SA}" \
  PREFIX="${PREFIX}" MIN_SCALE="${MIN_SCALE:-1}" ANNOTATIONS="${ANNOTATIONS}" IAP_AUDIENCE="/projects/${NUM}/locations/${R}/services/${WEB}" \
  IAP_RESOURCE="$([[ "$1" == "${WEB}" ]] && echo "projects/${NUM}/iap_web/cloud_run-${R}/services/${WEB}")" \
  API_URL="${API_URL}" MACHINE_ALLOWLIST="${ALLOW_JSON}" BOOTSTRAP_ADMINS="${BOOT_JSON}" \
  UPLOAD_BUCKET="${BUCKET}" CT_ENV_VALUE="${CT_ENV_VALUE}" ACT_AS="${ACT_AS}" \
  JOBS_PROJECT="${P}" JOBS_REGION="${R}" python3 -c '
import os, string, sys
print(string.Template(open(sys.argv[1]).read()).substitute(os.environ))' "${HERE}/service.yaml.tmpl"
}
SERVICES=("${API}:api:true"); [[ "${SKIP_WEB:-0}" == 1 ]] || SERVICES+=("${WEB}:web:false")
for svc in "${SERVICES[@]}"; do
  IFS=: read -r name comp noiam <<<"${svc}"
  f="$(mktemp)"; render "${name}" "${comp}" "${noiam}" > "${f}"
  gcloud run services replace "${f}" "${G[@]}" --region="${R}" >/dev/null; rm -f "${f}"
  echo "     ${name}: deployed"
done
if [[ "${SKIP_WEB:-0}" != 1 ]]; then
gcloud run services update "${WEB}" "${G[@]}" --region="${R}" --iap >/dev/null
gcloud run services add-iam-policy-binding "${WEB}" "${G[@]}" --region="${R}" \
  --member="serviceAccount:service-${NUM}@gcp-sa-iap.iam.gserviceaccount.com" --role=roles/run.invoker >/dev/null
IFS=',' read -ra members <<<"${IAP_MEMBERS:-}"
for m in ${members[@]+"${members[@]}"}; do  # bash 3.2: an empty array is "unbound" under set -u
  [[ -n "${m}" ]] || continue
  gcloud iap web add-iam-policy-binding "${G[@]}" --resource-type=cloud-run --service="${WEB}" --region="${R}" \
    --member="${m}" --role=roles/iap.httpsResourceAccessor --condition=None >/dev/null
done
# Admins add and remove sign-in access from the Admin page: the runtime account
# may change the IAP policy of this one service, nothing else.
retry gcloud iap web add-iam-policy-binding "${G[@]}" --resource-type=cloud-run --service="${WEB}" \
  --region="${R}" --member="serviceAccount:${RUN_SA}" --role=roles/iap.admin --condition=None >/dev/null
echo "     IAP on for ${WEB}; ${#members[@]} member(s) may sign in; Admins manage the rest in the app"
fi

if [[ "${SKIP_WAREHOUSE:-0}" != 1 ]]; then
  log "7. BigQuery warehouse ${DATASET} (${R}) + copy from Cloud SQL"
  bq --project_id="${P}" show "${DATASET}" >/dev/null 2>&1 \
    || bq --project_id="${P}" mk --dataset --location="${R}" --label=purpose:control-tower-poc \
         --description="Control Tower warehouse: audit log copy and ticket tables" "${DATASET}" >/dev/null
  if ! bq --project_id="${P}" show --connection --location="${R}" "${PREFIX}-pg" >/dev/null 2>&1; then
    bq --project_id="${P}" mk --connection --location="${R}" --connection_type=CLOUD_SQL \
      --properties="{\"instanceId\":\"${CONN}\",\"database\":\"${DB}\",\"type\":\"POSTGRES\"}" \
      --connection_credential="{\"username\":\"ct_reader\",\"password\":\"${READER_PW}\"}" "${PREFIX}-pg" >/dev/null
  fi
  CONN_SA="$(bq --project_id="${P}" show --format=json --connection --location="${R}" "${PREFIX}-pg" \
    | python3 -c 'import json,sys;print(json.load(sys.stdin)["cloudSql"]["serviceAccountId"])')"
  retry gcloud projects add-iam-policy-binding "${P}" --member="serviceAccount:${CONN_SA}" \
    --role=roles/cloudsql.client --condition=None --quiet >/dev/null
  SYNC_SQL="$(sed -e "s/@DATASET@/${DATASET}/g" -e "s#@CONNECTION@#${P}.${R}.${PREFIX}-pg#g" "${HERE}/warehouse-sync.sql")"
  sleep 30  # the connection account's Cloud SQL role needs a moment
  # Leading newline: the file starts with "--" comments, which bq would read as a flag.
  bq --project_id="${P}" query --location="${R}" --use_legacy_sql=false $'\n'"${SYNC_SQL}" >/dev/null
  echo "     first copy done"
  if [[ -z "$(bq --project_id="${P}" ls --transfer_config --transfer_location="${R}" --format=json 2>/dev/null \
        | python3 -c 'import json,sys;print(" ".join(c["displayName"] for c in json.load(sys.stdin) if c["displayName"]=="cimb-tower-warehouse-sync"))' 2>/dev/null)" ]]; then
    # Runs as the runtime account (a user login would wait for a browser consent).
    for role in roles/bigquery.jobUser roles/bigquery.connectionUser; do
      retry gcloud projects add-iam-policy-binding "${P}" --member="serviceAccount:${RUN_SA}" \
        --role="${role}" --condition=None --quiet >/dev/null
    done
    # Dataset access list: WRITER on this dataset only (dataset IAM needs an allowlist).
    ACL="$(mktemp)"
    bq --project_id="${P}" show --format=prettyjson "${P}:${DATASET}" | python3 -c '
import json, sys
d = json.load(sys.stdin); sa = sys.argv[1]
if not any(a.get("userByEmail") == sa for a in d["access"]):
    d["access"].append({"role": "WRITER", "userByEmail": sa})
print(json.dumps({"access": d["access"]}))' "${RUN_SA}" > "${ACL}"
    bq --project_id="${P}" update --source "${ACL}" "${P}:${DATASET}" >/dev/null; rm -f "${ACL}"
    retry gcloud iam service-accounts add-iam-policy-binding "${RUN_SA}" "${G[@]}" \
      --member="serviceAccount:service-${NUM}@gcp-sa-bigquerydatatransfer.iam.gserviceaccount.com" \
      --role=roles/iam.serviceAccountTokenCreator >/dev/null
    bq --project_id="${P}" mk --transfer_config --data_source=scheduled_query --location="${R}" \
      --service_account_name="${RUN_SA}" \
      --display_name=cimb-tower-warehouse-sync --schedule="every 15 minutes" \
      --params="$(python3 -c 'import json,sys;print(json.dumps({"query":sys.argv[1]}))' "${SYNC_SQL}")" >/dev/null \
      && echo "     scheduled copy every 15 minutes"
  fi
fi

log "Done"
[[ "${SKIP_WEB:-0}" == 1 ]] || echo "  Web (people, IAP):   ${WEB_URL}"
echo "  API (pipelines):     ${API_URL}"
echo "  Image:               ${IMAGE}"
