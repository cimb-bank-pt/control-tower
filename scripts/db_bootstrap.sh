#!/usr/bin/env bash
# Create the local database roles and database (idempotent).
#   ct_owner: owns the schema and runs migrations
#   ct_app:   the app's login role; owns nothing, may not change audit_log
# Uses the local superuser (Homebrew postgresql@16 default: your macOS user).
set -euo pipefail
PSQL="${PSQL:-psql}"
DB="${CT_DB_NAME:-control_tower}"
OWNER_PW="${CT_OWNER_PASSWORD:-ct_owner_local}"
APP_PW="${CT_APP_PASSWORD:-ct_app_local}"

"$PSQL" -v ON_ERROR_STOP=1 -d postgres \
  -v owner_pw="$OWNER_PW" -v app_pw="$APP_PW" <<'SQL'
SELECT 'CREATE ROLE ct_owner LOGIN' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_owner')\gexec
SELECT 'CREATE ROLE ct_app LOGIN' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_app')\gexec
ALTER ROLE ct_owner WITH LOGIN PASSWORD :'owner_pw' CREATEDB;
ALTER ROLE ct_app WITH LOGIN PASSWORD :'app_pw' NOSUPERUSER NOCREATEDB NOCREATEROLE;
SQL

if ! "$PSQL" -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname = '$DB'" | grep -q 1; then
  "$PSQL" -v ON_ERROR_STOP=1 -d postgres -c "CREATE DATABASE \"$DB\" OWNER ct_owner"
fi
"$PSQL" -v ON_ERROR_STOP=1 -d "$DB" -c "REVOKE CREATE ON SCHEMA public FROM PUBLIC" >/dev/null
echo "Database $DB ready (roles ct_owner, ct_app)."
