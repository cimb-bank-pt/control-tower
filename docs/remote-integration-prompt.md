# Control Tower pipelines: prompt for the remote platform codebase (slice 2)

**For Gautam.** Open an AI coding agent (Antigravity, Claude Code or similar) in
the root of the real platform codebase: the pipeline repository, the agent
repositories, the Terraform and the manifests. Give it everything below the
"PROMPT START" line, or copy this file into the repository and tell the agent:
"Read remote-integration-prompt.md and do the task in it."

The agent works in two phases:

1. **Phase 1 (read only).** It maps this codebase to the target flow and writes
   `CT-INTEGRATION-REPORT.md`. It changes nothing.
2. **Phase 2 (build).** It starts only when you tell it "start phase 2". It
   makes the changes on a branch, in small steps, with the gate in advisory
   mode first. It deploys nothing to production.

The reference implementation (our copy of the platform, tested end to end on
30 Nov 2026 against a real Control Tower) is in `remote-reference-pack.md` next
to this file. Copy that file into the remote repository too, if you are allowed
to. The prompt works without it, but the agent is more exact with it.

Source of the contract: Control Tower code in `~/governance-cimb/control-tower/control-tower`
(`app/api/machine/routes.py`, `app/services/{commit_check_svc,gate_svc,release_svc,env_svc}.py`,
`app/domain/{commit_checks,gate_checks,eval_gate,release_states}.py`).

---------------------------------------------------------------- PROMPT START

# Task: build the Control Tower gated build and deploy pipelines on this platform

## 1. Your role and the rules

You are a senior platform engineer. You work on THIS codebase. You do the task
in two phases.

**Phase 1: analyse and report.** Find every place where the target flow
(section 3) must go. Write one report: `CT-INTEGRATION-REPORT.md` in the
repository root (format in section 10). Then stop and wait.

**Phase 2: build.** Start phase 2 only when the user writes "start phase 2".
Follow the order in section 9.

Obey these rules in both phases:

1. In phase 1, do not change, create or delete files. The only file that you
   write is `CT-INTEGRATION-REPORT.md`.
2. In phase 2, work on a new branch named `ct-pipelines`. Do not push to the main
   branch. Do not merge. Do not delete the old pipeline until the user says so.
3. Do not run commands that change a system: no deploys, no pipeline runs, no
   `terraform apply`, no `gcloud ... create|deploy|replace|add-iam-policy-binding`,
   no `kubectl apply`. You may run tests and `DRY_RUN=1` scripts on your machine.
   If a read-only cloud command is necessary, ask the user first.
4. Do not write secret values in any file or report: keys, tokens, passwords or
   private certificates. Write the NAME of a secret or a variable only.
5. Give a file path and line number (`path/to/file:123`) for every finding. If
   you did not find a thing, write "NOT FOUND" and list where you searched.
6. Do not guess. If the code does not show a fact, write "UNKNOWN" and add a
   question to section 6 of the report.
7. This prompt uses names from a reference copy of the platform (`AIP/` = agent
   code, `AIPC/` = platform config, `jenkins-ai-platform/` = pipeline scripts,
   `cloudrun-athena-<env>/<app>/service.yaml` = deploy manifests). The real names
   can be different. Search by function, not only by name. Report each difference.
8. Keep each change small and readable. Remove code that the new flow makes
   unnecessary only in the step that replaces it (section 9).

## 2. What Control Tower is

Control Tower is a web application. It takes every AI agent from idea to
production on one ticket with 12 steps. Each step has one owner. Control Tower
records every change in an append-only audit log, with the person or the service
account that made it.

Control Tower does NOT build, deploy or create cloud resources. It is the
approver. The pipelines and two Control Tower jobs ask it and report to it. A
pipeline must stop when Control Tower answers "blocked".

| Step | Owner | What happens |
|---|---|---|
| 1-5 | Idea Owner, Idea Approver, AI Governance | Idea, approval, risk questions, risk tier, developer chosen |
| 6, 6a, 6b | Developer, Privacy Officer, AI Governance | Build form (models, tools, data, permissions); reviews if needed |
| 7 | Senior Architect | Approves the design. Records the repository ID, for example `AIP/<app>` |
| 8 [PLATFORM] | Platform Engineer | Writes the agent's Terraform (testing account, roles, LiteLLM key). PR = `terraform plan`, merge = `terraform apply`. Apply writes the manifest and sends the values to Control Tower. The Platform Engineer uses those values and completes the step |
| 9 [PLATFORM] | Developer + pipelines | Developer records ONE commit ID (40 hex), then pushes tag `staging-v<version>` on it. BUILD pipeline: commit check, build, image PR. Platform Engineer merges the PR. DEPLOY pipeline: live IAM, gate, deploy at 100%, report. Control Tower runs the eval. Pass rate at or above the threshold moves the ticket to step 10. A lower pass rate sends it back to the developer |
| 10 | QA owner | Reviews the eval score and the failing cases, tests by hand |
| 10a | Security | Reviews the agent and its tools |
| 11 | Tech Lead | Approves THE SAME commit for production |
| 12 [PLATFORM] | Platform Engineer + pipelines | Production Terraform (same flow as step 8). Developer pushes tag `prod-v<version>` on the same commit. BUILD pipeline reuses the staging image. Platform Engineer merges the prod image PR. DEPLOY pipeline: gate, deploy at 0%, eval, sanity, traffic switch. Then the ticket is live |

Team decisions (meeting of 30 Nov 2026) that this flow follows:
- The commit check happens in the BUILD pipeline, BEFORE the build.
- The DEPLOY pipeline reads the agent's IAM roles from GCP with gcloud. It never
  takes roles from a person. A mismatch with the Control Tower record is drift
  and blocks the deploy.
- Only the commit that passed staging can go to production. Production does not
  build again; it deploys the image digest that passed staging.
- Staging deploys at 100% traffic. Production deploys at 0%, and traffic moves
  only after the eval and the sanity checks pass.
- A production eval failure or sanity failure keeps the old version serving. The
  ticket stays at step 12. Sanity failures go to the Platform Engineer.
- One LiteLLM service with keys per agent and environment. Agents must not be
  able to call Vertex AI directly (no model role on the agent account).

## 3. Target flow

```
STAGING (step 9)
Developer: record the commit in Control Tower -> push tag staging-v1.2.0 (agent repo)
BUILD pipeline (tag trigger; its own service account)
  1 POST /commit-checks (staging)              blocked -> stop, build nothing
  2 build the image, push it, read its digest; upload evals/cases.yaml to storage
  3 POST /builds  {digest, commit, commit_check_id, eval cases uri + sha256}
  4 open a PR on the config repo: pin <env>/<app>/service.yaml to image@sha256:<digest>
Platform Engineer merges the PR
DEPLOY pipeline (merge trigger on the manifest folder; its own service account)
  5 read digest, service account, key secret from service.yaml
  6 read the account's LIVE IAM (project roles + roles on resources)
  7 POST /gate-requests                        blocked (drift or other) -> stop
  8 deploy a copy of the manifest: fixed revision name, OTEL_RESOURCE_ATTRIBUTES,
    100% traffic + a tag
  9 POST /deployments                          Control Tower starts its eval job
 10 poll GET /releases/{id} until next = done | stop
Control Tower: pass rate >= threshold -> step 10; below -> back to the developer

PRODUCTION (steps 11-12)
Developer: push tag prod-v1.2.0 on THE SAME commit
BUILD pipeline: POST /commit-checks (production) -> answer has the staging digest; no build
                open a PR that pins the PRODUCTION manifest to that digest
Platform Engineer merges the PR
DEPLOY pipeline: live IAM -> gate -> deploy the new revision at 0% with a tag
  (a brand-new service first gets a "parking" revision that answers 503)
  -> POST /deployments -> poll; Control Tower runs the eval, then its sanity job
  -> next = switch: take the one-time switch token, move 100% to the new revision,
     POST /releases/{id}/traffic -> Control Tower reads Cloud Run, then live

IaC (steps 8 and 12)
PR on agents/<agent>/<env> Terraform -> terraform plan, plan text as a PR comment
merge -> terraform apply -> write account + key secret into the manifest
      -> commit with [skip ci] (no deploy) -> POST /environment-records
```

## 4. The machine API contract (exact)

Base: `<CT_API_URL>/api/machine/v1`. Every call has the header
`Authorization: Bearer <Google ID token>`. The token belongs to the caller's
Google service account, has audience `<CT_API_URL>` and includes the `email`
claim. Control Tower has one allow-list key per endpoint group. Use one service
account per pipeline:

| Key | Caller | Endpoints |
|---|---|---|
| `commit-checks`, `builds` | BUILD pipeline | `POST /commit-checks`, `POST /builds` |
| `gate:staging` / `gate:production` | DEPLOY pipeline for that environment | `POST /gate-requests` |
| `deployments`, `releases` | DEPLOY pipelines | `POST /deployments`, `GET /releases/{id}`, `POST /releases/{id}/eval:kick` |
| `traffic` | production DEPLOY pipeline | `POST /releases/{id}/traffic` |
| `terraform` | IaC pipeline | `POST /environment-records` |
| `evals`, `sanity` | Control Tower's own jobs (not this platform) | eval and sanity endpoints |

Ways to get the ID token (the reference client tries them in this order):
1. The metadata server (Compute Engine, GKE Workload Identity, Cloud Run).
2. IAM Credentials `generateIdToken` for the runtime account (Cloud Build with a
   user-specified account needs this; the account needs
   `roles/iam.serviceAccountOpenIdTokenCreator` on itself).
3. `gcloud auth print-identity-token --audiences=<CT_API_URL>`.
A Jenkins agent outside Google Cloud needs Workload Identity Federation or
another approved method. Report what this codebase uses.

Errors have the shape `{"error": {"code", "message"}}` with HTTP 4xx. Every
`checks[]` item is `{name, passed, expected, actual, message}`.

### 4.1 POST /commit-checks (BUILD, before the build)

```json
{"source_repo": "AIP/<app>", "environment": "staging", "commit_id": "<40 hex>",
 "git_ref": "refs/tags/staging-v1.2.0", "pipeline_run_id": "<build id or URL>"}
```
Reply 201:
```json
{"check_id": "<uuid>", "decision": "allowed|blocked", "mode": "build|reuse|null",
 "reason": "<text or null>", "checks": [...], "ticket": {"ref": "CT-1 ...", "stage": "9"},
 "image_digest": "<production only: the digest that passed staging>",
 "config_repo_folder": "<from the ticket record, or null>"}
```
Checks: staging = `repository_registered`, `ticket_open`, `ticket_stage` (must
be 9), `commit_matches` (the commit recorded at step 9), `not_failed_before` (the
commit did not fail the eval). Production = the same first four (stage 12, the
commit approved at step 11) plus `staging_image_known`.
Blocked -> the pipeline stops and builds nothing.

### 4.2 POST /builds (BUILD, after the push)

```json
{"image_digest": "sha256:<64 hex>", "repo": "AIP/<app>", "commit_id": "<40 hex>",
 "image_tag": "staging-v1.2.0", "pipeline_run_id": "<id>",
 "commit_check_id": "<check_id from 4.1>",
 "eval_cases_uri": "gs://<bucket>/AIP/<app>/<commit>/cases.yaml",
 "eval_cases_sha256": "<64 hex>"}
```
Reply 201 (new) or 200 (same report again). 409 `commit_check_required` when the
check is missing, blocked, or for another repo or commit. 409 `conflict` when the
digest was reported with other values.

### 4.3 POST /gate-requests (DEPLOY, before every deploy)

Optional header `Idempotency-Key: <run id>-<env>-<digest prefix>`.
```json
{"source_repo": "AIP/<app>", "environment": "staging",
 "image_digest": "<the digest pinned in service.yaml>",
 "service_account_email": "<serviceAccountName from service.yaml>",
 "iam_roles": ["<unconditional PROJECT roles of that account, read live>"],
 "iam": {"project_id": "<id>", "project_number": "<number>",
         "bindings": [{"resource": "//secretmanager.googleapis.com/projects/<id>/secrets/<name>",
                       "role": "roles/secretmanager.secretAccessor", "condition": null}],
         "incomplete": ["<resources that could not be read>"], "read_at": "<UTC time>"},
 "litellm_key_secret_name": "<secret that service.yaml mounts as LITELLM_API_KEY>",
 "first_deploy": false, "pipeline_name": "<job>", "config_repo_folder": "<folder>",
 "config_commit_id": "<merge commit of the config repo>"}
```
`iam.bindings` = every other binding where the account is a member: conditional
project bindings and bindings on resources in the project. Control Tower
accepts the project number or the project ID in resource names.

| Check | Passes when |
|---|---|
| `repository_registered` | a ticket has this repository (step 7) |
| `ticket_state` | staging: a commit is recorded at step 9. production: step 12 with the commit approved at step 11, or live (redeploy) |
| `environment_recorded` | the record for this environment exists (step 8 or 12) |
| `environment_confirmed` | the Platform Engineer completed that step (an edited record must be completed again) |
| `image_reported`, `image_repository`, `commit_matches` | the digest has a build report from this repository and the recorded commit |
| `image_matches_staging` | production only: the digest is the image that passed staging |
| `no_release_in_progress` | production only: no other production release is unfinished |
| `identity_matches` | the account equals the record (case-insensitive) |
| `iam_roles_match` | project roles: exact set, extra and missing both fail |
| `resource_iam_matches` | resource bindings: exact set, extra and missing both fail |
| `iam_read_complete` | `iam.incomplete` is empty (fail closed) |
| `no_model_access_roles` | no `roles/aiplatform.*`, `roles/ml.*`, `roles/owner`, `roles/editor` anywhere |
| `key_secret_matches` | the key secret equals the record (`projects/<p>/secrets/` and `/versions/x` ignored) |

Allowed, reply 201: `{"request_id", "decision": "allowed", "checks", "deploy_token",
"token_expires_at", "otel_resource_attributes": {"ct.release_id", "ct.environment",
"ct.agent_identifier", "ct.risk_tier", "ct.business_unit", "ct.sharia"}}`.
The deploy token is an ES256 JWT, valid 10 minutes, for ONE deploy report.
Blocked, reply 201: `{"decision": "blocked", "reason": "<plain text>", "checks"}`.
Example reason: `resource roles differ (not on record: roles/secretmanager.secretAccessor on .../secrets/other-agent-key)`.
The same `Idempotency-Key` with the same body returns the first answer (200);
with another body 409.

### 4.4 POST /deployments (DEPLOY, after the deploy, success AND failure)

```json
{"deploy_token": "<from 4.3>", "result": "succeeded|failed", "deploy_url": "<service URL>",
 "runtime": {"service": "<name>", "project": "<id>", "region": "<region>",
             "revision": "<new revision>", "tag": "<tag>", "candidate_url": "<tagged URL>",
             "traffic_percent": 100, "previous_revision": "<or null>", "first_deploy": false}}
```
Only the account that asked the gate may report (else 403). Reply 200:
`{"request_id", "release_id", "release_state", "deploy_result", "ticket_stage",
"ticket_status", "config_status"}`. `release_id` equals `request_id`. A second
report with the same result returns `"repeated": true`; another result 409; an
invalid or replaced token 401. Succeeded -> release `awaiting_eval` and Control
Tower starts its eval job, which calls `candidate_url`.

### 4.5 GET /releases/{id} (DEPLOY, poll every 10 s)

Reply: `{"release_id", "environment", "state", "next", "reason", "ticket": {"ref",
"stage", "status"}, "eval": {"status", "decision", "pass_rate", "threshold",
"passed", "failed", "errors", "total"} | null, "sanity": [{"check", "result",
"detail"}], "switch": {"token", "revision", "service", "project", "region",
"expires_at"} | null}`.

| `next` | Pipeline action |
|---|---|
| `wait` | poll again |
| `kick_eval` | Control Tower could not start its eval job: `POST /releases/{id}/eval:kick` (at most 3 times) |
| `switch` | production: do the traffic switch (4.6) |
| `done` | staging passed: end with success |
| `stop` | eval failed, eval error, sanity failed or deploy failed: end with failure, print `reason` and the failed sanity checks |

States: `awaiting_eval`, `eval_running`, `eval_failed`, `eval_error`,
`awaiting_sanity`, `sanity_running`, `sanity_failed`, `awaiting_switch`,
`switch_failed`, `completed`, `superseded`, `deploy_failed`.

### 4.6 POST /releases/{id}/traffic (production DEPLOY)

When `next` is `switch`, the reply has a one-time switch token (10 minutes,
audience `ct-traffic`; a deploy token is refused). Move 100% of the traffic to
`switch.revision`, read the traffic back from Cloud Run, then send:
```json
{"switch_token": "<from 4.5>", "result": "succeeded|failed", "observed": {"revision": "<rev>", "percent": 100}}
```
Reply 200 `{"release_state", "ticket_status"}`. Control Tower reads the Cloud Run
traffic itself before it marks the ticket live. On failure the pipeline can poll
again: a new switch token comes with the next `GET`.

### 4.7 POST /environment-records (IaC, after terraform apply)

```json
{"source_repo": "AIP/<app>", "environment": "staging",
 "record": {"runtime": "cloud_run", "gcp_project": "<id>",
            "service_account_email": "agt-<agent>-<env>@<id>.iam.gserviceaccount.com",
            "iam_roles": ["roles/cloudtrace.agent"],
            "iam_bindings": [{"resource": "//secretmanager.googleapis.com/projects/<id>/secrets/litellm-key-<agent>-<env>",
                              "role": "roles/secretmanager.secretAccessor", "condition": null}],
            "litellm_key_secret_name": "litellm-key-<agent>-<env>", "litellm_key_alias": "<agent>-<env>",
            "budget": 50, "config_repo_folder": "<folder of the manifest>"},
 "terraform": {"run_id": "<build id>", "config_commit": "<merge commit>"}}
```
Reply 201 `{"proposal_id", "ticket_ref", "status": "pending"}`. The Platform
Engineer sees "Use Terraform values" and completes the step. The record shape is
the Terraform output `ct_record`; use the same resource names that the IAM read
of 4.3 produces, so that the drift check compares like with like.

## 5. What the pipelines must do

### 5.1 BUILD pipeline (trigger: tag on the agent repository)

1. Take the pipeline definition from the PLATFORM repository, not from the agent
   repository, so that a developer cannot change the pipeline.
2. Get the environment from the tag: `staging-v*` -> staging, `prod-v*` -> production.
   Get the 40-hex commit that the tag points to.
3. Staging:
   1. Commit check (4.1). Blocked -> stop.
   2. Build and push the image. Read the immutable digest.
   3. Upload `evals/cases.yaml` from the agent repository to the eval cases
      bucket (`<bucket>/<repo>/<commit>/cases.yaml`). Compute its sha256.
   4. Build report (4.2).
   5. Open a PR on the config repository. The PR pins the staging manifest to
      `<image>@sha256:<digest>`. Put the ticket, commit, digest and a Control
      Tower link in the PR text.
4. Production: commit check (4.1) only. Take `image_digest` from the reply. Open
   a PR that pins the PRODUCTION manifest to that digest. Do not build.

### 5.2 DEPLOY pipeline (trigger: merge on the manifest folder of one environment)

1. Find which `<env>/<app>/service.yaml` files the merge changed. Skip commits
   with `[skip ci]` (the IaC apply makes those).
2. For each changed app, read from the merged manifest: the pinned digest,
   `serviceAccountName`, the `LITELLM_API_KEY` secret name, the service name.
3. Read the live IAM of the account:
   - `gcloud projects get-iam-policy <project>`: the unconditional roles of the
     account go to `iam_roles`. Conditional ones go to `iam.bindings`.
   - `gcloud asset search-all-iam-policies --scope=projects/<project> --query="policy:<account>"`
     finds bindings on every resource type. It can be some minutes old.
   - A direct `get-iam-policy` of each resource found, and of the manifest's key
     secret, Cloud Run service and the account itself, replaces the Asset rows of
     that resource.
   - A resource that cannot be read goes to `iam.incomplete`. Control Tower then
     blocks.
   - The pipeline account needs `roles/cloudasset.viewer` and
     `roles/iam.securityReviewer` (or narrower read roles) on the project.
4. Gate (4.3). Blocked -> stop (enforce mode) or warn (advisory mode). Either way,
   deploy nothing without "allowed".
5. Deploy a temporary COPY of the manifest. Never change the merged manifest.
   - `spec.template.metadata.name` = `<service>-r<first 8 hex of the release id>`
   - `OTEL_RESOURCE_ATTRIBUTES` = the gate's `otel_resource_attributes` as `k=v,k=v`
   - staging: `spec.traffic = [{revisionName: <new>, percent: 100, tag: c<8 hex>}]`
   - production: keep today's serving revisions at their percent, add
     `{revisionName: <new>, percent: 0, tag: c<8 hex>}`
   - production, brand-new service: first deploy the parking image (by digest) as
     revision `<service>-parking` at 100%, then the agent at 0%
   - apply with `gcloud run services replace <copy>`. Read the tagged URL back.
6. Deploy report (4.4), also when the deploy fails.
7. Poll the release (4.5) until `done`, `switch` or `stop`.
8. Production, on `switch`: `gcloud run services update-traffic <service>
   --to-revisions=<revision>=100`, remove old `c<8 hex>` tags, read the traffic
   back, report (4.6).
9. Keep the token and the state in files of this run only (umask 077). Never
   print the token.

### 5.3 IaC pipeline (agent Terraform, steps 8 and 12)

1. One Terraform root per agent and environment, for example
   `iac/terraform/agents/<agent>/<env>`, with a remote state backend and a lock.
2. A module per agent identity:
   - service account `agt-<agent>-<env>`
   - project roles with `google_project_iam_member` (additive; never removes
     other teams' bindings). A validation refuses `roles/aiplatform.*`,
     `roles/ml.*`, `roles/owner`, `roles/editor`.
   - key secret `litellm-key-<agent>-<env>`: `secretAccessor` for the agent; the
     gateway account may add and read versions.
   - the LiteLLM virtual key: a job INSIDE the VPC calls the gateway
     `/key/generate` with the master key and writes the key straight into the
     secret. The master key and the agent key never reach a laptop or a log.
   - output `ct_record` in the shape of 4.7.
3. PR -> `terraform plan`, plan text as a PR comment. Merge -> `terraform apply`,
   then write the account and the key secret into the manifest, commit it with
   `[skip ci]`, then call 4.7.
4. The account that runs Terraform has strong rights (it grants IAM roles).
   Limit it, for example with an IAM condition that allows it to grant only the
   approved roles.

### 5.4 Rules for every pipeline

1. Ask Control Tower on EVERY path that can build or deploy an agent. A path
   that does not ask is a bypass.
2. Deploy the exact digest that the gate allowed. Never deploy by tag.
3. Read identity, key secret and IAM from what the deploy REALLY uses (the
   manifest and the live IAM). Never from a separate config.
4. `CT_GATE_MODE=enforce` blocks; `advisory` only warns (for the roll-out). Start
   in advisory on staging. Switch to enforce before production.
5. Report every deploy result, also failures.

## 6. Agent and gateway requirements

1. The agent runs as its own account from step 8 or 12. That account has NO
   model role. Only the LiteLLM gateway account has `roles/aiplatform.user`.
2. The agent calls models ONLY through LiteLLM with its own key
   (`LITELLM_BASE_URL`, `LITELLM_API_KEY` from the secret).
3. LiteLLM has a Model Armor guardrail, pre-call and post-call, on by default.
   The gateway account needs `roles/modelarmor.user`.
4. The agent sends traces to Cloud Trace. The resource attributes come from
   `OTEL_RESOURCE_ATTRIBUTES`, and the exporter copies the `ct.*` attributes onto
   the spans (Python: `CloudTraceSpanExporter(resource_regex=r"^ct\.")`).
5. `GET /health` returns `{"status": "ok", "revision": "<K_REVISION>"}`. The eval
   runner checks that it tests the revision that was deployed.
6. The agent repository has `evals/cases.yaml`, written by the developer:
   ```yaml
   version: 1
   cases:
     - id: calc-deposit-en
       input: "If I deposit 10,000,000 IDR at 5% for 3 years, how much will I have?"
       expect: {status: success, intent: CALCULATION, tools_called: [calculate_compound_interest],
                contains_any: ["11,576,250"], not_contains: ["guaranteed"], max_latency_ms: 60000}
       judge: {rubric: "Gives the final amount and the interest. No promise of returns.", min_score: 4}
   ```

## 7. Control Tower's jobs (information: do not build them here)

Control Tower starts two Cloud Run jobs itself. This platform only gives them
access:
- `ct-eval-runner` (account `ct-eval`): needs `run.invoker` on the agent
  services, read access to the eval cases bucket, write access to the results
  bucket, a LiteLLM key for the judge, and a VPC connector to reach LiteLLM.
- `ct-sanity` (account `ct-sanity`): checks that the agent account cannot reach
  Vertex AI (Policy Troubleshooter), that the agent's LiteLLM key was used during
  the eval (LiteLLM spend log, viewer key), that the Model Armor guardrail is on,
  and that traces with `ct.*` attributes arrived (Cloud Trace). It needs read
  roles for those APIs and the VPC connector.

## 8. What to find (phase 1)

Use the item ID in the report.

| ID | Find |
|---|---|
| I1 | What starts each build and each deploy today (tag, merge, manual, schedule). How the pipeline gets the app, the environment and the commit |
| I2 | Where the BUILD pipeline can do the commit check before the build (5.1) |
| I3 | Where images are built and pushed, and how to read the digest after the push |
| I4 | Where the eval cases file can be uploaded, and which bucket fits |
| I5 | How a PR on the config repository can be opened automatically (tool, token, permissions) |
| I6 | Where the manifests live per environment, and how a merge there can start a DEPLOY pipeline per environment |
| I7 | Where the DEPLOY pipeline can read the manifest and the live IAM (5.2 step 3). Which account it runs as and what IAM read rights it has |
| I8 | How deploys happen today (`gcloud run deploy`, `services replace`, Terraform, other). Whether traffic can be split (0% + tag) and switched |
| I9 | Where to send each Control Tower call (4.1-4.7), for success AND failure |
| I10 | Which Google account each pipeline runs as, per environment, and how it gets an ID token (section 4) |
| I11 | EVERY other way to deploy an agent: manual scripts, console, other pipelines, Agent Runtime code, GKE apply, Terraform that manages the service. These are bypasses |
| I12 | Where agent accounts and their roles are defined today. Which agents share an account. Which accounts hold model roles |
| I13 | Where the LiteLLM gateway is defined, how keys are issued and stored today, and whether there is one service per environment or one for all |
| I14 | Every place where an agent calls a model: through LiteLLM, or direct (Vertex AI, `google-genai`, `vertexai`, ADK model strings without a LiteLLM wrapper) |
| I15 | Whether agents export traces today, and how |
| I16 | Whether agents have a health endpoint that can return the revision |
| I17 | Repository naming (`source_repo`, for example `AIP/<app>`) and environment names (map to `staging` / `production`) |
| I18 | Whether Terraform for agent identities exists, where its state lives, and who may run apply |
| I19 | Where Model Armor could be configured (region, LiteLLM version, guardrail support) |
| I20 | Anything in this codebase that the reference flow does not cover |

How to work in phase 1:
1. Map the repository layout: pipelines, shared libraries, agent repositories,
   Terraform, manifests, scripts.
2. Trace ONE agent from a code change to a running deploy, end to end, for each
   runtime. Write the trace as numbered steps with file:line.
3. Go through I1 to I20.
4. Search for bypasses (I11) again with a fresh search: grep for deploy
   commands, service account settings and model SDK imports in every repository.

## 9. Phase 2: build order (only after "start phase 2")

Do one step at a time. After each step: run the tests, show the diff summary,
and wait for the user.

1. **Control Tower client script.** Add a client like the reference `ct-gate.sh`
   with the modes commit, build, check, report, wait, kick, switch, record. Tests
   with `DRY_RUN=1` and with a fake Control Tower.
2. **IAM read script.** Like the reference `read-iam.sh` (5.2 step 3). Tests with
   a fake gcloud.
3. **BUILD pipeline.** Commit check before the build, build report with the eval
   cases, image PR. Remove the old in-pipeline deploy and the old direct push to
   the manifest only in this step.
4. **DEPLOY pipeline.** Merge trigger per environment, IAM read, gate, deploy
   copy of the manifest (staging 100%, production 0% + tag, parking for a new
   service), report, poll, switch. Start with `CT_GATE_MODE=advisory`.
5. **IaC.** Agent Terraform module and roots, plan on PR, apply on merge,
   manifest write with `[skip ci]`, the record to Control Tower. Replace the old
   provisioning script in this step.
6. **Agent.** Traces with `ct.*` attributes, `/health` revision, `evals/cases.yaml`,
   LiteLLM only (remove direct model calls and model roles).
7. **Gateway.** One LiteLLM service with keys per agent and environment, the
   Model Armor guardrail, a viewer key and a judge key for Control Tower's jobs.
8. **Close the bypasses** found in I11, one by one.
9. **Switch to enforce** on staging, then on production, when the user says so.

## 10. Report format (CT-INTEGRATION-REPORT.md)

```
# Control Tower integration report

## 1. Summary
- 5 to 10 bullets: the most important findings, the biggest gaps, the bypasses.

## 2. Deploy trace today (one per runtime)
1. <step> — <file:line>

## 3. Integration points
| ID | Status | Where (file:line) | Today | Change needed | Bypass / risk | Effort |
Status = EXISTS | PARTIAL | MISSING | NOT APPLICABLE | UNKNOWN
Effort = S (hours) | M (days) | L (weeks)

## 4. Bypasses
| Path | file:line | Can it deploy an agent without asking Control Tower? | How to close it |

## 5. Identity and model access today
| Agent | Account per environment | Roles | Shared with | Model calls: LiteLLM or direct (file:line) |

## 6. Questions for the Control Tower team
- Numbered. One question per item marked UNKNOWN.

## 7. Differences from the prompt
- Every place where this codebase does not match what the prompt assumes.

## 8. Proposed phase 2 plan
- The section 9 steps, adapted to this codebase, with the files each step changes.
```

Keep the report factual. Use short sentences. Do not include secret values.

## Appendix A. Glossary

- Ticket: the Control Tower record for one agent.
- Commit check: 4.1. May this commit be built (staging) or promoted (production)?
- Gate: 4.3. Allowed or blocked, before every deploy.
- Deploy token: the one-time permit from the gate. The deploy report sends it back.
- Release: what happens after an allowed deploy: eval, sanity, switch. Its id is the gate request id.
- Switch token: the one-time permit to move production traffic.
- Drift: the live IAM of the agent account differs from the Control Tower record.
- Parking revision: a tiny image that answers 503, used only for the first production deploy.
- Staging: the testing environment (step 9). Production: step 12.
- LiteLLM: the model gateway. Each agent has its own key with a budget.

## Appendix B. Reference implementation (in remote-reference-pack.md)

| File | Purpose |
|---|---|
| `ct-gate.sh` | Control Tower client: commit, build, check, report, wait, kick, switch, record |
| `read-iam.sh` | Live IAM of an agent account (project + resources), JSON for the gate |
| `deploy-agent.sh` | Render the manifest copy (revision name, OTel, traffic), deploy, switch |
| `deploy-release.sh` | DEPLOY pipeline for one app: IAM, gate, deploy, report, wait, switch |
| `open-config-pr.sh`, `github.sh` | Image PR and PR comments through the GitHub API |
| `changed.sh` | Changed manifests or Terraform roots in a merge |
| `iac-run.sh` | IaC: plan (PR comment), apply (manifest write, record) |
| `litellm-keyjob.sh` | LiteLLM key job inside the VPC (generate, rotate, test) |
| `update-manifest.sh` | Pin a digest or set an env value in a manifest |
| `pipelines/cloudbuild/*.yaml` | build, promote, deploy, iac-plan, iac-apply, ct-switch |
| `pipelines/build/cloudNativeBuildPipeline.groovy`, `pipelines/cloudrun/cloudRunDeployPipeline.groovy`, `iac/Jenkinsfile-IAM` | The same steps for Jenkins |
| `iac/terraform/modules/agent-identity/*.tf`, `iac/terraform/agents/ofin/{dev,prod}/*.tf` | Agent identity module and roots |
| `parking/` | The parking image |
