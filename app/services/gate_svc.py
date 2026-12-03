"""Machine side of the pipeline: build reports, gate requests, deploy reports (4.1).

After an allowed deploy, release_svc takes over (eval, sanity, traffic switch).
"""

import hashlib
import json
import uuid
from datetime import datetime

import jwt
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.enums import (
    Environment,
    GateDecision,
    NotificationEvent,
    Priority,
    Stage,
    StagedCommitStatus,
    TicketStatus,
)
from app.domain.gate_checks import GateInput, GateRecord, evaluate_gate
from app.domain.release_states import UNFINISHED
from app.domain.stages import RoleCode
from app.models import (
    AgentConfig,
    BuildReport,
    BusinessUnit,
    CommitCheck,
    ConfigEnvironment,
    GateRequest,
    Release,
    Ticket,
)
from app.services import release_svc, tokens, workflow
from app.services.common import (
    ServiceError,
    active_assignments,
    get_setting,
    notify,
    now,
    ticket_ref,
    users_with_role,
)

DEPLOY_REPORT_GRACE_SECONDS = 2 * 60 * 60  # deploys can outlast the 10-minute token


class BuildReportIn(BaseModel):
    image_digest: str = Field(min_length=8)
    repo: str = Field(min_length=1)
    commit_id: str = Field(pattern=r"^[0-9a-f]{40}$")
    image_tag: str | None = None
    pipeline_run_id: str | None = None
    commit_check_id: uuid.UUID | None = None
    eval_cases_uri: str | None = None
    eval_cases_sha256: str | None = None


class IamBinding(BaseModel):
    resource: str = Field(min_length=1)
    role: str = Field(min_length=1)
    condition: dict | str | None = None


class IamRead(BaseModel):
    """What the deploy pipeline read live from GCP (resource-level roles)."""

    project_id: str = ""
    project_number: str = ""
    bindings: list[IamBinding] = Field(default_factory=list)
    incomplete: list[str] = Field(default_factory=list)
    read_at: datetime | None = None


class GateRequestIn(BaseModel):
    source_repo: str = Field(min_length=1)
    environment: Environment
    image_digest: str = Field(min_length=8)
    image_tag: str | None = None
    service_account_email: str = Field(min_length=3)
    iam_roles: list[str] = Field(default_factory=list)
    litellm_key_secret_name: str = Field(min_length=1)
    pipeline_name: str | None = None
    config_repo_folder: str | None = None
    config_commit_id: str | None = None
    iam: IamRead = Field(default_factory=IamRead)
    first_deploy: bool = False

    @field_validator("iam_roles")
    @classmethod
    def _clean(cls, values: list[str]) -> list[str]:
        return sorted({v.strip() for v in values if v.strip()})


def record_build(db: Session, body: BuildReportIn) -> tuple[BuildReport, bool]:
    if get_setting(db, "require_commit_check"):
        check = db.get(CommitCheck, body.commit_check_id) if body.commit_check_id else None
        if (
            check is None
            or check.decision != GateDecision.ALLOWED
            or check.mode != "build"
            or (check.source_repo, check.commit_id) != (body.repo, body.commit_id)
        ):
            raise ServiceError(
                409,
                "commit_check_required",
                "ask POST /commit-checks for this repo and commit before you build",
            )
    existing = db.get(BuildReport, body.image_digest)
    if existing is not None:
        if (existing.repo, existing.commit_id) != (body.repo, body.commit_id):
            raise ServiceError(409, "conflict", "this image digest was reported with other values")
        return existing, False
    row = BuildReport(**body.model_dump())
    db.add(row)
    db.flush()
    return row, True


def _record_for(
    db: Session, body: GateRequestIn
) -> tuple[GateRecord, Ticket | None, AgentConfig | None]:
    ticket = db.scalar(select(Ticket).where(Ticket.source_repo == body.source_repo))
    if ticket is None:
        return GateRecord(ticket_found=False), None, None

    build = db.get(BuildReport, body.image_digest)
    state_error: str | None = None
    config: AgentConfig | None = None
    expected: str | None = None

    if ticket.status in (
        TicketStatus.REJECTED,
        TicketStatus.DECOMMISSIONING,
        TicketStatus.DECOMMISSIONED,
    ):
        state_error = f"ticket is {ticket.status.value}"
    elif body.environment == Environment.STAGING:
        config = workflow.open_config(db, ticket)
        commit = workflow.current_commit(db, config) if config else None
        if config is None or commit is None:
            state_error = "no staged commit recorded (stage 9)"
        else:
            expected = commit.commit_id
    else:
        config = workflow.open_config(db, ticket)
        commit = workflow.current_commit(db, config) if config else None
        if (
            ticket.current_stage == Stage.S12
            and commit is not None
            and commit.status == StagedCommitStatus.APPROVED
        ):
            expected = commit.commit_id
        elif ticket.status == TicketStatus.LIVE and ticket.production_config_id:
            config = db.get(AgentConfig, ticket.production_config_id)
            expected = config.approved_commit_id if config else None
        else:
            state_error = "no commit approved for production (stages 11-12)"

    env_row = db.get(ConfigEnvironment, (config.config_id, body.environment)) if config else None
    production = body.environment == Environment.PRODUCTION
    staged = workflow.current_commit(db, config) if config and production else None
    busy = (
        production
        and config is not None
        and db.scalar(
            select(Release.release_id).where(
                Release.config_id == config.config_id,
                Release.environment == Environment.PRODUCTION,
                Release.state.in_(UNFINISHED),
            )
        )
        is not None
    )
    record = GateRecord(
        ticket_found=True,
        state_error=state_error,
        expected_commit=expected,
        env_recorded=env_row is not None,
        service_account_email=env_row.service_account_email if env_row else None,
        iam_roles=list(env_row.iam_roles) if env_row else [],
        litellm_key_secret_name=env_row.litellm_key_secret_name if env_row else None,
        build_found=build is not None,
        build_repo=build.repo if build else None,
        build_commit=build.commit_id if build else None,
        env_confirmed=env_row is not None and env_row.confirmed_at is not None,
        gcp_project=env_row.gcp_project if env_row else "",
        iam_bindings=list(env_row.iam_bindings) if env_row else [],
        staging_image_digest=staged.staging_image_digest if staged else None,
        release_in_progress=busy,
    )
    return record, ticket, config


def _request_hash(body: GateRequestIn) -> str:
    return hashlib.sha256(
        json.dumps(body.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()


def _claims(
    db: Session, ticket: Ticket, config: AgentConfig, gate: GateRequest, commit: str
) -> dict:
    bu = db.get(BusinessUnit, ticket.business_unit_id)
    return {
        "sub": ticket.source_repo,
        "jti": str(gate.request_id),
        "ct_env": gate.environment.value,
        "ct_commit": commit,
        "ct_image": gate.image_digest,
        "ct_ticket": str(ticket.ticket_id),
        "ct_config": str(config.config_id),
        "ct_agent": ticket.agent_identifier,
        "ct_tier": ticket.risk_tier.value if ticket.risk_tier else None,
        "ct_bu": bu.name if bu else None,
        "ct_sharia": bool(bu.is_sharia) if bu else False,
    }


def _otel(claims: dict) -> dict:
    return {
        "ct.release_id": claims["jti"],
        "ct.environment": claims["ct_env"],
        "ct.agent_identifier": claims["ct_agent"],
        "ct.risk_tier": claims["ct_tier"],
        "ct.business_unit": claims["ct_bu"],
        "ct.sharia": claims["ct_sharia"],
    }


def _response(gate: GateRequest, token: str | None = None, claims: dict | None = None) -> dict:
    out = {
        "request_id": gate.request_id,
        "decision": gate.decision.value,
        "reason": gate.reason,
        "checks": (gate.mismatch_details or {}).get("checks", []),
    }
    if gate.decision == GateDecision.ALLOWED and token:
        out["deploy_token"] = token
        out["token_expires_at"] = gate.token_expires_at
        out["otel_resource_attributes"] = _otel(claims or {})
    return out


def _mint(
    db: Session,
    gate: GateRequest,
    ticket: Ticket,
    config: AgentConfig,
    expires_at: datetime | None = None,
) -> tuple[str, dict]:
    build = db.get(BuildReport, gate.image_digest)
    claims = _claims(db, ticket, config, gate, build.commit_id if build else "")
    if expires_at is None:
        token, expires_at = tokens.mint(claims, get_settings().deploy_token_ttl_seconds)
    else:
        ttl = max(1, int((expires_at - now()).total_seconds()))
        token, _ = tokens.mint(claims, ttl)
    gate.token_expires_at = expires_at
    gate.deploy_token_hash = tokens.token_hash(token)
    return token, claims


def request_gate(
    db: Session, body: GateRequestIn, caller: str, idempotency_key: str | None
) -> tuple[dict, int]:
    req_hash = _request_hash(body)
    if idempotency_key:
        prior = db.scalar(select(GateRequest).where(GateRequest.idempotency_key == idempotency_key))
        if prior is not None:
            if (prior.request_payload or {}).get("_hash") != req_hash:
                raise ServiceError(
                    409,
                    "idempotency_conflict",
                    "this Idempotency-Key was used with a different request",
                )
            if prior.decision == GateDecision.BLOCKED:
                return _response(prior), 200
            if prior.token_expires_at is None or prior.token_expires_at <= now():
                raise ServiceError(
                    409, "token_expired", "the token for this key expired; send a new key"
                )
            if prior.deploy_result is not None:
                raise ServiceError(409, "already_reported", "this deploy was already reported")
            config = db.get(AgentConfig, prior.config_id)
            ticket = db.get(Ticket, config.ticket_id)
            token, claims = _mint(db, prior, ticket, config, prior.token_expires_at)
            db.flush()
            return _response(prior, token, claims), 200

    record, ticket, config = _record_for(db, body)
    decision = evaluate_gate(
        GateInput(
            environment=body.environment.value,
            source_repo=body.source_repo,
            image_digest=body.image_digest,
            service_account_email=body.service_account_email,
            iam_roles=body.iam_roles,
            litellm_key_secret_name=body.litellm_key_secret_name,
            iam_bindings=[b.model_dump() for b in body.iam.bindings],
            iam_incomplete=body.iam.incomplete,
            project_number=body.iam.project_number,
        ),
        record,
    )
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
    failures = [c for c in checks if not c["passed"]]
    gate = GateRequest(
        config_id=config.config_id if config else None,
        image_digest=body.image_digest if record.build_found else None,
        environment=body.environment,
        pipeline_name=body.pipeline_name,
        config_repo_folder=body.config_repo_folder,
        config_commit_id=body.config_commit_id,
        image_tag=body.image_tag,
        decision=GateDecision.ALLOWED if decision.allowed else GateDecision.BLOCKED,
        reason="; ".join(c["message"] or c["name"] for c in failures) or None,
        mismatch_details={"checks": checks},
        request_payload={**body.model_dump(mode="json"), "_hash": req_hash},
        requested_by_sa=caller,
        idempotency_key=idempotency_key,
    )
    db.add(gate)
    db.flush()

    if not decision.allowed:
        if ticket is not None:
            dev = active_assignments(db, ticket.ticket_id).get(RoleCode.DEVELOPER.value)
            notify(
                db,
                NotificationEvent.DEPLOY_BLOCKED,
                ticket,
                [dev.user_id if dev else None, *users_with_role(db, RoleCode.PLATFORM_ENGINEER)],
                f"{ticket_ref(ticket)}: {body.environment.value} deploy blocked at the gate. "
                f"{gate.reason}",
                Priority.NORMAL,
            )
        db.flush()
        return _response(gate), 201

    token, claims = _mint(db, gate, ticket, config)
    db.flush()
    return _response(gate, token, claims), 201


def report_deploy(db: Session, body: release_svc.DeployReportIn, caller: str) -> tuple[dict, list]:
    """The deploy pipeline reports its deploy once per token; a release starts."""
    try:
        claims = tokens.get_signer().verify(body.deploy_token, DEPLOY_REPORT_GRACE_SECONDS)
    except jwt.PyJWTError as exc:
        raise ServiceError(401, "invalid_token", "the deploy token is not valid") from exc
    gate = db.scalar(
        select(GateRequest).where(GateRequest.request_id == claims["jti"]).with_for_update()
    )
    if gate is None or gate.decision != GateDecision.ALLOWED:
        raise ServiceError(404, "not_found", "no allowed gate request for this token")
    if gate.deploy_token_hash != tokens.token_hash(body.deploy_token):
        raise ServiceError(401, "invalid_token", "a newer token replaced this one")
    if (gate.requested_by_sa or "").lower() != caller.lower():
        raise ServiceError(403, "forbidden", "only the account that asked the gate may report")
    if gate.deploy_result is not None:
        if gate.deploy_result == body.result:
            release = db.get(Release, gate.request_id)
            return {**release_svc.summary(db, release), "repeated": True}, []
        raise ServiceError(409, "already_reported", "this deploy was reported with another result")

    gate.deploy_result = body.result
    gate.deploy_url = body.deploy_url
    gate.token_returned_at = now()
    db.flush()
    release, effects = release_svc.start(db, gate, claims["ct_commit"], body.runtime)
    return release_svc.summary(db, release), effects
