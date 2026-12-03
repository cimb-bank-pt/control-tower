"""Ticket workflow: stage actions (section 3) and release events.

Every action runs in one transaction: lock the ticket row, check the policy,
apply the stage rules, move the stage, write approvals and notifications.
The audit trigger records every row change.
"""

import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.enums import (
    ApprovalDecision,
    ChangeType,
    ConfigStatus,
    DeciderType,
    Environment,
    ExceptionStatus,
    NotificationEvent,
    ReleaseState,
    RiskTier,
    Stage,
    StagedCommitStatus,
    TicketStatus,
)
from app.domain import transitions
from app.domain.policy import ActorFacts, Decision, TicketFacts, can_act
from app.domain.release_states import UNFINISHED
from app.domain.stages import APPROVAL_STAGES, STAGE_LABELS, STAGE_ROLE, RoleCode
from app.models import (
    AgentConfig,
    Approval,
    Assignment,
    ConfigEnvironment,
    EvalRun,
    PrivilegeException,
    Release,
    StagedCommit,
    Ticket,
)
from app.services import build_svc, cloud_run, env_svc, risk_svc
from app.services.common import (
    ServiceError,
    active_assignments,
    get_setting,
    not_found,
    notify,
    notify_stage_assigned,
    now,
    role_id,
    ticket_ref,
    user_roles,
    users_with_role,
)

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
OPEN_STATUSES = (ConfigStatus.DRAFT, ConfigStatus.IN_REVIEW, ConfigStatus.STAGED)


@dataclass
class ActionIn:
    stage: Stage
    action: str
    expected_stage: Stage
    reason: str | None = None
    return_to: Stage | None = None
    data: dict = field(default_factory=dict)


# ----- loading ---------------------------------------------------------------


def load_ticket(db: Session, ticket_id: uuid.UUID, lock: bool = False) -> Ticket:
    stmt = select(Ticket).where(Ticket.ticket_id == ticket_id)
    if lock:
        stmt = stmt.with_for_update()
    ticket = db.scalar(stmt)
    if ticket is None:
        raise not_found("ticket")
    return ticket


def open_config(db: Session, ticket: Ticket) -> AgentConfig | None:
    return db.scalar(
        select(AgentConfig).where(
            AgentConfig.ticket_id == ticket.ticket_id, AgentConfig.status.in_(OPEN_STATUSES)
        )
    )


def latest_config(db: Session, ticket: Ticket) -> AgentConfig | None:
    return db.scalar(
        select(AgentConfig)
        .where(AgentConfig.ticket_id == ticket.ticket_id)
        .order_by(AgentConfig.version_number.desc())
        .limit(1)
    )


def configs_newest_first(db: Session, ticket: Ticket) -> list[AgentConfig]:
    return list(
        db.scalars(
            select(AgentConfig)
            .where(AgentConfig.ticket_id == ticket.ticket_id)
            .order_by(AgentConfig.version_number.desc())
        )
    )


def can_start_version(db: Session, user_id: uuid.UUID, ticket: Ticket) -> bool:
    """The live agent's owner or developer may open a new version when none is open."""
    if ticket.status != TicketStatus.LIVE or ticket.current_stage is not None:
        return False
    dev = active_assignments(db, ticket.ticket_id).get(RoleCode.DEVELOPER.value)
    return user_id in (ticket.owner_id, dev.user_id if dev else None)


def current_commit(db: Session, config: AgentConfig) -> StagedCommit | None:
    return db.scalar(
        select(StagedCommit).where(
            StagedCommit.config_id == config.config_id,
            StagedCommit.status.in_((StagedCommitStatus.STAGED, StagedCommitStatus.APPROVED)),
        )
    )


def ticket_facts(db: Session, ticket: Ticket, config: AgentConfig | None) -> TicketFacts:
    assignments = active_assignments(db, ticket.ticket_id)
    dev = assignments.get(RoleCode.DEVELOPER.value)
    commit = current_commit(db, config) if config else None
    return TicketFacts(
        status=ticket.status,
        current_stage=ticket.current_stage,
        owner_id=ticket.owner_id,
        raised_by=ticket.raised_by,
        developer_id=dev.user_id if dev else None,
        submitted_by=config.submitted_by if config else None,
        commit_recorded_by=commit.recorded_by if commit else None,
        assignments={role: a.user_id for role, a in assignments.items()},
    )


def decide(db: Session, user_id: uuid.UUID, ticket: Ticket, stage: Stage) -> Decision:
    actor = ActorFacts(user_id, user_roles(db, user_id))
    facts = ticket_facts(db, ticket, open_config(db, ticket))
    return can_act(actor, facts, stage, bool(get_setting(db, "sod_strict_provisioning")))


def require_can_act(db: Session, user_id: uuid.UUID, ticket: Ticket, stage: Stage) -> None:
    d = decide(db, user_id, ticket, stage)
    if not d.allowed:
        status = 409 if d.code in {"stale_stage", "ticket_closed"} else 403
        raise ServiceError(status, d.code, d.message)


def allowed_actions(db: Session, user_id: uuid.UUID, ticket: Ticket) -> list[dict]:
    stage = ticket.current_stage
    if stage is None or not decide(db, user_id, ticket, stage).allowed:
        return []
    return [
        {
            "stage": stage.value,
            "action": action,
            "requires_reason": action in ("return", "reject"),
            "return_targets": [s.value for s in transitions.RETURN_TARGETS.get(stage, ())]
            if action == "return"
            else [],
        }
        for action in transitions.actions_for(stage)
    ]


# ----- actions ---------------------------------------------------------------


def _decimal(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ServiceError(422, "validation", "The budget must be a number.") from exc
    if result < 0:
        raise ServiceError(422, "validation", "The budget cannot be less than zero.")
    return result


def _need_reason(body: ActionIn) -> None:
    if body.action in ("return", "reject") and not (body.reason or "").strip():
        raise ServiceError(
            422,
            "validation",
            "Give a reason.",
            [{"field": "reason", "message": "required"}],
        )


def _record_approval(
    db: Session, config: AgentConfig, user_id: uuid.UUID, body: ActionIn, subject_hash=None
) -> None:
    decision = {
        "return": ApprovalDecision.RETURNED,
        "reject": ApprovalDecision.REJECTED,
    }.get(body.action, ApprovalDecision.APPROVED)
    db.add(
        Approval(
            config_id=config.config_id,
            approver_id=user_id,
            stage=body.stage,
            decision=decision,
            reason=body.reason,
            subject_hash=subject_hash,
        )
    )


def _apply_stage_rules(
    db: Session, ticket: Ticket, config: AgentConfig, user_id: uuid.UUID, body: ActionIn
) -> dict:
    """Stage-specific checks and writes before the transition. Returns extra facts."""
    stage, action, data = body.stage, body.action, body.data or {}
    extra: dict = {}

    if stage == Stage.S1 and action == "submit":
        if not ticket.title.strip() or not ticket.description.strip():
            raise ServiceError(422, "validation", "Enter the agent name and describe the idea.")

    elif stage == Stage.S3 and action == "submit":
        assessment = risk_svc.current_assessment(db, config)
        if assessment is None:
            raise ServiceError(422, "risk_incomplete", "Answer the risk questions first.")
        risk_svc.submit(db, assessment, user_id)

    elif stage == Stage.S4 and action == "finalise":
        assessment = risk_svc.current_assessment(db, config)
        if assessment is None:
            raise ServiceError(
                409, "risk_not_submitted", "The risk questions are not answered yet."
            )
        try:
            final = RiskTier(data.get("final_tier") or assessment.computed_tier)
        except ValueError as exc:
            raise ServiceError(422, "validation", "Choose Low, Medium or High risk.") from exc
        risk_svc.finalise(db, assessment, user_id, final, data.get("override_reason"))
        ticket.risk_tier = final

    elif stage == Stage.S5 and action == "assign_developer":
        try:
            dev_id = uuid.UUID(str(data.get("user_id")))
        except ValueError as exc:
            raise ServiceError(422, "validation", "Choose a developer.") from exc
        if RoleCode.DEVELOPER.value not in user_roles(db, dev_id):
            raise ServiceError(422, "validation", "This person is not a developer.")
        _assign(db, ticket, RoleCode.DEVELOPER, dev_id, user_id)

    elif stage == Stage.S6 and action == "submit":
        build_svc.validate_submission(db, ticket, config)
        config.submitted_by = user_id
        config.submitted_at = now()
        extra["facts"] = transitions.Facts(
            personal_data_level=config.personal_data_level,
            dpo_review_current=build_svc.dpo_review_current(db, config),
            has_undecided_exceptions=build_svc.has_undecided_exceptions(db, config),
        )

    elif stage == Stage.S6A and action == "approve":
        extra["subject_hash"] = build_svc.dpo_subject_hash(db, config)
        extra["facts"] = transitions.Facts(
            has_undecided_exceptions=build_svc.has_undecided_exceptions(db, config)
        )

    elif stage == Stage.S6B and action == "approve":
        try:
            decisions = [build_svc.ExceptionDecision(**d) for d in data.get("decisions", [])]
        except (TypeError, ValidationError) as exc:
            raise ServiceError(
                422, "validation", "Set a review date for each special permission."
            ) from exc
        pending = {
            e.exception_id: e
            for e in db.scalars(
                select(PrivilegeException).where(
                    PrivilegeException.config_id == config.config_id,
                    PrivilegeException.decided_at.is_(None),
                )
            )
        }
        given = {d.exception_id: d for d in decisions}
        if set(given) != set(pending):
            raise ServiceError(422, "validation", "Decide on every special permission.")
        for eid, ex in pending.items():
            ex.conditions = given[eid].conditions
            ex.review_date = given[eid].review_date
            ex.decided_by = user_id
            ex.decided_at = now()
            ex.status = ExceptionStatus.ACTIVE

    elif stage == Stage.S7 and action == "approve":
        # A new version of a live agent keeps its repository (doc 3.4: "approves only").
        repo = (data.get("source_repo") or ticket.source_repo or "").strip()
        if not repo:
            raise ServiceError(
                422,
                "validation",
                "Enter the code repository.",
                [{"field": "source_repo", "message": "required"}],
            )
        clash = db.scalar(
            select(Ticket.ticket_id).where(
                Ticket.source_repo == repo, Ticket.ticket_id != ticket.ticket_id
            )
        )
        if clash:
            raise ServiceError(409, "conflict", "Another agent already uses this code repository.")
        ticket.source_repo = repo
        dev = active_assignments(db, ticket.ticket_id).get(RoleCode.DEVELOPER.value)
        if dev and data.get("grant_access", True) and dev.access_granted_at is None:
            dev.access_granted_at = now()

    elif stage == Stage.S8 and action == "complete":
        env_row = db.get(ConfigEnvironment, (config.config_id, Environment.STAGING))
        if env_row is None:
            raise ServiceError(422, "validation", "Fill in and save the testing setup first.")
        env_row.confirmed_at, env_row.confirmed_by = now(), user_id

    elif stage == Stage.S9 and action == "record_commit":
        commit_id = (data.get("commit_id") or "").strip().lower()
        if not COMMIT_RE.match(commit_id):
            raise ServiceError(
                422,
                "validation",
                "Enter the full Git commit ID (40 characters).",
                [{"field": "commit_id", "message": "Use the full 40-character commit ID."}],
            )
        previous = current_commit(db, config)
        if previous is not None and previous.commit_id == commit_id:
            raise ServiceError(
                409,
                "same_commit",
                "This version is already sent. To test other code, send a different commit ID.",
            )
        if _failed_eval(db, config, commit_id):
            raise ServiceError(
                409,
                "commit_failed_eval",
                "This version failed the quality check. Fix the code and send a new commit ID.",
            )
        if previous is not None:
            previous.status = StagedCommitStatus.SUPERSEDED
        for release in _unfinished_releases(db, config, Environment.STAGING):
            release.state, release.state_changed_at = ReleaseState.SUPERSEDED, now()
        db.flush()
        db.add(
            StagedCommit(
                config_id=config.config_id,
                recorded_by=user_id,
                commit_id=commit_id,
                status=StagedCommitStatus.STAGED,
            )
        )
        if config.status == ConfigStatus.STAGED:
            config.status = ConfigStatus.IN_REVIEW

    elif stage == Stage.S9 and action == "return":
        # Back to the testing setup: the Platform Engineer must complete stage 8 again.
        env_row = db.get(ConfigEnvironment, (config.config_id, Environment.STAGING))
        if env_row is not None:
            env_row.confirmed_at, env_row.confirmed_by = None, None
        for release in _unfinished_releases(db, config, Environment.STAGING):
            release.state, release.state_changed_at = ReleaseState.SUPERSEDED, now()

    elif stage == Stage.S11 and action == "approve":
        commit = current_commit(db, config)
        if commit is None or commit.status != StagedCommitStatus.STAGED:
            raise ServiceError(
                409, "no_staged_commit", "There is no tested version to approve yet."
            )
        if config.status != ConfigStatus.STAGED:
            raise ServiceError(409, "not_staged", "This version is not deployed to testing yet.")
        commit.status = StagedCommitStatus.APPROVED
        commit.approved_by = user_id
        commit.approved_for_production_at = now()
        config.approved_commit_id = commit.commit_id
        defaults = get_setting(db, "default_budgets") or {}
        config.production_budget = _decimal(data.get("production_budget")) or _decimal(
            defaults.get("production")
        )

    elif stage == Stage.S12 and action == "complete":
        env_row = db.get(ConfigEnvironment, (config.config_id, Environment.PRODUCTION))
        if env_row is None:
            raise ServiceError(422, "validation", "Fill in and save the production setup first.")
        if not ticket.agent_identifier:
            raise ServiceError(422, "validation", "Enter the production agent name first.")
        env_row.confirmed_at, env_row.confirmed_by = now(), user_id

    elif stage == Stage.S12 and action == "rerun_sanity":
        failed = db.scalar(
            select(Release).where(
                Release.config_id == config.config_id,
                Release.environment == Environment.PRODUCTION,
                Release.state == ReleaseState.SANITY_FAILED,
            )
        )
        if failed is None:
            raise ServiceError(
                409, "not_failed", "No production release is waiting for a re-check."
            )
        extra["start_sanity"] = str(failed.release_id)

    return extra


def _assign(
    db: Session, ticket: Ticket, role: RoleCode, user_id: uuid.UUID, by: uuid.UUID
) -> Assignment:
    current = active_assignments(db, ticket.ticket_id).get(role.value)
    if current is not None:
        if current.user_id == user_id:
            return current
        current.unassigned_at = now()
        db.flush()
    row = Assignment(
        ticket_id=ticket.ticket_id, role_id=role_id(db, role), user_id=user_id, assigned_by=by
    )
    db.add(row)
    db.flush()
    return row


def set_assignment(
    db: Session, admin_id: uuid.UUID, ticket: Ticket, role: str, user_id: uuid.UUID | None
) -> None:
    if RoleCode.ADMIN.value not in user_roles(db, admin_id):
        raise ServiceError(403, "forbidden", "Only an Admin can choose people for steps.")
    try:
        role_code = RoleCode(role)
    except ValueError as exc:
        raise ServiceError(422, "validation", f"unknown role {role}") from exc
    if user_id is None:
        current = active_assignments(db, ticket.ticket_id).get(role_code.value)
        if current:
            current.unassigned_at = now()
        return
    if role_code.value not in user_roles(db, user_id):
        raise ServiceError(422, "validation", "This person does not have this role.")
    _assign(db, ticket, role_code, user_id, admin_id)


def perform(db: Session, user_id: uuid.UUID, ticket_id: uuid.UUID, body: ActionIn) -> Ticket:
    ticket = load_ticket(db, ticket_id, lock=True)
    if ticket.current_stage != body.expected_stage or body.stage != ticket.current_stage:
        raise ServiceError(
            409, "stale_stage", "This agent has moved to another step. Reload the page."
        )
    require_can_act(db, user_id, ticket, body.stage)
    _need_reason(body)
    if body.action not in transitions.actions_for(body.stage):
        raise ServiceError(422, "invalid_action", "You cannot do that at this step.")

    config = open_config(db, ticket)
    if config is None:
        raise ServiceError(409, "no_open_version", "This agent has no open version to change.")

    extra = _apply_stage_rules(db, ticket, config, user_id, body)
    try:
        outcome = transitions.resolve(
            body.stage, body.action, extra.get("facts", transitions.Facts()), body.return_to
        )
    except transitions.TransitionError as exc:
        raise ServiceError(422, "invalid_action", str(exc)) from exc

    if body.stage in APPROVAL_STAGES:
        _record_approval(db, config, user_id, body, extra.get("subject_hash"))

    if outcome.supersede_staged_commit:
        commit = current_commit(db, config)
        if commit is not None:
            commit.status = StagedCommitStatus.SUPERSEDED
    if outcome.config_status is not None:
        config.status = outcome.config_status
    if outcome.ticket_status is not None:
        ticket.status = outcome.ticket_status

    moved = outcome.next_stage != body.stage
    ticket.current_stage = outcome.next_stage
    db.flush()

    dev = active_assignments(db, ticket.ticket_id).get(RoleCode.DEVELOPER.value)
    people = [ticket.owner_id, dev.user_id if dev else None]
    label = STAGE_LABELS[body.stage]
    if body.action == "return":
        notify(
            db,
            NotificationEvent.TICKET_RETURNED,
            ticket,
            people,
            f"{ticket_ref(ticket)} was returned at stage {body.stage.value} ({label}) to "
            f"stage {outcome.next_stage.value}: {body.reason}",
        )
    elif body.action == "reject":
        notify(
            db,
            NotificationEvent.TICKET_REJECTED,
            ticket,
            people,
            f"{ticket_ref(ticket)} was rejected at stage {body.stage.value}: {body.reason}",
        )
    elif body.stage in APPROVAL_STAGES:
        notify(
            db,
            NotificationEvent.TICKET_APPROVED,
            ticket,
            people,
            f"{ticket_ref(ticket)} was approved at stage {body.stage.value} ({label}).",
        )
    if moved:
        notify_stage_assigned(db, ticket)

    db.flush()
    if extra.get("start_sanity") and not cloud_run.start_job("sanity", extra["start_sanity"]):
        raise ServiceError(503, "no_job_starter", "Control Tower cannot start the sanity job here.")
    return ticket


# ----- new version of a live agent (doc 3.4) ------------------------------------


def start_version(db: Session, user_id: uuid.UUID, ticket_id: uuid.UUID, reason: str) -> Ticket:
    """Open a new config version on a live agent. It starts at stage 6; the live
    version keeps serving until the new one goes live."""
    ticket = load_ticket(db, ticket_id, lock=True)
    if ticket.status != TicketStatus.LIVE or ticket.production_config_id is None:
        raise ServiceError(409, "not_live", "Only a live agent can get a new version.")
    if ticket.current_stage is not None or open_config(db, ticket) is not None:
        raise ServiceError(409, "version_open", "This agent already has a version in progress.")
    if not can_start_version(db, user_id, ticket):
        raise ServiceError(
            403, "forbidden", "Only this agent's owner or developer can start a new version."
        )
    if not (reason or "").strip():
        raise ServiceError(
            422,
            "validation",
            "Say why the agent changes.",
            [{"field": "reason", "message": "This is required."}],
        )
    live = db.get(AgentConfig, ticket.production_config_id)
    version = AgentConfig(
        ticket_id=ticket.ticket_id,
        based_on_config_id=live.config_id,
        requested_by=user_id,
        version_number=latest_config(db, ticket).version_number + 1,
        change_type=ChangeType.CHANGE,
        status=ConfigStatus.DRAFT,
        change_reason=reason.strip(),
    )
    db.add(version)
    db.flush()
    build_svc.copy_build(db, live, version)
    env_svc.copy_records(db, live, version)
    ticket.current_stage = Stage.S6
    db.flush()
    notify_stage_assigned(db, ticket)
    return ticket


# ----- release events (release_svc) ----------------------------------------------


def _failed_eval(db: Session, config: AgentConfig, commit_id: str) -> bool:
    return (
        db.scalar(
            select(Release.release_id).where(
                Release.config_id == config.config_id,
                Release.environment == Environment.STAGING,
                Release.commit_id == commit_id,
                Release.state == ReleaseState.EVAL_FAILED,
            )
        )
        is not None
    )


def _unfinished_releases(db: Session, config: AgentConfig, env: Environment) -> list[Release]:
    return list(
        db.scalars(
            select(Release).where(
                Release.config_id == config.config_id,
                Release.environment == env,
                Release.state.in_(UNFINISHED),
            )
        )
    )


def _people(db: Session, ticket: Ticket, *roles: RoleCode) -> list:
    dev = active_assignments(db, ticket.ticket_id).get(RoleCode.DEVELOPER.value)
    out = [dev.user_id if dev else None]
    for role in roles:
        out += users_with_role(db, role)
    return out


def after_eval(db: Session, release: Release, run: EvalRun | None, reason: str) -> None:
    """Apply an eval decision (or a skipped eval: run is None) to the ticket."""
    config = db.get(AgentConfig, release.config_id)
    ticket = load_ticket(db, config.ticket_id, lock=True)
    commit = current_commit(db, config)
    ref = ticket_ref(ticket)
    state = release.state

    if release.environment == Environment.PRODUCTION:
        if state == ReleaseState.AWAITING_SANITY:
            return
        event = (
            NotificationEvent.EVAL_FAILED
            if state == ReleaseState.EVAL_FAILED
            else (NotificationEvent.EVAL_ERROR)
        )
        notify(
            db,
            event,
            ticket,
            _people(db, ticket, RoleCode.PLATFORM_ENGINEER),
            f"{ref}: the production quality check did not pass ({reason}). "
            "Users stay on the current version. Run the check again or send the ticket back.",
        )
        return

    this_commit = (
        ticket.current_stage == Stage.S9
        and commit is not None
        and commit.status == StagedCommitStatus.STAGED
        and commit.commit_id == release.commit_id
    )
    if not this_commit:
        return
    if state == ReleaseState.COMPLETED:
        commit.staging_image_digest = release.image_digest
        config.status = ConfigStatus.STAGED
        ticket.staging_config_id = config.config_id
        ticket.current_stage = Stage.S10
        _system_approval(db, config, run, ApprovalDecision.APPROVED, reason)
        db.flush()
        notify_stage_assigned(db, ticket)
    elif state == ReleaseState.EVAL_FAILED:
        commit.status = StagedCommitStatus.SUPERSEDED
        _system_approval(db, config, run, ApprovalDecision.RETURNED, reason)
        notify(
            db,
            NotificationEvent.EVAL_FAILED,
            ticket,
            [*_people(db, ticket), ticket.owner_id],
            f"{ref} failed the quality check in testing ({reason}). "
            "Fix the code and send a new commit ID at step 9.",
        )
    else:
        notify(
            db,
            NotificationEvent.EVAL_ERROR,
            ticket,
            _people(db, ticket, RoleCode.PLATFORM_ENGINEER),
            f"{ref}: the quality check could not run ({reason}). Run it again.",
        )
    db.flush()


def _system_approval(
    db: Session, config: AgentConfig, run: EvalRun | None, decision: ApprovalDecision, reason: str
) -> None:
    db.add(
        Approval(
            config_id=config.config_id,
            eval_run_id=run.eval_run_id if run else None,
            stage=Stage.S9,
            decision=decision,
            decided_by_type=DeciderType.SYSTEM,
            reason=reason,
        )
    )


def after_sanity(db: Session, release: Release, failed: list[str]) -> None:
    if not failed:
        return
    config = db.get(AgentConfig, release.config_id)
    ticket = load_ticket(db, config.ticket_id)
    notify(
        db,
        NotificationEvent.SANITY_CHECK_FAILED,
        ticket,
        users_with_role(db, STAGE_ROLE[Stage.S12]),
        f"{ticket_ref(ticket)}: the sanity check failed ({', '.join(failed)}). Users stay on "
        "the current version. Fix the failing checks and run the check again.",
    )


def after_switch(db: Session, release: Release) -> None:
    config = db.get(AgentConfig, release.config_id)
    ticket = load_ticket(db, config.ticket_id, lock=True)
    _go_live(db, ticket, config)


def _go_live(db: Session, ticket: Ticket, config: AgentConfig) -> None:
    previous = ticket.production_config_id
    if previous and previous != config.config_id:
        old = db.get(AgentConfig, previous)
        if old is not None:
            old.status = ConfigStatus.SUPERSEDED
            old.superseded_at = now()
    config.status = ConfigStatus.LIVE
    config.approved_at = now()
    ticket.production_config_id = config.config_id
    ticket.status = TicketStatus.LIVE
    ticket.current_stage = None
    db.flush()
    dev = active_assignments(db, ticket.ticket_id).get(RoleCode.DEVELOPER.value)
    notify(
        db,
        NotificationEvent.TICKET_APPROVED,
        ticket,
        [ticket.owner_id, dev.user_id if dev else None],
        f"{ticket_ref(ticket)} passed the quality and sanity checks and is live.",
    )
