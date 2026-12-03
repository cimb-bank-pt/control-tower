"""Build submission (stage 6, Appendix 7 questions B1-B10)."""

import hashlib
import json
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.enums import (
    ApprovalDecision,
    DataAccessMode,
    PersonalDataLevel,
    RiskTier,
    Stage,
    ToolAccessMode,
)
from app.domain.residency import ModelChoice, check_models, regions_of
from app.models import (
    AgentConfig,
    Approval,
    ConfigCalledAgent,
    ConfigDataSource,
    ConfigModel,
    ConfigTool,
    Model,
    PrivilegeException,
    Ticket,
)
from app.services.common import ServiceError, get_setting


class ToolIn(BaseModel):
    registry_entry: str | None = None
    requested_tool_text: str | None = None
    access_mode: ToolAccessMode
    access_reason: str | None = None


class DataSourceIn(BaseModel):
    source_name: str = Field(min_length=1)
    access_mode: DataAccessMode


class ExceptionIn(BaseModel):
    privilege: str = Field(min_length=1)
    justification: str = Field(min_length=1)
    duration: str | None = None
    owner_id: uuid.UUID


class BuildDraft(BaseModel):
    purpose: str | None = None  # B1
    model_ids: list[uuid.UUID] = Field(default_factory=list)  # B2
    tools: list[ToolIn] = Field(default_factory=list)  # B3
    called_ticket_ids: list[uuid.UUID] = Field(default_factory=list)  # B4
    data_sources: list[DataSourceIn] = Field(default_factory=list)  # B5
    permissions_requested: str | None = None  # B6
    personal_data_level: PersonalDataLevel | None = None  # B7
    exceptions: list[ExceptionIn] = Field(default_factory=list)  # B8
    requested_budget: Decimal | None = Field(default=None, ge=0)  # B9


def save_draft(db: Session, ticket: Ticket, config: AgentConfig, draft: BuildDraft) -> None:
    config.purpose = draft.purpose
    config.permissions_requested = draft.permissions_requested
    config.personal_data_level = draft.personal_data_level
    config.requested_budget = draft.requested_budget

    known = set(db.scalars(select(Model.model_id).where(Model.model_id.in_(draft.model_ids))))
    unknown = set(draft.model_ids) - known
    if unknown:
        raise ServiceError(
            422,
            "validation",
            "Choose AI models from the list.",
            [{"field": "model_ids", "message": "Choose AI models from the list."}],
        )
    db.execute(delete(ConfigModel).where(ConfigModel.config_id == config.config_id))
    for mid in dict.fromkeys(draft.model_ids):
        db.add(ConfigModel(config_id=config.config_id, model_id=mid))

    db.execute(delete(ConfigTool).where(ConfigTool.config_id == config.config_id))
    for tool in draft.tools:
        if not (tool.registry_entry or tool.requested_tool_text):
            raise ServiceError(
                422,
                "validation",
                "Each tool needs a name. Pick one from the list or describe it.",
                [
                    {
                        "field": "tools",
                        "message": "Each tool needs a name. Pick one from the list or describe it.",
                    }
                ],
            )
        db.add(ConfigTool(config_id=config.config_id, **tool.model_dump()))

    if ticket.ticket_id in draft.called_ticket_ids:
        raise ServiceError(422, "validation", "An agent cannot call itself.")
    db.execute(delete(ConfigCalledAgent).where(ConfigCalledAgent.config_id == config.config_id))
    for tid in dict.fromkeys(draft.called_ticket_ids):
        if db.get(Ticket, tid) is None:
            raise ServiceError(422, "validation", "Choose other agents from the list.")
        db.add(ConfigCalledAgent(config_id=config.config_id, called_ticket_id=tid))

    db.execute(delete(ConfigDataSource).where(ConfigDataSource.config_id == config.config_id))
    for ds in draft.data_sources:
        db.add(ConfigDataSource(config_id=config.config_id, **ds.model_dump()))

    # Only undecided exceptions are editable; decided ones stay in the register.
    db.execute(
        delete(PrivilegeException).where(
            PrivilegeException.config_id == config.config_id,
            PrivilegeException.decided_at.is_(None),
        )
    )
    for ex in draft.exceptions:
        db.add(
            PrivilegeException(
                ticket_id=ticket.ticket_id, config_id=config.config_id, **ex.model_dump()
            )
        )
    db.flush()


def copy_build(db: Session, source: AgentConfig, target: AgentConfig) -> None:
    """A new version starts with the live version's answers (B1-B10, doc 3.4).

    Decided exceptions stay in the agent's register (ticket level), so they are not copied.
    """
    for name in (
        "purpose",
        "permissions_requested",
        "personal_data_level",
        "requested_budget",
        "solution_doc_ref",
        "residency_regions",
    ):
        setattr(target, name, getattr(source, name))
    for model in (ConfigModel, ConfigTool, ConfigCalledAgent, ConfigDataSource):
        pk = [c.key for c in model.__table__.primary_key.columns]
        own_id = pk[0] if len(pk) == 1 else None  # a copied row gets a new id
        for row in db.scalars(select(model).where(model.config_id == source.config_id)):
            values = {
                c.key: getattr(row, c.key)
                for c in model.__table__.columns
                if c.key not in ("config_id", own_id)
            }
            db.add(model(config_id=target.config_id, **values))
    db.flush()


def chosen_models(db: Session, config: AgentConfig) -> list[Model]:
    return list(
        db.scalars(
            select(Model)
            .join(ConfigModel, ConfigModel.model_id == Model.model_id)
            .where(ConfigModel.config_id == config.config_id)
            .order_by(Model.name)
        )
    )


def validate_submission(db: Session, ticket: Ticket, config: AgentConfig) -> None:
    """Required answers (Appendix 7) and the residency check at submission."""
    errors = []
    if not (config.purpose or "").strip():
        errors.append(
            {"field": "purpose", "message": "Say what the agent does and who will use it."}
        )
    models = chosen_models(db, config)
    if not models:
        errors.append({"field": "model_ids", "message": "Choose at least one AI model."})
    if not (config.permissions_requested or "").strip():
        errors.append(
            {
                "field": "permissions_requested",
                "message": "Describe the cloud access the agent needs.",
            }
        )
    if config.personal_data_level is None:
        errors.append(
            {
                "field": "personal_data_level",
                "message": "Say whether the agent handles personal data.",
            }
        )
    if not config.solution_doc_ref:
        errors.append({"field": "solution_doc", "message": "Upload the design document."})
    if errors:
        raise ServiceError(422, "validation", "Some required answers are missing.", errors)

    tier = ticket.risk_tier or RiskTier.TIER_2
    problems = check_models(
        tier, [ModelChoice(m.name, m.region) for m in models], get_setting(db, "residency")
    )
    if problems:
        raise ServiceError(
            422,
            "residency",
            "One or more AI models are not allowed for this agent's risk level.",
            [{"field": "model_ids", "message": p} for p in problems],
        )
    config.residency_regions = regions_of([ModelChoice(m.name, m.region) for m in models])


def dpo_subject_hash(db: Session, config: AgentConfig) -> str:
    """Hash of the B5 and B7 answers; 6a runs again only when it changes."""
    sources = sorted(
        (ds.source_name, ds.access_mode.value)
        for ds in db.scalars(
            select(ConfigDataSource).where(ConfigDataSource.config_id == config.config_id)
        )
    )
    level = config.personal_data_level.value if config.personal_data_level else None
    blob = json.dumps({"b5": sources, "b7": level}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def dpo_review_current(db: Session, config: AgentConfig) -> bool:
    """True when a 6a approval of this agent (any version) covers the same B5 and B7."""
    current = dpo_subject_hash(db, config)
    return (
        db.scalar(
            select(Approval.approval_id)
            .join(AgentConfig, AgentConfig.config_id == Approval.config_id)
            .where(
                AgentConfig.ticket_id == config.ticket_id,
                Approval.stage == Stage.S6A,
                Approval.decision == ApprovalDecision.APPROVED,
                Approval.subject_hash == current,
            )
        )
        is not None
    )


def has_undecided_exceptions(db: Session, config: AgentConfig) -> bool:
    return (
        db.scalar(
            select(PrivilegeException.exception_id).where(
                PrivilegeException.config_id == config.config_id,
                PrivilegeException.decided_at.is_(None),
            )
        )
        is not None
    )


class ExceptionDecision(BaseModel):
    exception_id: uuid.UUID
    conditions: str | None = None
    review_date: date


ALLOWED_DOC_TYPES = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "text/markdown": ".md",
    "text/plain": ".txt",
}


def store_solution_doc(config: AgentConfig, filename: str, content_type: str, data: bytes) -> str:
    settings = get_settings()
    if content_type not in ALLOWED_DOC_TYPES:
        raise ServiceError(422, "validation", "B10 accepts PDF, DOCX, Markdown or text")
    if len(data) > settings.max_upload_bytes:
        raise ServiceError(413, "too_large", "the file is larger than the upload limit")
    digest = hashlib.sha256(data).hexdigest()
    folder = Path(settings.upload_dir) / str(config.config_id)
    folder.mkdir(parents=True, exist_ok=True)
    stored = folder / f"{digest}{ALLOWED_DOC_TYPES[content_type]}"
    stored.write_bytes(data)
    safe_name = Path(filename).name[:200] or "solution-document"
    return f"local:{config.config_id}/{stored.name}|{safe_name}|sha256:{digest}"
