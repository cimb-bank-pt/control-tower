import uuid

import pytest

from app.db.enums import ConfigStatus, PersonalDataLevel, RiskTier, Stage, TicketStatus
from app.domain import gate_checks, residency, role_rules
from app.domain.policy import ActorFacts, TicketFacts, can_act
from app.domain.transitions import Facts, TransitionError, actions_for, resolve

OWNER, DEV, ALICE, BOB, ADMIN = (uuid.uuid4() for _ in range(5))


# ----- transitions -----------------------------------------------------------


@pytest.mark.parametrize(
    ("pd", "dpo_current", "exceptions", "expected"),
    [
        (PersonalDataLevel.NONE, False, False, Stage.S7),
        (PersonalDataLevel.NONE, False, True, Stage.S6B),
        (PersonalDataLevel.GENERAL, False, False, Stage.S6A),
        (PersonalDataLevel.SENSITIVE, False, True, Stage.S6A),
        (PersonalDataLevel.SENSITIVE, True, False, Stage.S7),  # B5/B7 unchanged since 6a
        (PersonalDataLevel.SENSITIVE, True, True, Stage.S6B),
    ],
)
def test_after_build_routes(pd, dpo_current, exceptions, expected):
    out = resolve(Stage.S6, "submit", Facts(pd, dpo_current, exceptions))
    assert out.next_stage == expected
    assert out.config_status == ConfigStatus.IN_REVIEW


def test_6a_goes_to_6b_only_with_exceptions():
    assert resolve(Stage.S6A, "approve", Facts(has_undecided_exceptions=True)).next_stage == (
        Stage.S6B
    )
    assert resolve(Stage.S6A, "approve", Facts()).next_stage == Stage.S7


def test_idea_approval_moves_ticket_in_review_and_reject_closes():
    assert resolve(Stage.S2, "approve", Facts()).ticket_status == TicketStatus.IN_REVIEW
    out = resolve(Stage.S2, "reject", Facts())
    assert out.ticket_status == TicketStatus.REJECTED and out.next_stage is None


def test_returns():
    assert resolve(Stage.S2, "return", Facts()).next_stage == Stage.S1
    out = resolve(Stage.S7, "return", Facts())
    assert out.next_stage == Stage.S6 and out.config_status == ConfigStatus.DRAFT
    out = resolve(Stage.S11, "return", Facts(), return_to=Stage.S9)
    assert out.next_stage == Stage.S9 and out.supersede_staged_commit
    with pytest.raises(TransitionError):
        resolve(Stage.S11, "return", Facts(), return_to=Stage.S3)
    with pytest.raises(TransitionError):
        resolve(Stage.S8, "return", Facts())
    with pytest.raises(TransitionError):
        resolve(Stage.S7, "reject", Facts())
    with pytest.raises(TransitionError):
        resolve(Stage.S7, "submit", Facts())


def test_actions_for():
    assert actions_for(Stage.S2) == ["approve", "return", "reject"]
    assert actions_for(Stage.S10A) == ["approve", "return"]
    assert actions_for(Stage.S12) == ["complete", "rerun_sanity"]


# ----- policy ----------------------------------------------------------------


def ticket(stage, **kw):
    base = {
        "status": TicketStatus.IN_REVIEW,
        "current_stage": stage,
        "owner_id": OWNER,
        "raised_by": OWNER,
        "developer_id": DEV,
        "submitted_by": DEV,
    }
    base.update(kw)
    return TicketFacts(**base)


def actor(uid, *roles):
    return ActorFacts(uid, frozenset(roles))


def test_owner_only_stages():
    assert can_act(actor(OWNER, "idea_owner"), ticket(Stage.S3), Stage.S3).allowed
    d = can_act(actor(ALICE, "idea_owner"), ticket(Stage.S3), Stage.S3)
    assert d.code == "not_owner"


def test_developer_only_stages():
    assert can_act(actor(DEV, "developer"), ticket(Stage.S6), Stage.S6).allowed
    assert can_act(actor(ALICE, "developer"), ticket(Stage.S6), Stage.S6).code == "not_assigned"


def test_role_and_stage_required():
    assert can_act(actor(ALICE), ticket(Stage.S7), Stage.S7).code == "missing_role"
    assert can_act(actor(ALICE, "dpo"), ticket(Stage.S7), Stage.S6A).code == "stale_stage"


def test_separation_of_duties():
    # owner also holds the approver role: still refused
    t = ticket(Stage.S2, developer_id=None, submitted_by=None)
    assert can_act(actor(OWNER, "idea_approver"), t, Stage.S2).code == "sod_violation"
    assert can_act(actor(DEV, "senior_architect"), ticket(Stage.S7), Stage.S7).code == (
        "sod_violation"
    )
    t = ticket(Stage.S10, commit_recorded_by=ALICE)
    assert can_act(actor(ALICE, "quality_owner"), t, Stage.S10).code == "sod_violation"
    assert can_act(actor(ADMIN, "admin", "tech_lead"), ticket(Stage.S11), Stage.S11).code == (
        "sod_admin"
    )
    assert can_act(actor(BOB, "tech_lead"), ticket(Stage.S11), Stage.S11).allowed


def test_assignment_limits_role_holders():
    t = ticket(Stage.S6A, assignments={"dpo": ALICE})
    assert can_act(actor(ALICE, "dpo"), t, Stage.S6A).allowed
    assert can_act(actor(BOB, "dpo"), t, Stage.S6A).code == "not_assigned"


def test_closed_ticket_and_strict_provisioning():
    t = ticket(Stage.S8, status=TicketStatus.REJECTED)
    assert can_act(actor(BOB, "platform_engineer"), t, Stage.S8).code == "ticket_closed"
    t = ticket(Stage.S8)
    assert can_act(actor(DEV, "platform_engineer"), t, Stage.S8).allowed
    d = can_act(actor(DEV, "platform_engineer"), t, Stage.S8, sod_strict_provisioning=True)
    assert d.code == "sod_violation"


def test_live_agent_is_open_only_while_a_new_version_runs():
    idle = ticket(None, status=TicketStatus.LIVE)
    assert can_act(actor(DEV, "developer"), idle, Stage.S6).code == "ticket_closed"
    changing = ticket(Stage.S6, status=TicketStatus.LIVE)
    assert can_act(actor(DEV, "developer"), changing, Stage.S6).allowed


# ----- role rules ------------------------------------------------------------


def test_role_rules():
    admins = frozenset({"admin"})
    role_rules.check_grant(ADMIN, admins, ALICE, "dpo", frozenset())
    with pytest.raises(role_rules.RoleRuleError, match="own roles"):
        role_rules.check_grant(ADMIN, admins, ADMIN, "dpo", frozenset())
    with pytest.raises(role_rules.RoleRuleError, match="only an Admin"):
        role_rules.check_grant(ALICE, frozenset({"dpo"}), BOB, "dpo", frozenset())
    with pytest.raises(role_rules.RoleRuleError, match="approves tickets"):
        role_rules.check_grant(ADMIN, admins, ALICE, "admin", frozenset({"tech_lead"}))
    with pytest.raises(role_rules.RoleRuleError, match="approves tickets"):
        role_rules.check_grant(ADMIN, admins, ALICE, "dpo", frozenset({"admin"}))
    assert role_rules.needs_second_signoff("tech_lead")
    assert not role_rules.needs_second_signoff("developer")
    grant = role_rules.PendingGrant(ALICE, "tech_lead", ADMIN)
    with pytest.raises(role_rules.RoleRuleError, match="granted"):
        role_rules.check_signoff(ADMIN, admins, grant)
    with pytest.raises(role_rules.RoleRuleError, match="own role"):
        role_rules.check_signoff(ALICE, frozenset({"ai_governance"}), grant)
    role_rules.check_signoff(BOB, frozenset({"ai_governance"}), grant)


# ----- residency -------------------------------------------------------------


def test_residency_policy():
    sg = [residency.ModelChoice("gemini-3.5-flash-sg", "asia-southeast1")]
    glob = [residency.ModelChoice("gemini-3.5-flash", "global")]
    strict = residency.DEFAULT_POLICY
    assert residency.check_models(RiskTier.TIER_2, sg, strict)  # refused under the doc rule
    dev = {
        "onshore_only": True,
        "allowed_regions": {
            t: ["asia-southeast2", "asia-southeast1"] for t in ("tier_0", "tier_1", "tier_2")
        },
    }
    assert residency.check_models(RiskTier.TIER_2, sg, dev) == []
    errors = residency.check_models(RiskTier.TIER_2, glob, dev)
    assert len(errors) == 1 and "global" in errors[0]
    relaxed = {"onshore_only": False, "allowed_regions": {"tier_2": ["asia-southeast2"]}}
    assert residency.check_models(RiskTier.TIER_1, glob, relaxed) == []
    assert residency.check_models(RiskTier.TIER_2, glob, relaxed)


# ----- gate checks -----------------------------------------------------------

SHA = "a" * 40
INPUT = gate_checks.GateInput(
    environment="staging",
    source_repo="AIP/aix-agent-financial-advisor",
    image_digest="sha256:1",
    service_account_email="sa-ofin@p.iam.gserviceaccount.com",
    iam_roles=["roles/b", "roles/a"],
    litellm_key_secret_name="projects/p/secrets/ofin-dev-key/versions/latest",
)
RECORD = gate_checks.GateRecord(
    ticket_found=True,
    expected_commit=SHA,
    env_recorded=True,
    service_account_email="SA-OFIN@p.iam.gserviceaccount.com",
    iam_roles=["roles/a", "roles/b"],
    litellm_key_secret_name="ofin-dev-key",
    build_found=True,
    build_repo="AIP/aix-agent-financial-advisor",
    build_commit=SHA,
    env_confirmed=True,
)


def test_gate_allows_matching_record():
    d = gate_checks.evaluate_gate(INPUT, RECORD)
    assert d.allowed, [c for c in d.checks if not c.passed]


def _failures(**changes):
    from dataclasses import replace

    rec = replace(RECORD, **changes)
    return {c.name: c for c in gate_checks.evaluate_gate(INPUT, rec).failures}


def test_gate_lists_each_difference():
    assert set(_failures(build_commit="b" * 40)) == {"commit_matches"}
    f = _failures(iam_roles=["roles/a", "roles/c"])
    assert "not on record: roles/b" in f["iam_roles_match"].message
    assert "missing: roles/c" in f["iam_roles_match"].message
    assert set(_failures(service_account_email="other@x")) == {"identity_matches"}
    assert set(_failures(litellm_key_secret_name="other")) == {"key_secret_matches"}
    assert set(_failures(state_error="no approved commit")) == {"ticket_state"}
    assert set(_failures(build_found=False)) == {"image_reported"}
    assert set(_failures(env_recorded=False)) == {"environment_recorded"}
    assert set(_failures(env_confirmed=False)) == {"environment_confirmed"}


def test_gate_unknown_repo():
    d = gate_checks.evaluate_gate(INPUT, gate_checks.GateRecord(ticket_found=False))
    assert not d.allowed and [c.name for c in d.checks] == ["repository_registered"]


def test_normalise_secret():
    assert gate_checks.normalise_secret("projects/x/secrets/k/versions/3") == "k"
    assert gate_checks.normalise_secret("k") == "k"
