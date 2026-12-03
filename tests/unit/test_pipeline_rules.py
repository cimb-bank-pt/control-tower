"""Slice 2 rules: commit check, eval decision, release states, resource IAM checks."""

from dataclasses import replace
from decimal import Decimal

import pytest

from app.db.enums import ReleaseState as S
from app.domain import gate_checks
from app.domain.commit_checks import CommitFacts, evaluate_commit
from app.domain.eval_gate import EvalRules, decide_eval
from app.domain.release_states import ReleaseStateError, next_action, next_state

SHA = "a" * 40

# ----- commit check -----------------------------------------------------------------

STAGING = CommitFacts(
    environment="staging",
    commit_id=SHA,
    ticket_found=True,
    stage="9",
    current_commit=SHA,
    current_commit_status="staged",
)


def _failed(facts: CommitFacts) -> set[str]:
    return {c.name for c in evaluate_commit(facts).checks if not c.passed}


def test_staging_commit_check():
    d = evaluate_commit(STAGING)
    assert (d.allowed, d.mode) == (True, "build")
    assert _failed(replace(STAGING, current_commit="b" * 40)) == {"commit_matches"}
    assert _failed(replace(STAGING, stage="10")) == {"ticket_stage"}
    assert _failed(replace(STAGING, failed_eval_before=True)) == {"not_failed_before"}
    assert _failed(replace(STAGING, ticket_closed="ticket is rejected")) == {"ticket_open"}
    assert not evaluate_commit(replace(STAGING, ticket_found=False)).allowed


def test_production_commit_check_reuses_the_staging_image():
    prod = replace(
        STAGING,
        environment="production",
        stage="12",
        current_commit_status="approved",
        staging_image_digest="sha256:1",
    )
    assert (evaluate_commit(prod).allowed, evaluate_commit(prod).mode) == (True, "reuse")
    assert _failed(replace(prod, staging_image_digest=None)) == {"staging_image_known"}
    assert _failed(replace(prod, current_commit_status="staged")) == {"commit_matches"}


# ----- eval decision -----------------------------------------------------------------

RULES = EvalRules(Decimal("0.95"), min_cases=5, max_error_rate=Decimal("0.1"))


def test_eval_pass_rate_against_threshold():
    passed = decide_eval(["pass"] * 19 + ["fail"], RULES)
    assert (passed.decision, passed.pass_rate) == ("passed", Decimal("0.9500"))
    failed = decide_eval(["pass"] * 5 + ["fail"], RULES)
    assert failed.decision == "failed" and "83.33%" in failed.reason


def test_eval_errors_are_left_out_but_limited():
    # 1 error in 20 (5%) is allowed and not counted in the rate.
    d = decide_eval(["pass"] * 19 + ["error"], RULES)
    assert (d.decision, d.pass_rate, d.errors) == ("passed", Decimal("1.0000"), 1)
    assert decide_eval(["pass"] * 8 + ["error"] * 2, RULES).decision == "error"  # 20 % errors
    assert decide_eval(["pass"] * 4, RULES).decision == "error"  # too few cases
    assert decide_eval(["pass"] * 6, RULES, runner_error="judge down").decision == "error"


# ----- release states -------------------------------------------------------------------


def test_staging_release_path():
    state = next_state("staging", S.AWAITING_EVAL, "eval_started")
    assert next_state("staging", state, "eval_passed") == S.COMPLETED
    assert next_state("staging", state, "eval_failed") == S.EVAL_FAILED
    with pytest.raises(ReleaseStateError):
        next_state("staging", S.EVAL_FAILED, "eval_started")  # the ticket went back to 9


def test_production_release_path():
    path = [
        ("eval_started", S.EVAL_RUNNING),
        ("eval_passed", S.AWAITING_SANITY),
        ("sanity_started", S.SANITY_RUNNING),
        ("sanity_failed", S.SANITY_FAILED),
        ("sanity_started", S.SANITY_RUNNING),
        ("sanity_passed", S.AWAITING_SWITCH),
        ("switch_failed", S.SWITCH_FAILED),
        ("switch_succeeded", S.COMPLETED),
    ]
    state = S.AWAITING_EVAL
    for event, expected in path:
        state = next_state("production", state, event)
        assert state == expected, event
    with pytest.raises(ReleaseStateError):
        next_state("production", S.AWAITING_EVAL, "switch_succeeded")
    assert next_state("production", S.AWAITING_SWITCH, "superseded") == S.SUPERSEDED


def test_next_action_for_the_polling_pipeline():
    assert next_action(S.AWAITING_EVAL) == "wait"
    assert next_action(S.AWAITING_EVAL, job_start_failed=True) == "kick_eval"
    assert next_action(S.AWAITING_SWITCH) == "switch"
    assert next_action(S.COMPLETED) == "done"
    assert next_action(S.SANITY_FAILED) == "stop"


# ----- resource IAM ------------------------------------------------------------------------

KEY = "//secretmanager.googleapis.com/projects/{}/secrets/k"
INPUT = gate_checks.GateInput(
    environment="staging",
    source_repo="r",
    image_digest="sha256:1",
    service_account_email="sa@p",
    iam_roles=["roles/cloudtrace.agent"],
    litellm_key_secret_name="k",
    iam_bindings=[{"resource": KEY.format("123"), "role": "roles/x"}],
    project_number="123",
)
RECORD = gate_checks.GateRecord(
    ticket_found=True,
    expected_commit=SHA,
    env_recorded=True,
    env_confirmed=True,
    service_account_email="sa@p",
    iam_roles=["roles/cloudtrace.agent"],
    litellm_key_secret_name="k",
    build_found=True,
    build_repo="r",
    build_commit=SHA,
    gcp_project="proj",
    iam_bindings=[{"resource": KEY.format("proj"), "role": "roles/x"}],
)


def _gate_failures(inp=INPUT, rec=RECORD) -> dict:
    return {c.name: c for c in gate_checks.evaluate_gate(inp, rec).failures}


def test_resource_roles_match_across_project_number_and_id():
    assert _gate_failures() == {}
    extra = replace(INPUT, iam_bindings=[*INPUT.iam_bindings, {"resource": "x", "role": "roles/y"}])
    assert "not on record: roles/y on x" in _gate_failures(extra)["resource_iam_matches"].message
    assert set(_gate_failures(replace(INPUT, iam_incomplete=["secrets/z"]))) == {
        "iam_read_complete"
    }


def test_model_access_roles_are_always_refused():
    bad = replace(INPUT, iam_bindings=[{"resource": "x", "role": "roles/aiplatform.user"}])
    assert "no_model_access_roles" in _gate_failures(bad)


def test_production_needs_the_staging_image_and_no_open_release():
    prod_in = replace(INPUT, environment="production")
    prod_rec = replace(RECORD, staging_image_digest="sha256:1")
    assert _gate_failures(prod_in, prod_rec) == {}
    assert "image_matches_staging" in _gate_failures(
        prod_in, replace(prod_rec, staging_image_digest="sha256:2")
    )
    assert "no_release_in_progress" in _gate_failures(
        prod_in, replace(prod_rec, release_in_progress=True)
    )


def _message(facts: CommitFacts) -> str:
    return next(c.message for c in evaluate_commit(facts).checks if c.name == "commit_matches")


def test_commit_message_names_the_real_reason():
    # Nothing recorded yet (negative test N1)
    assert "record this commit at stage 9 first" in _message(replace(STAGING, current_commit=None))
    # Another commit is recorded (negative test N2, finding F4)
    other = _message(replace(STAGING, current_commit="b" * 40))
    assert "not the recorded commit (bbbbbbbbbbbb)" in other
    assert "record this commit at stage 9 first" not in other
    # Production: another commit, or the right commit not approved yet
    prod = replace(
        STAGING,
        environment="production",
        stage="12",
        current_commit_status="approved",
        staging_image_digest="sha256:" + "c" * 64,
    )
    assert "not the commit approved at stage 11 (bbbbbbbbbbbb)" in _message(
        replace(prod, current_commit="b" * 40)
    )
    staged = replace(prod, current_commit_status="staged")
    assert "not approved for production yet" in _message(staged)
    assert "no commit is approved for production" in _message(replace(prod, current_commit=None))
