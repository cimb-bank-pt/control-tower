"""Platform Engineer records for staging (stage 8) and production (stage 12).

terraform apply sends its values as a proposal (POST /environment-records). The
form offers "Use Terraform values"; saving with that proposal_id marks it used.
The PE stays the recorder, and the gate accepts the record only after the PE
completes the step (confirmed_at).
"""

import uuid
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.enums import Environment, NotificationEvent, Runtime, Stage
from app.domain.stages import STAGE_ROLE
from app.models import AgentConfig, ConfigEnvironment, EnvironmentRecordProposal, Ticket
from app.services.common import (
    ServiceError,
    get_setting,
    notify,
    now,
    ticket_ref,
    users_with_role,
)


class IamBindingIn(BaseModel):
    resource: str = Field(min_length=1)
    role: str = Field(min_length=1)
    condition: dict | str | None = None


class EnvironmentIn(BaseModel):
    runtime: Runtime
    gcp_project: str = Field(min_length=1)
    service_account_email: str = Field(min_length=3)
    iam_roles: list[str] = Field(default_factory=list)
    iam_bindings: list[IamBindingIn] = Field(default_factory=list)
    invoker_grants: list[str] = Field(default_factory=list)
    litellm_key_secret_name: str = Field(min_length=1)
    litellm_key_alias: str = Field(min_length=1)
    budget: Decimal | None = Field(default=None, ge=0)
    credentials_secret_name: str | None = None
    guardrail_names: list[str] = Field(default_factory=list)
    cmek_key_name: str | None = None
    vpc_egress_setting: str | None = None
    in_vpcsc_perimeter: bool = False
    config_repo_folder: str | None = None
    # Production only (stage 12): written on the ticket.
    agent_identifier: str | None = None
    agent_registry_entry: str | None = None
    # Set when the PE used the values terraform apply sent.
    proposal_id: uuid.UUID | None = None

    @field_validator("iam_roles", "invoker_grants", "guardrail_names")
    @classmethod
    def _clean(cls, values: list[str]) -> list[str]:
        return sorted({v.strip() for v in values if v.strip()})

    @field_validator("service_account_email")
    @classmethod
    def _lower(cls, value: str) -> str:
        return value.strip().lower()


def save(
    db: Session,
    ticket: Ticket,
    config: AgentConfig,
    environment: Environment,
    data: EnvironmentIn,
    user_id,
) -> ConfigEnvironment:
    if environment == Environment.PRODUCTION:
        if not (data.agent_identifier or "").strip():
            raise ServiceError(
                422,
                "validation",
                "Enter the production agent name.",
                [{"field": "agent_identifier", "message": "This is required."}],
            )
        clash = (
            db.query(Ticket)
            .filter(
                Ticket.agent_identifier == data.agent_identifier,
                Ticket.ticket_id != ticket.ticket_id,
            )
            .first()
        )
        if clash:
            raise ServiceError(
                409,
                "conflict",
                "Another agent already uses this name.",
                [{"field": "agent_identifier", "message": "Another agent already uses this name."}],
            )
        ticket.agent_identifier = data.agent_identifier.strip()
        ticket.agent_registry_entry = data.agent_registry_entry

    budget = data.budget
    if budget is None:
        defaults = get_setting(db, "default_budgets") or {}
        if environment == Environment.STAGING:
            budget = config.requested_budget or defaults.get("dev")
        else:
            budget = config.production_budget or defaults.get("production")

    if data.proposal_id:
        proposal = pending_proposal(db, config, environment)
        if proposal is None or proposal.proposal_id != data.proposal_id:
            raise ServiceError(409, "stale_proposal", "These Terraform values were replaced.")
        proposal.status, proposal.used_by, proposal.used_at = "used", user_id, now()

    fields = data.model_dump(
        exclude={"agent_identifier", "agent_registry_entry", "budget", "proposal_id"}
    )
    row = db.get(ConfigEnvironment, (config.config_id, environment))
    if row is None:
        row = ConfigEnvironment(config_id=config.config_id, environment=environment)
        db.add(row)
    for key, value in fields.items():
        setattr(row, key, value)
    row.budget = budget
    row.recorded_by = user_id
    row.recorded_at = now()
    # A changed record must be completed (confirmed) again before the gate accepts it.
    row.confirmed_at = None
    row.confirmed_by = None
    db.flush()
    return row


def copy_records(db: Session, source: AgentConfig, target: AgentConfig) -> None:
    """A new version reuses the live setup (doc 3.4); the PE confirms it again at 8 / 12."""
    skip = {"config_id", "recorded_at", "confirmed_at", "confirmed_by"}
    for row in db.scalars(
        select(ConfigEnvironment).where(ConfigEnvironment.config_id == source.config_id)
    ):
        values = {
            c.key: getattr(row, c.key)
            for c in ConfigEnvironment.__table__.columns
            if c.key not in skip
        }
        db.add(ConfigEnvironment(config_id=target.config_id, **values))
    db.flush()


# ----- Terraform proposals --------------------------------------------------------------


class ProposalRecord(BaseModel):
    runtime: Runtime = Runtime.CLOUD_RUN
    gcp_project: str = Field(min_length=1)
    service_account_email: str = Field(min_length=3)
    iam_roles: list[str] = Field(default_factory=list)
    iam_bindings: list[IamBindingIn] = Field(default_factory=list)
    litellm_key_secret_name: str = Field(min_length=1)
    litellm_key_alias: str = Field(min_length=1)
    budget: Decimal | None = None
    config_repo_folder: str | None = None


class ProposalIn(BaseModel):
    source_repo: str = Field(min_length=1)
    environment: Environment
    record: ProposalRecord
    terraform: dict = Field(default_factory=dict)  # {run_id, config_commit}


def propose(db: Session, body: ProposalIn, caller: str) -> dict:
    from app.services import workflow  # workflow imports this module

    ticket = db.scalar(select(Ticket).where(Ticket.source_repo == body.source_repo))
    config = workflow.open_config(db, ticket) if ticket else None
    if config is None:
        raise ServiceError(404, "not_found", "no open ticket has this repository")
    for old in db.scalars(
        select(EnvironmentRecordProposal).where(
            EnvironmentRecordProposal.config_id == config.config_id,
            EnvironmentRecordProposal.environment == body.environment,
            EnvironmentRecordProposal.status == "pending",
        )
    ):
        old.status = "replaced"
    row = EnvironmentRecordProposal(
        ticket_id=ticket.ticket_id,
        config_id=config.config_id,
        environment=body.environment,
        record=body.record.model_dump(mode="json"),
        terraform=body.terraform,
        status="pending",
        proposed_by_sa=caller,
    )
    db.add(row)
    db.flush()
    stage = Stage.S8 if body.environment == Environment.STAGING else Stage.S12
    notify(
        db,
        NotificationEvent.STAGE_ASSIGNED,
        ticket,
        users_with_role(db, STAGE_ROLE[stage]),
        f"{ticket_ref(ticket)}: terraform apply sent the {body.environment.value} values. "
        "Check them and use them in the record.",
    )
    return {"proposal_id": row.proposal_id, "ticket_ref": ticket_ref(ticket), "status": row.status}


def pending_proposal(
    db: Session, config: AgentConfig, environment: Environment
) -> EnvironmentRecordProposal | None:
    return db.scalar(
        select(EnvironmentRecordProposal).where(
            EnvironmentRecordProposal.config_id == config.config_id,
            EnvironmentRecordProposal.environment == environment,
            EnvironmentRecordProposal.status == "pending",
        )
    )
