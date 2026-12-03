"""Ticket creation, stage-1 edits, lists and the full ticket view."""

import uuid

from pydantic import BaseModel, Field
from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from app.db.enums import ChangeType, ConfigStatus, Environment, Stage, TicketStatus
from app.domain.stages import (
    CONDITIONAL_STAGES,
    JOURNEY,
    ROLE_LABELS,
    STAGE_LABELS,
    STAGE_ROLE,
    RoleCode,
)
from app.models import (
    AgentConfig,
    Approval,
    Assignment,
    AuditLog,
    BuildReport,
    BusinessUnit,
    CommitCheck,
    ConfigCalledAgent,
    ConfigDataSource,
    ConfigEnvironment,
    ConfigTool,
    EvalRun,
    EvalScore,
    GateRequest,
    PrivilegeException,
    Release,
    RiskAnswer,
    SanityCheck,
    StagedCommit,
    Ticket,
    User,
)
from app.services import build_svc, env_svc, risk_svc, workflow
from app.services.common import (
    ServiceError,
    active_assignments,
    get_setting,
    user_roles,
)


class TicketIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(default="", max_length=10000)
    business_unit_id: uuid.UUID


class TicketPatch(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=10000)
    business_unit_id: uuid.UUID | None = None


def create(db: Session, user_id: uuid.UUID, body: TicketIn) -> Ticket:
    if RoleCode.IDEA_OWNER.value not in user_roles(db, user_id):
        raise ServiceError(403, "missing_role", "Only an Idea Owner can start a new agent.")
    if db.get(BusinessUnit, body.business_unit_id) is None:
        raise ServiceError(422, "validation", "Choose a business unit from the list.")
    ticket = Ticket(
        owner_id=user_id,
        raised_by=user_id,
        business_unit_id=body.business_unit_id,
        title=body.title.strip(),
        description=body.description.strip(),
        status=TicketStatus.IDEA,
        current_stage=Stage.S1,
    )
    db.add(ticket)
    db.flush()
    db.add(
        AgentConfig(
            ticket_id=ticket.ticket_id,
            version_number=1,
            change_type=ChangeType.ONBOARDING,
            status=ConfigStatus.DRAFT,
            requested_by=user_id,
        )
    )
    db.flush()
    db.refresh(ticket)
    return ticket


def patch(db: Session, user_id: uuid.UUID, ticket_id: uuid.UUID, body: TicketPatch) -> Ticket:
    ticket = workflow.load_ticket(db, ticket_id, lock=True)
    workflow.require_can_act(db, user_id, ticket, Stage.S1)
    if body.title is not None:
        ticket.title = body.title.strip()
    if body.description is not None:
        ticket.description = body.description.strip()
    if body.business_unit_id is not None:
        if db.get(BusinessUnit, body.business_unit_id) is None:
            raise ServiceError(422, "validation", "Choose a business unit from the list.")
        ticket.business_unit_id = body.business_unit_id
    db.flush()
    return ticket


def _user_brief(db: Session, user_id: uuid.UUID | None) -> dict | None:
    if user_id is None:
        return None
    u = db.get(User, user_id)
    return {"user_id": u.user_id, "display_name": u.display_name, "email": u.email} if u else None


def summary(db: Session, ticket: Ticket, viewer_id: uuid.UUID | None = None) -> dict:
    stage = ticket.current_stage
    data = {
        "ticket_id": ticket.ticket_id,
        "ticket_number": ticket.ticket_number,
        "ref": f"CT-{ticket.ticket_number}",
        "title": ticket.title,
        "status": ticket.status.value,
        "current_stage": stage.value if stage else None,
        "current_stage_label": STAGE_LABELS.get(stage) if stage else None,
        "waiting_for_role": STAGE_ROLE[stage].value if stage else None,
        "risk_tier": ticket.risk_tier.value if ticket.risk_tier else None,
        "owner": _user_brief(db, ticket.owner_id),
        "created_at": ticket.created_at,
    }
    if viewer_id is not None:
        data["can_act"] = bool(workflow.allowed_actions(db, viewer_id, ticket))
    return data


def list_tickets(db: Session, viewer_id: uuid.UUID, scope: str) -> list[dict]:
    stmt = select(Ticket).order_by(Ticket.ticket_number.desc())
    if scope == "mine":
        assigned = exists().where(
            Assignment.ticket_id == Ticket.ticket_id,
            Assignment.user_id == viewer_id,
            Assignment.unassigned_at.is_(None),
        )
        stmt = stmt.where(or_(Ticket.owner_id == viewer_id, assigned))
    tickets = db.scalars(stmt).all()
    rows = [summary(db, t, viewer_id) for t in tickets]
    if scope == "actionable":
        rows = [r for r in rows if r["can_act"]]
    return rows


def stage_path(ticket: Ticket, approvals: list[Approval], conditional_needed: set[Stage]) -> list:
    """Stepper data: every journey stage with a state for the UI."""
    order = {s: i for i, s in enumerate(JOURNEY)}
    current = ticket.current_stage
    done_stages = {a.stage for a in approvals if a.decision.value == "approved"}
    out = []
    for s in JOURNEY:
        if current is None and ticket.status == TicketStatus.LIVE:
            state = "done"
        elif current is None:
            state = "skipped" if s in CONDITIONAL_STAGES and s not in done_stages else "done"
            if ticket.status == TicketStatus.REJECTED:
                state = "closed"
        elif s == current:
            state = "current"
        elif order[s] < order[current]:
            state = "done"
            if s in CONDITIONAL_STAGES and s not in done_stages:
                state = "skipped"
        else:
            state = "pending"
            if s in CONDITIONAL_STAGES and s not in conditional_needed:
                state = "conditional"
        out.append(
            {
                "stage": s.value,
                "label": STAGE_LABELS[s],
                "role": STAGE_ROLE[s].value,
                "role_label": ROLE_LABELS[STAGE_ROLE[s]],
                "conditional": s in CONDITIONAL_STAGES,
                "state": state,
            }
        )
    return out


def detail(db: Session, viewer_id: uuid.UUID, ticket_id: uuid.UUID) -> dict:
    ticket = workflow.load_ticket(db, ticket_id)
    config = workflow.open_config(db, ticket) or workflow.latest_config(db, ticket)
    live = db.get(AgentConfig, ticket.production_config_id) if ticket.production_config_id else None
    assignments = active_assignments(db, ticket.ticket_id)
    approvals = db.scalars(
        select(Approval)
        .join(AgentConfig, AgentConfig.config_id == Approval.config_id)
        .where(AgentConfig.ticket_id == ticket.ticket_id)
        .order_by(Approval.decided_at)
    ).all()
    bu = db.get(BusinessUnit, ticket.business_unit_id)

    risk = None
    # A new version keeps the agent's risk tier (doc 3.4): show the newest assessment.
    assessment = None
    for version in workflow.configs_newest_first(db, ticket):
        assessment = risk_svc.current_assessment(db, version)
        if assessment is not None:
            break
    if assessment is not None:
        answers = db.scalars(
            select(RiskAnswer).where(RiskAnswer.assessment_id == assessment.assessment_id)
        ).all()
        risk = {
            "assessment_id": assessment.assessment_id,
            "answers": {str(a.question_id): str(a.option_id) for a in answers},
            "business_score": assessment.business_score,
            "tech_score": assessment.tech_score,
            "triggers_fired": assessment.triggers_fired or [],
            "computed_tier": assessment.computed_tier.value if assessment.computed_tier else None,
            "final_tier": assessment.final_tier.value if assessment.final_tier else None,
            "override_reason": assessment.override_reason,
            "submitted_at": assessment.submitted_at,
            "finalised_at": assessment.finalised_at,
        }

    build = None
    exceptions: list = []
    environments: dict = {}
    commits: list = []
    if config is not None:
        build = {
            "purpose": config.purpose,
            "model_ids": [m.model_id for m in build_svc.chosen_models(db, config)],
            "models": [
                {
                    "model_id": m.model_id,
                    "name": m.name,
                    "region": m.region,
                    "is_onshore": m.is_onshore,
                }
                for m in build_svc.chosen_models(db, config)
            ],
            "tools": [
                {
                    "registry_entry": t.registry_entry,
                    "requested_tool_text": t.requested_tool_text,
                    "access_mode": t.access_mode.value,
                    "access_reason": t.access_reason,
                }
                for t in db.scalars(
                    select(ConfigTool).where(ConfigTool.config_id == config.config_id)
                )
            ],
            "called_ticket_ids": [
                c.called_ticket_id
                for c in db.scalars(
                    select(ConfigCalledAgent).where(ConfigCalledAgent.config_id == config.config_id)
                )
            ],
            "data_sources": [
                {"source_name": d.source_name, "access_mode": d.access_mode.value}
                for d in db.scalars(
                    select(ConfigDataSource).where(ConfigDataSource.config_id == config.config_id)
                )
            ],
            "permissions_requested": config.permissions_requested,
            "personal_data_level": config.personal_data_level.value
            if config.personal_data_level
            else None,
            "requested_budget": config.requested_budget,
            "production_budget": config.production_budget,
            "solution_doc": _doc_info(config.solution_doc_ref),
            "residency_regions": config.residency_regions or [],
        }
        exceptions = [
            {
                "exception_id": e.exception_id,
                "privilege": e.privilege,
                "justification": e.justification,
                "duration": e.duration,
                "owner": _user_brief(db, e.owner_id),
                "owner_id": e.owner_id,
                "conditions": e.conditions,
                "review_date": e.review_date,
                "status": e.status.value if e.status else None,
                "decided_by": _user_brief(db, e.decided_by),
                "decided_at": e.decided_at,
            }
            for e in db.scalars(
                select(PrivilegeException).where(PrivilegeException.ticket_id == ticket.ticket_id)
            )
        ]
        for env in db.scalars(
            select(ConfigEnvironment).where(ConfigEnvironment.config_id == config.config_id)
        ):
            environments[env.environment.value] = {
                "runtime": env.runtime.value,
                "gcp_project": env.gcp_project,
                "service_account_email": env.service_account_email,
                "iam_roles": env.iam_roles,
                "invoker_grants": env.invoker_grants,
                "litellm_key_secret_name": env.litellm_key_secret_name,
                "litellm_key_alias": env.litellm_key_alias,
                "budget": env.budget,
                "credentials_secret_name": env.credentials_secret_name,
                "guardrail_names": env.guardrail_names or [],
                "cmek_key_name": env.cmek_key_name,
                "vpc_egress_setting": env.vpc_egress_setting,
                "in_vpcsc_perimeter": env.in_vpcsc_perimeter,
                "config_repo_folder": env.config_repo_folder,
                "iam_bindings": env.iam_bindings,
                "recorded_by": _user_brief(db, env.recorded_by),
                "recorded_at": env.recorded_at,
                "confirmed_by": _user_brief(db, env.confirmed_by),
                "confirmed_at": env.confirmed_at,
            }
        commits = [
            {
                "commit_id": c.commit_id,
                "status": c.status.value,
                "recorded_by": _user_brief(db, c.recorded_by),
                "recorded_at": c.recorded_at,
                "approved_by": _user_brief(db, c.approved_by),
                "approved_for_production_at": c.approved_for_production_at,
            }
            for c in db.scalars(
                select(StagedCommit)
                .where(StagedCommit.config_id == config.config_id)
                .order_by(StagedCommit.recorded_at.desc())
            )
        ]

    gates = [
        {
            "request_id": g.request_id,
            "environment": g.environment.value,
            "decision": g.decision.value,
            "reason": g.reason,
            "checks": (g.mismatch_details or {}).get("checks", []),
            "image_digest": g.image_digest or (g.request_payload or {}).get("image_digest"),
            "pipeline_name": g.pipeline_name,
            "requested_by_sa": g.requested_by_sa,
            "requested_at": g.requested_at,
            "deploy_result": g.deploy_result.value if g.deploy_result else None,
            "deploy_url": g.deploy_url,
        }
        for g in db.scalars(
            select(GateRequest)
            .join(AgentConfig, AgentConfig.config_id == GateRequest.config_id)
            .where(AgentConfig.ticket_id == ticket.ticket_id)
            .order_by(GateRequest.requested_at.desc())
        )
    ]
    proposals = {}
    if config is not None:
        for env_name in Environment:
            proposal = env_svc.pending_proposal(db, config, env_name)
            if proposal is not None:
                proposals[env_name.value] = {
                    "proposal_id": proposal.proposal_id,
                    "record": proposal.record,
                    "terraform": proposal.terraform,
                    "proposed_at": proposal.proposed_at,
                }
    sanity_rows = [
        {
            "check_name": s.check_name,
            "passed": s.passed,
            "result": s.result,
            "detail": s.detail,
            "run_at": s.run_at,
        }
        for s in db.scalars(
            select(SanityCheck)
            .join(AgentConfig, AgentConfig.config_id == SanityCheck.config_id)
            .where(AgentConfig.ticket_id == ticket.ticket_id)
            .order_by(SanityCheck.run_at.desc())
        )
    ]

    needed: set[Stage] = set()
    if config is not None:
        if config.personal_data_level and config.personal_data_level.value != "none":
            needed.add(Stage.S6A)
        if any(e["decided_at"] is None for e in exceptions) or any(e["status"] for e in exceptions):
            needed.add(Stage.S6B)

    stage = ticket.current_stage
    editable = {"idea": False, "risk": False, "build": False, "staging": False, "production": False}
    if stage is not None and workflow.decide(db, viewer_id, ticket, stage).allowed:
        editable = {
            "idea": stage == Stage.S1,
            "risk": stage == Stage.S3,
            "build": stage == Stage.S6,
            "staging": stage == Stage.S8,
            "production": stage == Stage.S12,
        }

    return {
        **summary(db, ticket),
        "description": ticket.description,
        "business_unit": {
            "business_unit_id": bu.business_unit_id,
            "name": bu.name,
            "is_sharia": bu.is_sharia,
        }
        if bu
        else None,
        "raised_by": _user_brief(db, ticket.raised_by),
        "source_repo": ticket.source_repo,
        "agent_identifier": ticket.agent_identifier,
        "agent_registry_entry": ticket.agent_registry_entry,
        "config": {
            "config_id": config.config_id,
            "version_number": config.version_number,
            "status": config.status.value,
            "change_type": config.change_type.value,
            "submitted_by": _user_brief(db, config.submitted_by),
            "submitted_at": config.submitted_at,
            "approved_commit_id": config.approved_commit_id,
            "change_reason": config.change_reason,
        }
        if config
        else None,
        "live_version_number": live.version_number if live else None,
        "can_start_version": workflow.can_start_version(db, viewer_id, ticket),
        "assignments": {
            role: {
                **(_user_brief(db, a.user_id) or {}),
                "assigned_at": a.assigned_at,
                "access_granted_at": a.access_granted_at,
            }
            for role, a in assignments.items()
        },
        "approvals": [
            {
                "stage": a.stage.value,
                "stage_label": STAGE_LABELS.get(a.stage, a.stage.value),
                "decision": a.decision.value,
                "reason": a.reason,
                "approver": _user_brief(db, a.approver_id),
                "decided_at": a.decided_at,
            }
            for a in approvals
        ],
        "stage_path": stage_path(ticket, approvals, needed),
        "risk": risk,
        "build": build,
        "exceptions": exceptions,
        "environments": environments,
        "terraform_proposals": proposals,
        "staged_commits": commits,
        "gate_requests": gates,
        "pipeline": pipeline_view(db, ticket, config),
        "eval_runs": eval_runs(db, ticket),
        "sanity_checks": sanity_rows,
        "allowed_actions": workflow.allowed_actions(db, viewer_id, ticket),
        "editable": editable,
        "environment_names": [e.value for e in Environment],
    }


def pipeline_view(db: Session, ticket: Ticket, config: AgentConfig | None) -> dict | None:
    """Where the deploy of the current version is, from what the pipelines and jobs sent:
    commit check -> build -> gate -> deploy -> eval -> (production) sanity -> traffic.
    """
    if config is None or ticket.current_stage not in (Stage.S9, Stage.S12):
        return None
    env = Environment.STAGING if ticket.current_stage == Stage.S9 else Environment.PRODUCTION
    commit = workflow.current_commit(db, config)
    if commit is None or (
        env == Environment.PRODUCTION and commit.approved_for_production_at is None
    ):
        return None
    since = commit.recorded_at if env == Environment.STAGING else commit.approved_for_production_at

    check = db.scalar(
        select(CommitCheck)
        .where(
            CommitCheck.config_id == config.config_id,
            CommitCheck.environment == env,
            CommitCheck.commit_id == commit.commit_id,
        )
        .order_by(CommitCheck.checked_at.desc())
        .limit(1)
    )
    build = db.scalar(
        select(BuildReport)
        .where(BuildReport.commit_id == commit.commit_id, BuildReport.repo == ticket.source_repo)
        .order_by(BuildReport.built_at.desc())
        .limit(1)
    )
    gate = db.scalar(
        select(GateRequest)
        .where(
            GateRequest.config_id == config.config_id,
            GateRequest.environment == env,
            GateRequest.requested_at >= since,
        )
        .order_by(GateRequest.requested_at.desc())
        .limit(1)
    )
    release = db.scalar(
        select(Release)
        .where(Release.config_id == config.config_id, Release.environment == env)
        .where(Release.created_at >= since)
        .order_by(Release.created_at.desc())
        .limit(1)
    )
    run = (
        db.scalar(
            select(EvalRun)
            .where(EvalRun.release_id == release.release_id)
            .order_by(EvalRun.attempt.desc())
            .limit(1)
        )
        if release
        else None
    )
    sanity = (
        db.scalars(select(SanityCheck).where(SanityCheck.release_id == release.release_id)).all()
        if release
        else []
    )
    return {
        "environment": env.value,
        "commit_id": commit.commit_id,
        "checks_on": get_setting(db, "release_checks"),
        "commit_check": {
            "decision": check.decision.value,
            "mode": check.mode,
            "reason": check.reason,
            "image_digest": check.image_digest,
        }
        if check
        else None,
        "build": {
            "image_digest": build.image_digest,
            "image_tag": build.image_tag,
            "eval_cases_uri": build.eval_cases_uri,
        }
        if build and env == Environment.STAGING
        else None,
        "gate": {
            "decision": gate.decision.value,
            "reason": gate.reason,
            "checks": (gate.mismatch_details or {}).get("checks", []),
            "requested_by": gate.requested_by_sa,
        }
        if gate
        else None,
        "release": {
            "state": release.state.value,
            "revision": release.revision,
            "candidate_url": release.candidate_url,
            "traffic_percent": release.traffic_percent,
            "first_deploy": release.first_deploy,
            "problem": release.last_error,
        }
        if release
        else None,
        "eval": _eval_brief(db, run) if run else None,
        "sanity": [{"check": c.check_name, "result": c.result, "detail": c.detail} for c in sanity],
    }


def _eval_brief(db: Session, run: EvalRun) -> dict:
    not_passed = db.scalars(
        select(EvalScore).where(
            EvalScore.eval_run_id == run.eval_run_id, EvalScore.outcome != "pass"
        )
    )
    return {
        "eval_run_id": run.eval_run_id,
        "phase": run.phase.value,
        "status": run.status,
        "decision": run.decision,
        "pass_rate": run.pass_rate,
        "threshold": run.threshold,
        "passed": run.passed,
        "failed": run.failed,
        "errors": run.errors,
        "total": run.total,
        "reason": run.error,
        "finished_at": run.finished_at,
        "not_passed": [
            {"case_id": c.case_id, "outcome": c.outcome, "error": c.error, "checks": c.checks}
            for c in not_passed
        ],
    }


def eval_runs(db: Session, ticket: Ticket) -> list[dict]:
    """Every eval of this agent, newest first (the QA owner reads these at stage 10)."""
    runs = db.scalars(
        select(EvalRun)
        .join(AgentConfig, AgentConfig.config_id == EvalRun.config_id)
        .where(AgentConfig.ticket_id == ticket.ticket_id)
        .order_by(EvalRun.started_at.desc())
    )
    return [_eval_brief(db, run) for run in runs]


def _doc_info(ref: str | None) -> dict | None:
    if not ref:
        return None
    parts = ref.split("|")
    return {
        "ref": parts[0],
        "filename": parts[1] if len(parts) > 1 else "",
        "sha256": parts[2].removeprefix("sha256:") if len(parts) > 2 else "",
    }


def audit_trail(db: Session, ticket_id: uuid.UUID) -> list[dict]:
    rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.ticket_id == ticket_id)
        .order_by(AuditLog.changed_at, AuditLog.log_id)
    ).all()
    return [
        {
            "log_id": r.log_id,
            "table_name": r.table_name,
            "row_id": r.row_id,
            "action": r.action.value,
            "actor_type": r.actor_type.value,
            "changed_by": _user_brief(db, r.changed_by),
            "acted_by": _user_brief(db, r.acted_by),
            "changes": r.changes,
            "changed_at": r.changed_at,
            "config_id": r.config_id,
        }
        for r in rows
    ]
