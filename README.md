# Control Tower

The CIMB Niaga Control Tower web app, built from the devx design doc
"CIMB Control Tower System Design" (22 Nov 2026,
Google Doc `1fkH9gHfDF1sIgKU_lgubKi5L-4vGtBxNy5yEp6Yez2E`).

One ticket per AI agent takes it from idea to production. Every approval, risk
decision, recorded key and identity, and pipeline decision is on that ticket,
and an append-only audit log records every change.

## What is built (slices 1 and 2)

| Area | Built | Doc reference |
| --- | --- | --- |
| Ticket journey | Stages 1–12 with returns, reject at 2, conditional 6a (personal data) and 6b (exceptions), 10a | 3.1–3.3 |
| Risk tier | 12-question questionnaire, section scores, hard triggers, tier matrix, Tier 0 guard, override with reason | App. 2 |
| Build form | B1–B10 incl. solution document upload, residency check per tier | App. 7 |
| Records | Staging (stage 8) and production (stage 12) identity, IAM roles, LiteLLM key secret name/alias, budget | 4.2, 4.3 |
| Two pipelines | BUILD (git tag) asks first (`/commit-checks`), builds, reports, opens an image PR; DEPLOY (PE merges the PR) reads the live IAM roles, asks the gate, deploys, reports | 4.1, meeting 30 Nov |
| Pipeline gate | Repo, ticket, record confirmed, image→commit, identity, project roles, resource roles (IAM drift), no model roles, key secret; production: image = staging image, no open release; ES256 deploy token, single use, idempotency | 4.1 |
| Eval gate | Eval runner job (CT starts it) tests the deployed agent; CT decides pass rate ≥ threshold (setting, 95 % example, all tiers). Staging fail → back to the developer, the same commit is refused | 5.2 |
| Go-live | Production deploys at 0 %, eval, 4 real sanity checks by the sanity job (no direct Vertex access, calls via LiteLLM, Model Armor, traces), one-time switch token, CT re-reads Cloud Run traffic, then live | App. 6 |
| New version (3.4) | On a live agent the owner or developer starts version N+1: build answers and both setup records are copied, stages 6–12 run again (6a only if B5/B7 changed, 7 approves only), the live version serves until the new one goes live, then it is superseded | 3.4 |
| Terraform records | terraform apply sends the stage 8 / 12 values (`/environment-records`); the PE uses them and completes the step | 4.2, 4.3 |
| Access | IAP JWT sign-in, roles in the app, per-ticket assignment, separation of duties, second sign-off for privileged roles, access report | App. 9 |
| Audit | One trigger on every table, JSONB old→new diffs, append-only (the app role cannot even insert) | 6.2 |
| Notifications | In-app, for stage assigned / returned / approved / rejected / deploy blocked / sanity failed | 6.3 |

Later: config-only changes and risk re-tiering in a change (3.4), decommissioning D1–D5, online (sampled) eval,
VPC-SC / CMEK / PSC sanity checks, email delivery, alerts and the four panes
(6.1, 6.3), Gemini Enterprise inventory (7).

The two CT-owned jobs live in `jobs/` (`jobs/eval_runner`, `jobs/sanity`), each
with its own tests and Dockerfile. See `jobs/README.md`.

## Run it locally

Needs uv, pnpm, and PostgreSQL 16 (`brew install postgresql@16`).

```bash
make setup                 # Python + frontend dependencies
cp .env.example .env       # local settings (dev sign-in on, local pipeline accounts)
make db-bootstrap migrate seed-demo
make run                   # builds the UI and serves everything on http://localhost:8000
make demo                  # in another shell: Ofin (CT-1) to stage 9 + a second idea
```

`make dev` runs FastAPI with reload on :8000 and Vite on :5173 instead.
Use the user switcher in the header (dev sign-in) to act as each demo role:
Ivy Owner, Ian Approver, Gina Governance, Dan Developer, Dina DPO,
Sara Architect, Paul Platform, Quinn Quality, Sam Security, Tara Tech Lead,
Ada/Abe Admin, Fiona Finance.

From stage 9 on, the real pipelines and jobs drive the ticket (they run in
Google Cloud). Locally, `tests/integration/journey.py` shows every machine call
in order.

## Deploy to Google Cloud

`deploy/gcp/deploy-control-tower.sh` deploys everything (idempotent):
Cloud SQL Postgres 16, secrets, the image (Cloud Build), the database setup job
(`scripts/cloud_db_init.py`: roles `ct_owner` / `ct_app` / `ct_reader`,
migration, seed), the web service behind IAP, the API service for pipelines,
and the BigQuery warehouse copy (`deploy/gcp/warehouse-sync.sql`, every 15 min).

```bash
PROJECT_ID=devx-cimb-ct-poc REGION=asia-southeast2 \
BOOTSTRAP_ADMINS=you@devxlabs.ai,second-admin@devxlabs.ai \
IAP_MEMBERS=user:you@devxlabs.ai,user:colleague@devxlabs.ai \
BUILD_SA=... DEPLOY_STAGING_SA=... DEPLOY_PROD_SA=... EVAL_SA=... SANITY_SA=... IAC_SA=... \
bash deploy/gcp/deploy-control-tower.sh
```

- People sign in through IAP. Only the first people come from `IAP_MEMBERS`;
  after that an Admin lets people in or out on the Admin page (Sign-in column,
  "Let them sign in now" when adding a person). The app changes the IAP policy
  of the web service itself (runtime account has `roles/iap.admin` on that one
  service), records each decision in `users.sign_in_allowed` (audit-logged),
  and turning an account off also removes its sign-in. Locally (no
  `CT_IAP_RESOURCE`) the decision is only recorded.
- A new person gets no roles: an Admin grants them (Admin, AI Governance and
  Tech Lead need a second Admin's sign-off).
- **Demo deployment** (`DEMO=1`): the seeded demo people (`@demo.local`, roles
  already approved) exist, and a real Admin signed in through IAP can act as any
  of them ("Acting as" in the header), so one person walks the whole journey.
  Separation of duties still applies between the demo people; every change
  records the demo person and the real Admin (`audit_log.acted_by`); a banner
  shows it. Refused unless `CT_ENV=demo`. Never use demo mode for the bank.
- Pipelines and jobs call the API service with a Google ID token (audience =
  API URL). Each machine API key has its own account (see the table below).
- Control Tower starts its jobs itself (`CT_JOB_STARTER=cloud_run`) and reads
  Cloud Run traffic before going live (`CT_TRAFFIC_VERIFY=cloud_run`).

## Checks

```bash
make check    # ruff, ruff format, bandit, TypeScript, pytest, UI build
```

Tests use a real PostgreSQL database `ct_test` (created and migrated per run);
each test runs in a transaction that is rolled back.

## Layout

```
app/
  domain/      pure rules: stages, transitions, policy (who may act), risk tier,
               residency, gate checks, commit checks, eval decision, release
               states, role rules — unit-tested without a database
  services/    workflow, risk, build, environments, commit checks, gate, releases,
               cloud_run (start a job, read traffic), tokens, roles
  api/v1/      UI API (user principal; writes need X-CT-Client: web)
  api/machine/ pipeline API (service-account ID tokens + allow-list per API)
  auth/        IAP JWT, Google ID token, dev headers (local/test only)
  models/      Appendix 8 tables + slice 2 additions (commit_checks, releases,
               environment_record_proposals)
migrations/    Alembic; 0001 schema + audit trigger, 0004 slice 2 pipelines
jobs/          CT-owned Cloud Run jobs: eval_runner, sanity
seed/          roles + permission matrix, questionnaire v1, reference data, demo users
frontend/      React + Vite + Mantine (devx doctrine theme)
tests/         unit/ (domain) and integration/ (API, audit, access, full journey)
```

## Machine API (pipelines and jobs)

| Call | Allow-list key (caller) | Purpose |
| --- | --- | --- |
| `POST /commit-checks` | `commit-checks` (build) | May this commit be built (staging) or reused (production, returns the staging digest)? |
| `POST /builds` | `builds` (build) | Report an image (needs an allowed commit check) |
| `POST /gate-requests` | `gate:<env>` (deploy) | Ask before deploying, with the live IAM roles; `allowed` + deploy token or `blocked` + every failed check |
| `POST /deployments` | `deployments` (deploy) | Report the deploy once per token; a release starts and CT starts the eval job |
| `GET /releases/{id}` | `releases` (deploy) | Poll: `next` = wait / kick_eval / switch / done / stop; production gets a one-time switch token |
| `POST /releases/{id}/eval:kick` | `releases` (deploy) | Ask CT to start the eval job again |
| `POST /releases/{id}/traffic` | `traffic` (prod deploy) | Report the traffic switch with the switch token; CT checks Cloud Run, then live |
| `POST /releases/{id}/eval-runs`, `POST /eval-runs/{id}/result` | `evals` (eval runner job) | Start an eval, send one outcome per case |
| `POST /releases/{id}/sanity-runs`, `.../sanity-results` | `sanity` (sanity job) | Start the sanity check, send the results |
| `POST /environment-records` | `terraform` (IaC pipeline) | Values from terraform apply for stage 8 / 12 |

All paths start with `/api/machine/v1`. Auth: `Authorization: Bearer <Google ID
token>` with audience `CT_MACHINE_AUDIENCE`; the caller's email must be in
`CT_MACHINE_ALLOWLIST` for that key. The audit log stores the caller's email
(`audit_log.actor_principal`).

## Differences from the doc, and open points

| Topic | What the code does | Why / status |
| --- | --- | --- |
| Return 9 → 8 | At stage 9 the Developer may send the ticket back to the testing setup (stage 8) with a reason; the staged commit is dropped and the Platform Engineer completes stage 8 again | Not in the doc's return list. Added 1 Dec 2026: a wrong testing setup (for example typed by hand instead of Terraform) could not be corrected |
| Quality checks | Setting `release_checks` turns the eval and the sanity job off (Admin, audited) | Team decision 30 Nov 2026: real pipeline first; eval, sanity and Model Armor later |
| Residency | Allowed model regions per tier are a setting (AI Governance edits it) | No Gemini model answers in asia-southeast2 (checked 25 Nov 2026); the dev setting allows asia-southeast1. Open point for CIMB. |
| Questions 9–11 | Placeholder wording per AI type | Waiting for the AI Risk Triage template |
| Audit log writes | Trigger is `SECURITY DEFINER`; the app role has SELECT only | Stricter than "insert only" |
| Gate commit | Taken from the reported build (`build_reports`), not from the pipeline's claim | An unreported image is blocked |
| Schema additions | `tickets.ticket_number`, `agent_configs.production_budget`, `approvals.subject_hash`, `notifications.message`, `gate_requests.request_payload/requested_by_sa/idempotency_key` | Needed by the UI or the rules; marked in `app/models/tables.py` |
| Return targets | 2→1, 4→3, 6a/6b/7→6, 10→9, 10a/11→9 or 6 | Doc 3.1 "assumption to confirm"; data in `app/domain/transitions.py` |
| Defaults to confirm | Budgets, currency, period; first Admins; Entra group; IAP user claim | Settings and `CT_*` variables |
| Not tested | Docker image, Cloud Run, real IAP, real Google ID tokens | No Docker on the dev Mac; nothing deployed |
