"""Reusable steps that walk the Ofin agent through the ticket journey via the API."""

from tests.helpers import BUILD_SA, EVAL_SA, PROD_SA, SANITY_SA, STAGING_SA, Api, ok

REPO = "AIP/aix-agent-financial-advisor"
PROJECT = "devx-cimb-ct-poc"
PROJECT_NUMBER = "66036035638"
SA = f"agt-ofin-dev@{PROJECT}.iam.gserviceaccount.com"
ROLES = ["roles/cloudtrace.agent"]
KEY = "litellm-key-ofin-dev"
ACCESSOR = "roles/secretmanager.secretAccessor"
# As Terraform reports it (project id) ...
BINDINGS = [
    {
        "resource": f"//secretmanager.googleapis.com/projects/{PROJECT}/secrets/{KEY}",
        "role": ACCESSOR,
    }
]
# ... and as the deploy pipeline reads it live (Asset search uses the project number).
LIVE_BINDINGS = [
    {
        "resource": f"//secretmanager.googleapis.com/projects/{PROJECT_NUMBER}/secrets/{KEY}",
        "role": ACCESSOR,
    }
]
CASES_SHA = "c" * 64
REVISION = "aix-agent-financial-advisor-r00000001"
COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
COMMIT_C = "c" * 40

# Ofin's risk answers: Gen AI, customer-facing (Q5=C), sensitive personal data (Q7=C).
OFIN_ANSWERS = {
    0: "B",
    1: "B",
    2: "B",
    3: "B",
    4: "C",
    5: "C",
    6: "B",
    7: "C",
    8: "B",
    9: "B",
    10: "C",
    11: "B",
}


def option_ids(api: Api, answers: dict[int, str]) -> list[str]:
    q = ok(api.get("owner", "/api/v1/questionnaire"))
    ai_type = q["ai_types"][answers[0]]
    ids = []
    for question in q["questions"]:
        if question["ai_type"] not in (None, ai_type):
            continue
        n = question["question_number"]
        if n in answers:
            ids += [o["option_id"] for o in question["options"] if o["label"] == answers[n]]
    return ids


def ref_ids(api: Api) -> dict:
    ref = api.ref()
    return {
        "bu": next(
            b["business_unit_id"] for b in ref["business_units"] if b["name"] == "Wealth Management"
        ),
        "sg": next(m["model_id"] for m in ref["models"] if m["name"] == "gemini-3.5-flash-sg"),
        "global": next(m["model_id"] for m in ref["models"] if m["name"] == "gemini-3.5-flash"),
    }


def create_ticket(api: Api) -> dict:
    ids = ref_ids(api)
    return ok(
        api.post(
            "owner",
            "/api/v1/tickets",
            {
                "title": "Ofin financial advisor",
                "description": "Customer-facing wealth and savings advisor (Athena).",
                "business_unit_id": ids["bu"],
            },
        ),
        201,
    )


def build_body(api: Api, model: str, exception: bool = True) -> dict:
    ids = ref_ids(api)
    body = {
        "purpose": "Answers customer questions about savings and mutual funds; customers use it.",
        "model_ids": [ids[model]],
        "tools": [
            {
                "registry_entry": "tool/finance/compound-interest",
                "access_mode": "agent_identity",
                "access_reason": "calculation only, no user data",
            },
            {
                "registry_entry": "tool/rag/athena-kb",
                "access_mode": "agent_identity",
                "access_reason": "product documents are public to all customers",
            },
        ],
        "called_ticket_ids": [],
        "data_sources": [
            {"source_name": "Product documents (RAG corpus)", "access_mode": "read"},
            {"source_name": "Conversation sessions", "access_mode": "write"},
        ],
        "permissions_requested": "Read the RAG corpus; read the LiteLLM key secret.",
        "personal_data_level": "sensitive",
        "requested_budget": "50",
        "exceptions": [],
    }
    if exception:
        body["exceptions"] = [
            {
                "privilege": "Runtime identity shared with LiteLLM; holds roles/aiplatform.user",
                "justification": "No per-agent identity exists yet in devx-cimb-ct-poc",
                "duration": "until a per-agent identity is created",
                "owner_id": api.user_id("pe"),
            }
        ]
    return body


def env_body(production: bool = False) -> dict:
    body = {
        "runtime": "cloud_run",
        "gcp_project": "devx-cimb-ct-poc",
        "service_account_email": SA,
        "iam_roles": ROLES,
        "iam_bindings": BINDINGS,
        "litellm_key_secret_name": KEY,
        "litellm_key_alias": "ofin-prod" if production else "ofin-dev",
        "config_repo_folder": "AIPC/cloudrun-athena-dev/aix-agent-financial-advisor",
    }
    if production:
        body["agent_identifier"] = "aix-agent-financial-advisor"
        body["agent_registry_entry"] = "agents/aix-agent-financial-advisor"
    return body


def commit_check(api: Api, env: str, commit: str, sa: str = BUILD_SA):
    body = {"source_repo": REPO, "environment": env, "commit_id": commit}
    return api.machine(sa, "/api/machine/v1/commit-checks", body)


def build_report(api: Api, digest: str, commit: str, check_id: str | None = None):
    """The build pipeline asks first (commit check), builds, then reports the image."""
    if check_id is None:
        check_id = ok(commit_check(api, "staging", commit), 201)["check_id"]
    body = {
        "image_digest": digest,
        "repo": REPO,
        "commit_id": commit,
        "image_tag": "1.1.0",
        "commit_check_id": check_id,
        "eval_cases_uri": f"gs://ct-eval-cases/{REPO}/{commit}/cases.yaml",
        "eval_cases_sha256": CASES_SHA,
    }
    return api.machine(BUILD_SA, "/api/machine/v1/builds", body)


def gate(api: Api, env: str, digest: str, sa: str | None = None, **overrides):
    body = {
        "source_repo": REPO,
        "environment": env,
        "image_digest": digest,
        "service_account_email": SA,
        "iam_roles": ROLES,
        "litellm_key_secret_name": f"projects/{PROJECT}/secrets/{KEY}/versions/latest",
        "pipeline_name": "deploy.yaml",
        "iam": {
            "project_id": PROJECT,
            "project_number": PROJECT_NUMBER,
            "bindings": LIVE_BINDINGS,
            "incomplete": [],
        },
        **overrides,
    }
    caller = sa or (STAGING_SA if env == "staging" else PROD_SA)
    headers = {}
    if "idempotency_key" in body:
        headers["Idempotency-Key"] = body.pop("idempotency_key")
    return api.machine(caller, "/api/machine/v1/gate-requests", body, **headers)


def deploy_report(api: Api, token: str, result: str = "succeeded", sa: str = STAGING_SA):
    runtime = {
        "service": "aix-agent-financial-advisor",
        "project": PROJECT,
        "region": "asia-southeast2",
        "revision": REVISION,
        "tag": "c00000001",
        "candidate_url": "https://c00000001---aix-agent-financial-advisor.run.app",
    }
    body = {"deploy_token": token, "result": result, "runtime": runtime}
    return api.machine(sa, "/api/machine/v1/deployments", body)


def release(api: Api, release_id: str, sa: str = STAGING_SA) -> dict:
    return ok(api.machine_get(sa, f"/api/machine/v1/releases/{release_id}"))


def run_eval(api: Api, release_id: str, outcomes=("pass",) * 6, **result) -> dict:
    """The eval runner job: start, then post one outcome per case."""
    run = ok(api.machine(EVAL_SA, f"/api/machine/v1/releases/{release_id}/eval-runs"), 201)
    body = {
        "status": "completed",
        "observed_revision": REVISION,
        "cases_sha256": CASES_SHA,
        "cases": [{"id": f"case-{i}", "outcome": o} for i, o in enumerate(outcomes)],
        **result,
    }
    return ok(api.machine(EVAL_SA, f"/api/machine/v1/eval-runs/{run['eval_run_id']}/result", body))


def run_sanity(api: Api, release_id: str, failed: tuple = ()) -> dict:
    """The sanity job: start, then post the four required checks."""
    ok(api.machine(SANITY_SA, f"/api/machine/v1/releases/{release_id}/sanity-runs"), 201)
    checks = ["no_direct_model_access", "gateway_routing", "guardrails", "traces"]
    results = [
        {"check": c, "result": "failed" if c in failed else "passed", "detail": "test"}
        for c in checks
    ]
    path = f"/api/machine/v1/releases/{release_id}/sanity-results"
    return ok(api.machine(SANITY_SA, path, {"results": results}))


def switch_traffic(api: Api, release_id: str) -> dict:
    token = release(api, release_id, PROD_SA)["switch"]["token"]
    body = {"switch_token": token, "result": "succeeded", "observed": {"percent": 100}}
    return ok(api.machine(PROD_SA, f"/api/machine/v1/releases/{release_id}/traffic", body))


def tid(t: dict) -> str:
    return t["ticket_id"]


def walk_to_stage_8(api: Api) -> dict:
    t = create_ticket(api)
    t = ok(api.act("owner", t, "submit"))
    t = ok(api.act("approver", t, "approve"))
    ok(
        api.put(
            "owner",
            f"/api/v1/tickets/{tid(t)}/risk-answers",
            {"option_ids": option_ids(api, OFIN_ANSWERS)},
        )
    )
    t = ok(api.act("owner", t, "submit"))
    t = ok(api.act("gov", t, "finalise", data={"final_tier": "tier_2"}))
    t = ok(api.act("owner", t, "assign_developer", data={"user_id": api.user_id("dev")}))
    upload_doc(api, t)
    ok(api.put("dev", f"/api/v1/tickets/{tid(t)}/build", build_body(api, "sg")))
    t = ok(api.act("dev", t, "submit"))
    t = ok(api.act("dpo", t, "approve"))
    exc = t["exceptions"][0]
    t = ok(
        api.act(
            "gov",
            t,
            "approve",
            data={
                "decisions": [
                    {
                        "exception_id": exc["exception_id"],
                        "conditions": "Replace before production",
                        "review_date": "2027-02-28",
                    }
                ]
            },
        )
    )
    t = ok(api.act("arch", t, "approve", data={"source_repo": REPO}))
    assert t["current_stage"] == "8"
    return t


def walk_to_stage_9(api: Api) -> dict:
    t = walk_to_stage_8(api)
    ok(api.put("pe", f"/api/v1/tickets/{tid(t)}/environments/staging", env_body()))
    t = ok(api.act("pe", t, "complete"))
    assert t["current_stage"] == "9"
    return t


def upload_doc(api: Api, t: dict) -> None:
    files = {"file": ("ofin-solution.md", b"# Ofin solution design\n", "text/markdown")}
    resp = api.c.post(f"/api/v1/tickets/{tid(t)}/solution-doc", files=files, headers=api._h("dev"))
    ok(resp)


def stage_and_deploy(api: Api, t: dict, commit: str, digest: str) -> dict:
    """Stage 9 end to end: record, build, gate, deploy, eval passes -> stage 10."""
    t = ok(api.act("dev", t, "record_commit", data={"commit_id": commit}))
    ok(build_report(api, digest, commit), 201)
    g = ok(gate(api, "staging", digest), 201)
    assert g["decision"] == "allowed", g
    ok(deploy_report(api, g["deploy_token"]))
    assert run_eval(api, g["request_id"])["decision"] == "passed"
    return ok(api.get("owner", f"/api/v1/tickets/{tid(t)}"))


def go_live(api: Api, t: dict, commit: str, digest: str) -> dict:
    """Production: commit check (reuse), gate, deploy at 0%, eval, sanity, switch -> live."""
    check = ok(commit_check(api, "production", commit), 201)
    assert (check["decision"], check["image_digest"]) == ("allowed", digest), check
    g = ok(gate(api, "production", digest), 201)
    assert g["decision"] == "allowed", g
    ok(deploy_report(api, g["deploy_token"], sa=PROD_SA))
    assert run_eval(api, g["request_id"])["release_state"] == "awaiting_sanity"
    assert run_sanity(api, g["request_id"])["release_state"] == "awaiting_switch"
    assert switch_traffic(api, g["request_id"])["ticket_status"] == "live"
    return ok(api.get("owner", f"/api/v1/tickets/{tid(t)}"))


def walk_to_stage_12(api: Api) -> dict:
    t = walk_to_stage_9(api)
    t = stage_and_deploy(api, t, COMMIT_A, "sha256:" + "1" * 64)
    t = ok(api.act("quality", t, "approve"))
    t = ok(api.act("security", t, "approve"))
    t = ok(api.act("lead", t, "approve", data={"production_budget": "750"}))
    ok(api.put("pe", f"/api/v1/tickets/{tid(t)}/environments/production", env_body(True)))
    t = ok(api.act("pe", t, "complete"))
    assert t["current_stage"] == "12"
    return t
