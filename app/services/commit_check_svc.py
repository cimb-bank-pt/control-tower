"""POST /commit-checks: the build pipeline asks before it builds (or reuses) an image."""

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.enums import Environment, GateDecision, ReleaseState, TicketStatus
from app.domain.commit_checks import CommitFacts, evaluate_commit
from app.models import CommitCheck, ConfigEnvironment, Release, Ticket
from app.services import workflow
from app.services.common import ticket_ref

CLOSED = (TicketStatus.REJECTED, TicketStatus.DECOMMISSIONING, TicketStatus.DECOMMISSIONED)


class CommitCheckIn(BaseModel):
    source_repo: str = Field(min_length=1)
    environment: Environment
    commit_id: str = Field(pattern=r"^[0-9a-f]{40}$")
    git_ref: str | None = None
    pipeline_run_id: str | None = None


def check(db: Session, body: CommitCheckIn, caller: str) -> dict:
    ticket = db.scalar(select(Ticket).where(Ticket.source_repo == body.source_repo))
    config = workflow.open_config(db, ticket) if ticket else None
    commit = workflow.current_commit(db, config) if config else None
    failed_before = config is not None and db.scalar(
        select(Release.release_id).where(
            Release.config_id == config.config_id,
            Release.environment == Environment.STAGING,
            Release.commit_id == body.commit_id,
            Release.state == ReleaseState.EVAL_FAILED,
        )
    )
    facts = CommitFacts(
        environment=body.environment.value,
        commit_id=body.commit_id,
        ticket_found=ticket is not None,
        ticket_closed=f"ticket is {ticket.status.value}"
        if ticket and ticket.status in CLOSED
        else None,
        stage=ticket.current_stage.value if ticket and ticket.current_stage else None,
        current_commit=commit.commit_id if commit else None,
        current_commit_status=commit.status.value if commit else None,
        failed_eval_before=bool(failed_before),
        staging_image_digest=commit.staging_image_digest if commit else None,
    )
    decision = evaluate_commit(facts)
    checks = [
        {
            "name": c.name,
            "passed": c.passed,
            "expected": c.expected,
            "actual": c.actual,
            "message": c.message,
        }
        for c in decision.checks
    ]
    reuse = decision.allowed and decision.mode == "reuse"
    row = CommitCheck(
        ticket_id=ticket.ticket_id if ticket else None,
        config_id=config.config_id if config else None,
        source_repo=body.source_repo,
        environment=body.environment,
        commit_id=body.commit_id,
        git_ref=body.git_ref,
        pipeline_run_id=body.pipeline_run_id,
        decision=GateDecision.ALLOWED if decision.allowed else GateDecision.BLOCKED,
        mode=decision.mode,
        reason="; ".join(c["message"] for c in checks if not c["passed"]) or None,
        checks=checks,
        image_digest=commit.staging_image_digest if reuse else None,
        requested_by_sa=caller,
    )
    db.add(row)
    db.flush()
    env_row = db.get(ConfigEnvironment, (config.config_id, body.environment)) if config else None
    return {
        "check_id": row.check_id,
        "decision": row.decision.value,
        "mode": row.mode,
        "reason": row.reason,
        "checks": checks,
        "ticket": {"ref": ticket_ref(ticket), "stage": facts.stage} if ticket else None,
        "image_digest": row.image_digest,
        "config_repo_folder": env_row.config_repo_folder if env_row else None,
    }
