"""The two pipelines and the two jobs against Control Tower (slice 2).

staging:    commit check -> build -> gate (drift) -> deploy -> eval -> stage 10
production: commit check (reuse) -> gate -> deploy at 0% -> eval -> sanity -> switch -> live
"""

from app.services import cloud_run
from tests.helpers import BUILD_SA, EVAL_SA, IAC_SA, PROD_SA, STAGING_SA, Api, ok
from tests.integration.journey import (
    ACCESSOR,
    COMMIT_A,
    COMMIT_B,
    COMMIT_C,
    PROJECT,
    REPO,
    build_report,
    commit_check,
    deploy_report,
    env_body,
    gate,
    release,
    run_eval,
    run_sanity,
    stage_and_deploy,
    switch_traffic,
    tid,
    walk_to_stage_8,
    walk_to_stage_9,
    walk_to_stage_12,
)

D1 = "sha256:" + "1" * 64
D2 = "sha256:" + "2" * 64
D3 = "sha256:" + "3" * 64


def failures(resp) -> dict:
    body = ok(resp, 201)
    assert body["decision"] == "blocked", body
    return {c["name"]: c for c in body["checks"] if not c["passed"]}


def test_build_pipeline_asks_before_it_builds(client):
    api = Api(client)
    t = walk_to_stage_9(api)

    # Nothing recorded yet: blocked, and a build without an allowed check is refused.
    assert set(failures(commit_check(api, "staging", COMMIT_A))) == {"commit_matches"}
    body = {"image_digest": D1, "repo": REPO, "commit_id": COMMIT_A}
    assert api.machine(BUILD_SA, "/api/machine/v1/builds", body).json()["code"] == (
        "commit_check_required"
    )

    t = ok(api.act("dev", t, "record_commit", data={"commit_id": COMMIT_A}))
    check = ok(commit_check(api, "staging", COMMIT_A), 201)
    assert (check["decision"], check["mode"]) == ("allowed", "build")
    assert check["config_repo_folder"] == "AIPC/cloudrun-athena-dev/aix-agent-financial-advisor"
    # A check for another commit cannot be used for this build.
    other = ok(commit_check(api, "staging", COMMIT_B), 201)["check_id"]
    assert build_report(api, D1, COMMIT_A, check_id=other).status_code == 409
    ok(build_report(api, D1, COMMIT_A, check_id=check["check_id"]), 201)

    # Production is not open yet, and only the build pipeline may ask.
    assert "ticket_stage" in failures(commit_check(api, "production", COMMIT_A))
    assert commit_check(api, "staging", COMMIT_A, sa=STAGING_SA).status_code == 403


def test_staging_gate_lists_every_difference(client):
    api = Api(client)
    t = walk_to_stage_9(api)
    t = ok(api.act("dev", t, "record_commit", data={"commit_id": COMMIT_A}))
    ok(build_report(api, D1, COMMIT_A), 201)

    def bindings(*extra):
        live = [
            {
                "resource": f"//secretmanager.googleapis.com/projects/66036035638/secrets/{n}",
                "role": ACCESSOR,
            }
            for n in ("litellm-key-ofin-dev", *extra)
        ]
        return {"project_id": PROJECT, "project_number": "66036035638", "bindings": live}

    f = failures(gate(api, "staging", D1, iam=bindings("litellm-key-other-agent")))
    assert set(f) == {"resource_iam_matches"}
    assert "litellm-key-other-agent" in f["resource_iam_matches"]["message"]
    f = failures(gate(api, "staging", D1, iam={**bindings(), "bindings": []}))
    assert "missing" in f["resource_iam_matches"]["message"]
    f = failures(gate(api, "staging", D1, iam={**bindings(), "incomplete": ["secrets/x"]}))
    assert set(f) == {"iam_read_complete"}
    f = failures(
        gate(api, "staging", D1, iam_roles=["roles/cloudtrace.agent", "roles/aiplatform.user"])
    )
    assert set(f) == {"iam_roles_match", "no_model_access_roles"}
    assert set(failures(gate(api, "staging", D1, service_account_email="x@y.com"))) == {
        "identity_matches"
    }
    assert set(failures(gate(api, "staging", D1, litellm_key_secret_name="other"))) == {
        "key_secret_matches"
    }
    assert set(failures(gate(api, "staging", "sha256:" + "9" * 64))) == {"image_reported"}
    assert set(failures(gate(api, "staging", D1, source_repo="AIP/unknown"))) == {
        "repository_registered"
    }
    assert gate(api, "staging", D1, sa=PROD_SA).status_code == 403

    events = [n["event"] for n in ok(api.get("pe", "/api/v1/notifications"))]
    assert "deploy_blocked" in events


def test_staging_deploy_waits_for_the_eval(client):
    api = Api(client)
    t = walk_to_stage_9(api)
    t = ok(api.act("dev", t, "record_commit", data={"commit_id": COMMIT_A}))
    ok(build_report(api, D1, COMMIT_A), 201)
    first = ok(gate(api, "staging", D1, idempotency_key="run-42"), 201)
    again = ok(gate(api, "staging", D1, idempotency_key="run-42"), 200)
    assert again["request_id"] == first["request_id"]
    assert first["otel_resource_attributes"]["ct.release_id"] == str(first["request_id"])
    assert deploy_report(api, first["deploy_token"]).status_code == 401  # replaced token
    assert deploy_report(api, again["deploy_token"], sa=PROD_SA).status_code == 403

    r = ok(deploy_report(api, again["deploy_token"]))
    assert (r["release_state"], r["ticket_stage"]) == ("awaiting_eval", "9")
    assert ok(deploy_report(api, again["deploy_token"]))["repeated"] is True
    # No job starter in tests: the pipeline is told to kick the eval.
    rel = release(api, r["release_id"])
    assert rel["next"] == "kick_eval"
    assert (
        api.machine_get(PROD_SA, f"/api/machine/v1/releases/{r['release_id']}").status_code == 403
    )

    result = run_eval(api, r["release_id"], ("pass",) * 19 + ("fail",))
    assert (result["decision"], result["pass_rate"]) == ("passed", 0.95)
    t = ok(api.get("quality", f"/api/v1/tickets/{tid(t)}"))
    assert (t["current_stage"], t["config"]["status"]) == ("10", "staged")
    assert t["eval_runs"][0]["not_passed"][0]["case_id"] == "case-19"
    assert any(a["stage"] == "9" and a["decision"] == "approved" for a in t["approvals"])
    assert release(api, r["release_id"])["next"] == "done"


def test_staging_eval_below_threshold_returns_to_developer(client):
    api = Api(client)
    t = walk_to_stage_9(api)
    t = ok(api.act("dev", t, "record_commit", data={"commit_id": COMMIT_A}))
    ok(build_report(api, D1, COMMIT_A), 201)
    g = ok(gate(api, "staging", D1), 201)
    ok(deploy_report(api, g["deploy_token"]))
    result = run_eval(api, g["request_id"], ("pass",) * 5 + ("fail",))
    assert (result["decision"], result["release_state"]) == ("failed", "eval_failed")

    t = ok(api.get("dev", f"/api/v1/tickets/{tid(t)}"))
    assert t["current_stage"] == "9" and t["staged_commits"][0]["status"] == "superseded"
    assert "eval_failed" in [n["event"] for n in ok(api.get("dev", "/api/v1/notifications"))]
    # The failed commit cannot come back; a new commit goes through.
    assert api.act("dev", t, "record_commit", data={"commit_id": COMMIT_A}).json()["code"] == (
        "commit_failed_eval"
    )
    assert "not_failed_before" in failures(commit_check(api, "staging", COMMIT_A))
    t = stage_and_deploy(api, t, COMMIT_B, D2)
    assert t["current_stage"] == "10"


def test_eval_errors_can_be_run_again(client):
    api = Api(client)
    t = walk_to_stage_9(api)
    t = ok(api.act("dev", t, "record_commit", data={"commit_id": COMMIT_A}))
    ok(build_report(api, D1, COMMIT_A), 201)
    g = ok(gate(api, "staging", D1), 201)
    ok(deploy_report(api, g["deploy_token"]))
    rid = g["request_id"]

    assert run_eval(api, rid, ("pass",) * 3)["decision"] == "error"  # too few cases
    ok(api.machine(STAGING_SA, f"/api/machine/v1/releases/{rid}/eval:kick"))
    wrong = run_eval(api, rid, observed_revision="some-other-revision")
    assert wrong["decision"] == "error" and "revision" in wrong["reason"]
    assert run_eval(api, rid)["decision"] == "passed"
    assert ok(api.get("quality", f"/api/v1/tickets/{tid(t)}"))["current_stage"] == "10"
    # Only the eval runner's account may start an eval run.
    assert api.machine(STAGING_SA, f"/api/machine/v1/releases/{rid}/eval-runs").status_code == 403


def test_production_deploys_at_zero_then_switches(client):
    api = Api(client)
    t = walk_to_stage_9(api)
    t = stage_and_deploy(api, t, COMMIT_A, D1)
    t = ok(api.act("quality", t, "approve"))
    t = ok(api.act("security", t, "approve"))
    t = ok(api.act("lead", t, "approve", data={"production_budget": "750"}))

    # Saved but not completed: the production gate refuses.
    ok(api.put("pe", f"/api/v1/tickets/{tid(t)}/environments/production", env_body(True)))
    assert "environment_confirmed" in failures(gate(api, "production", D1))
    t = ok(api.act("pe", t, "complete"))

    # Production reuses the staging image; any other image is refused.
    assert "image_matches_staging" in failures(gate(api, "production", D3))
    assert "commit_matches" in failures(commit_check(api, "production", COMMIT_C))

    check = ok(commit_check(api, "production", COMMIT_A), 201)
    assert (check["mode"], check["image_digest"]) == ("reuse", D1)
    g = ok(gate(api, "production", D1), 201)
    assert g["decision"] == "allowed", g
    ok(deploy_report(api, g["deploy_token"], sa=PROD_SA))
    assert "no_release_in_progress" in failures(gate(api, "production", D1))
    assert release(api, g["request_id"], PROD_SA)["switch"] is None

    assert run_eval(api, g["request_id"])["release_state"] == "awaiting_sanity"
    assert run_sanity(api, g["request_id"])["release_state"] == "awaiting_switch"
    rel = release(api, g["request_id"], PROD_SA)
    assert rel["next"] == "switch" and rel["switch"]["revision"]
    bad = {"switch_token": g["deploy_token"], "result": "succeeded"}
    path = f"/api/machine/v1/releases/{g['request_id']}/traffic"
    assert (
        api.machine(PROD_SA, path, bad).status_code == 401
    )  # a deploy token is not a switch token
    assert switch_traffic(api, g["request_id"])["ticket_status"] == "live"

    t = ok(api.get("owner", f"/api/v1/tickets/{tid(t)}"))
    assert t["status"] == "live" and t["current_stage"] is None
    results = {c["check_name"]: c["result"] for c in t["sanity_checks"]}
    assert results["traces"] == "passed" and results["cmek"] == "skipped"
    trail = ok(api.get("finance", f"/api/v1/tickets/{tid(t)}/audit"))
    assert {r["table_name"] for r in trail} >= {"releases", "eval_runs", "commit_checks"}


def test_sanity_failure_keeps_traffic_and_tells_the_pe(client, monkeypatch):
    api = Api(client)
    t = walk_to_stage_12(api)
    ok(commit_check(api, "production", COMMIT_A), 201)
    g = ok(gate(api, "production", D1), 201)
    ok(deploy_report(api, g["deploy_token"], sa=PROD_SA))
    run_eval(api, g["request_id"])
    assert run_sanity(api, g["request_id"], failed=("guardrails",))["decision"] == "failed"
    assert release(api, g["request_id"], PROD_SA)["next"] == "stop"
    t = ok(api.get("pe", f"/api/v1/tickets/{tid(t)}"))
    assert (t["current_stage"], t["status"]) == ("12", "in_review")
    assert "sanity_check_failed" in [n["event"] for n in ok(api.get("pe", "/api/v1/notifications"))]

    # The PE fixes it and runs the check again (Control Tower starts the sanity job).
    started = []
    monkeypatch.setattr(cloud_run, "start_job", lambda kind, rid: started.append(kind) or True)
    t = ok(api.act("pe", t, "rerun_sanity"))
    assert started == ["sanity"]
    run_sanity(api, g["request_id"])
    assert switch_traffic(api, g["request_id"])["ticket_status"] == "live"


def test_production_eval_failure_stays_at_stage_12(client):
    api = Api(client)
    t = walk_to_stage_12(api)
    ok(commit_check(api, "production", COMMIT_A), 201)
    g = ok(gate(api, "production", D1), 201)
    ok(deploy_report(api, g["deploy_token"], sa=PROD_SA))
    assert run_eval(api, g["request_id"], ("fail",) * 6)["release_state"] == "eval_failed"
    t = ok(api.get("pe", f"/api/v1/tickets/{tid(t)}"))
    assert t["current_stage"] == "12"
    # Someone runs the eval again (for example after a model hiccup).
    ok(api.machine(PROD_SA, f"/api/machine/v1/releases/{g['request_id']}/eval:kick"))
    assert run_eval(api, g["request_id"])["release_state"] == "awaiting_sanity"
    run_sanity(api, g["request_id"])
    assert switch_traffic(api, g["request_id"])["ticket_status"] == "live"


def test_terraform_values_become_a_proposal(client):
    api = Api(client)
    t = walk_to_stage_8(api)
    record = {k: v for k, v in env_body().items() if k != "config_repo_folder"}
    body = {
        "source_repo": REPO,
        "environment": "staging",
        "record": record,
        "terraform": {"run_id": "cloudbuild/123", "config_commit": "f" * 40},
    }
    assert api.machine(EVAL_SA, "/api/machine/v1/environment-records", body).status_code == 403
    first = ok(api.machine(IAC_SA, "/api/machine/v1/environment-records", body), 201)
    second = ok(api.machine(IAC_SA, "/api/machine/v1/environment-records", body), 201)
    t = ok(api.get("pe", f"/api/v1/tickets/{tid(t)}"))
    proposal = t["terraform_proposals"]["staging"]
    assert proposal["proposal_id"] == second["proposal_id"]
    assert proposal["record"]["iam_bindings"][0]["role"] == ACCESSOR

    # The PE saves with the newest proposal; an older one is refused as stale.
    path = f"/api/v1/tickets/{tid(t)}/environments/staging"
    stale = {**env_body(), "proposal_id": first["proposal_id"]}
    assert api.put("pe", path, stale).status_code == 409
    t = ok(api.put("pe", path, {**env_body(), "proposal_id": second["proposal_id"]}))
    assert t["terraform_proposals"] == {}
    assert t["environments"]["staging"]["confirmed_at"] is None  # not done until "complete"
    t = ok(api.act("pe", t, "complete"))
    assert t["environments"]["staging"]["confirmed_at"] is not None


def test_checks_turned_off_go_straight_through(client):
    """release_checks off: staging 9 -> 10 after the deploy; production 0 % -> switch -> live."""
    api = Api(client)
    path = "/api/v1/admin/settings/release_checks"
    assert api.put("gov", path, {"value": {"eval": False, "sanity": False}}).status_code == 403
    ok(api.put("admin", path, {"value": {"eval": False, "sanity": False}}))

    t = walk_to_stage_9(api)
    t = ok(api.act("dev", t, "record_commit", data={"commit_id": COMMIT_A}))
    ok(build_report(api, D1, COMMIT_A), 201)
    g = ok(gate(api, "staging", D1), 201)
    r = ok(deploy_report(api, g["deploy_token"]))
    assert (r["release_state"], r["ticket_stage"]) == ("completed", "10")
    t = ok(api.get("quality", f"/api/v1/tickets/{tid(t)}"))
    assert any(a["reason"] == "the quality check is turned off" for a in t["approvals"])

    t = ok(api.act("quality", t, "approve"))
    t = ok(api.act("security", t, "approve"))
    t = ok(api.act("lead", t, "approve"))
    ok(api.put("pe", f"/api/v1/tickets/{tid(t)}/environments/production", env_body(True)))
    t = ok(api.act("pe", t, "complete"))
    assert ok(commit_check(api, "production", COMMIT_A), 201)["image_digest"] == D1
    g = ok(gate(api, "production", D1), 201)
    r = ok(deploy_report(api, g["deploy_token"], sa=PROD_SA))
    assert r["release_state"] == "awaiting_switch"
    assert switch_traffic(api, g["request_id"])["ticket_status"] == "live"


def test_developer_sends_a_wrong_testing_setup_back(client):
    api = Api(client)
    t = walk_to_stage_9(api)
    t = ok(api.act("dev", t, "record_commit", data={"commit_id": COMMIT_A}))
    assert api.act("dev", t, "return").status_code == 422  # a reason is required
    t = ok(
        api.act("dev", t, "return", reason="The account and key were typed, not made by Terraform")
    )
    assert t["current_stage"] == "8"
    assert t["staged_commits"][0]["status"] == "superseded"
    assert t["environments"]["staging"]["confirmed_at"] is None
    assert "commit_matches" in failures(commit_check(api, "staging", COMMIT_A))
    ok(api.put("pe", f"/api/v1/tickets/{tid(t)}/environments/staging", env_body()))
    t = ok(api.act("pe", t, "complete"))
    assert t["current_stage"] == "9" and t["environments"]["staging"]["confirmed_at"]
