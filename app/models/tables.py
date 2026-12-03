"""Control Tower tables (schema ct), named as in Appendix 8 of the design doc.

Slice 1 created 29 of the 38 tables. Slice 2 adds eval_runs and eval_scores (doc
names) and three additions for the two pipelines: commit_checks, releases and
environment_record_proposals. Still later: alerts, alert_rules, decommission_steps,
tier_guardrails, eval_tests, quality_settings and sampling_runs. Columns that are
not in the doc are marked "addition".
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.enums import (
    ActorType,
    ApprovalDecision,
    AuditAction,
    ChangeType,
    Channel,
    ConfigStatus,
    DataAccessMode,
    DeciderType,
    DeployResult,
    Environment,
    EvalPhase,
    ExceptionStatus,
    GateDecision,
    NotificationEvent,
    PersonalDataLevel,
    Priority,
    QuestionnaireStatus,
    QuestionSection,
    ReleaseState,
    RiskTier,
    Runtime,
    Stage,
    StagedCommitStatus,
    TicketStatus,
    ToolAccessMode,
    UserStatus,
    pg_enum,
)
from app.db.session import Base

SCHEMA = {"schema": "ct"}


def pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )


def fk(target: str, nullable: bool = True, **kw) -> Mapped:
    return mapped_column(UUID(as_uuid=True), ForeignKey(f"ct.{target}", **kw), nullable=nullable)


def created() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()"), nullable=False
    )


def ts() -> Mapped[datetime | None]:
    return mapped_column(DateTime(timezone=True), nullable=True)


# ----- Access ---------------------------------------------------------------


class User(Base):
    __tablename__ = "users"
    __table_args__ = (Index("uq_users_email", text("lower(email)"), unique=True), SCHEMA)

    user_id: Mapped[uuid.UUID] = pk()
    entra_object_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    entra_tenant_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    email: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[UserStatus] = mapped_column(
        pg_enum(UserStatus, "user_status"), nullable=False, default=UserStatus.ACTIVE
    )
    # Addition: the Admin's decision on IAP sign-in access (audit-logged).
    sign_in_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = created()


class Role(Base):
    __tablename__ = "roles"
    __table_args__ = SCHEMA

    role_id: Mapped[uuid.UUID] = pk()
    name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)


class Permission(Base):
    __tablename__ = "permissions"
    __table_args__ = SCHEMA

    permission_id: Mapped[uuid.UUID] = pk()
    code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)


class RolePermission(Base):
    __tablename__ = "role_permissions"
    __table_args__ = SCHEMA

    role_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ct.roles.role_id"), primary_key=True
    )
    permission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ct.permissions.permission_id"), primary_key=True
    )


class UserRole(Base):
    """A role grant. It counts only while approved_at is set and revoked_at is not."""

    __tablename__ = "user_roles"
    __table_args__ = (
        Index(
            "uq_user_roles_active",
            "user_id",
            "role_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
        SCHEMA,
    )

    user_role_id: Mapped[uuid.UUID] = pk()
    user_id: Mapped[uuid.UUID] = fk("users.user_id", nullable=False)
    role_id: Mapped[uuid.UUID] = fk("roles.role_id", nullable=False)
    assigned_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    approved_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    assigned_at: Mapped[datetime] = created()
    approved_at: Mapped[datetime | None] = ts()
    revoked_at: Mapped[datetime | None] = ts()


# ----- Reference ------------------------------------------------------------


class BusinessUnit(Base):
    __tablename__ = "business_units"
    __table_args__ = SCHEMA

    business_unit_id: Mapped[uuid.UUID] = pk()
    name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    is_sharia: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class Model(Base):
    """A model in the LiteLLM gateway's list, with the region it runs in."""

    __tablename__ = "models"
    __table_args__ = SCHEMA

    model_id: Mapped[uuid.UUID] = pk()
    name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    region: Mapped[str] = mapped_column(Text, nullable=False)
    is_onshore: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class Setting(Base):
    __tablename__ = "settings"
    __table_args__ = SCHEMA

    setting_key: Mapped[str] = mapped_column(Text, primary_key=True)
    set_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    setting_value: Mapped[dict | list] = mapped_column(JSONB, nullable=False)
    set_at: Mapped[datetime] = created()


# ----- Core: one ticket per agent --------------------------------------------


class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = SCHEMA

    ticket_id: Mapped[uuid.UUID] = pk()
    ticket_number: Mapped[int] = mapped_column(  # addition: shown as CT-<n>
        BigInteger, Identity(), unique=True, nullable=False
    )
    owner_id: Mapped[uuid.UUID] = fk("users.user_id", nullable=False)
    raised_by: Mapped[uuid.UUID] = fk("users.user_id", nullable=False)
    business_unit_id: Mapped[uuid.UUID] = fk("business_units.business_unit_id", nullable=False)
    staging_config_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ct.agent_configs.config_id", use_alter=True, name="fk_tickets_staging_cfg"),
    )
    production_config_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ct.agent_configs.config_id", use_alter=True, name="fk_tickets_prod_cfg"),
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    agent_identifier: Mapped[str | None] = mapped_column(Text, unique=True)
    source_repo: Mapped[str | None] = mapped_column(Text, unique=True)
    agent_registry_entry: Mapped[str | None] = mapped_column(Text)
    risk_tier: Mapped[RiskTier | None] = mapped_column(pg_enum(RiskTier, "risk_tier"))
    status: Mapped[TicketStatus] = mapped_column(
        pg_enum(TicketStatus, "ticket_status"), nullable=False, default=TicketStatus.IDEA
    )
    current_stage: Mapped[Stage | None] = mapped_column(pg_enum(Stage, "stage"))
    created_at: Mapped[datetime] = created()
    decommissioned_at: Mapped[datetime | None] = ts()


class AgentConfig(Base):
    __tablename__ = "agent_configs"
    __table_args__ = (
        UniqueConstraint("ticket_id", "version_number"),
        Index(
            "uq_agent_configs_one_open",
            "ticket_id",
            unique=True,
            postgresql_where=text("status IN ('draft', 'in_review', 'staged')"),
        ),
        SCHEMA,
    )

    config_id: Mapped[uuid.UUID] = pk()
    ticket_id: Mapped[uuid.UUID] = fk("tickets.ticket_id", nullable=False)
    based_on_config_id: Mapped[uuid.UUID | None] = fk("agent_configs.config_id")
    requested_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    submitted_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    version_number: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    change_type: Mapped[ChangeType] = mapped_column(
        pg_enum(ChangeType, "change_type"), nullable=False
    )
    status: Mapped[ConfigStatus] = mapped_column(
        pg_enum(ConfigStatus, "config_status"), nullable=False, default=ConfigStatus.DRAFT
    )
    change_reason: Mapped[str | None] = mapped_column(Text)
    purpose: Mapped[str | None] = mapped_column(Text)  # B1
    permissions_requested: Mapped[str | None] = mapped_column(Text)  # B6
    personal_data_level: Mapped[PersonalDataLevel | None] = mapped_column(  # B7
        pg_enum(PersonalDataLevel, "personal_data_level")
    )
    requested_budget: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))  # B9
    production_budget: Mapped[Decimal | None] = mapped_column(  # addition: set at stage 11
        Numeric(12, 2)
    )
    solution_doc_ref: Mapped[str | None] = mapped_column(Text)  # B10
    approved_commit_id: Mapped[str | None] = mapped_column(Text)
    residency_regions: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    created_at: Mapped[datetime] = created()
    submitted_at: Mapped[datetime | None] = ts()
    approved_at: Mapped[datetime | None] = ts()
    superseded_at: Mapped[datetime | None] = ts()


class ConfigEnvironment(Base):
    """What the pipeline gate checks for one config version and environment."""

    __tablename__ = "config_environments"
    __table_args__ = SCHEMA

    config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ct.agent_configs.config_id"), primary_key=True
    )
    environment: Mapped[Environment] = mapped_column(
        pg_enum(Environment, "environment"), primary_key=True
    )
    recorded_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    runtime: Mapped[Runtime] = mapped_column(pg_enum(Runtime, "runtime"), nullable=False)
    gcp_project: Mapped[str] = mapped_column(Text, nullable=False)
    service_account_email: Mapped[str] = mapped_column(Text, nullable=False)
    iam_roles: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    invoker_grants: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    litellm_key_secret_name: Mapped[str] = mapped_column(Text, nullable=False)
    litellm_key_alias: Mapped[str] = mapped_column(Text, nullable=False)
    budget: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    credentials_secret_name: Mapped[str | None] = mapped_column(Text)
    guardrail_names: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    cmek_key_name: Mapped[str | None] = mapped_column(Text)
    vpc_egress_setting: Mapped[str | None] = mapped_column(Text)
    in_vpcsc_perimeter: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    config_repo_folder: Mapped[str | None] = mapped_column(Text)
    recorded_at: Mapped[datetime] = created()
    # Additions (slice 2): roles the account holds on single resources, and the PE's
    # "done" at stage 8 / 12. The gate needs the record confirmed.
    iam_bindings: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    confirmed_at: Mapped[datetime | None] = ts()
    confirmed_by: Mapped[uuid.UUID | None] = fk("users.user_id")


# ----- Core: workflow --------------------------------------------------------


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = SCHEMA

    approval_id: Mapped[uuid.UUID] = pk()
    config_id: Mapped[uuid.UUID] = fk("agent_configs.config_id", nullable=False)
    approver_id: Mapped[uuid.UUID | None] = fk("users.user_id")
    eval_run_id: Mapped[uuid.UUID | None] = fk("eval_runs.eval_run_id")
    stage: Mapped[Stage] = mapped_column(pg_enum(Stage, "stage"), nullable=False)
    decision: Mapped[ApprovalDecision] = mapped_column(
        pg_enum(ApprovalDecision, "approval_decision"), nullable=False
    )
    decided_by_type: Mapped[DeciderType] = mapped_column(
        pg_enum(DeciderType, "decider_type"), nullable=False, default=DeciderType.USER
    )
    reason: Mapped[str | None] = mapped_column(Text)
    subject_hash: Mapped[str | None] = mapped_column(Text)  # addition: B5+B7 hash at 6a
    decided_at: Mapped[datetime] = created()


class Assignment(Base):
    """Who holds a role on one ticket (for example the developer at stage 5)."""

    __tablename__ = "assignments"
    __table_args__ = (
        Index(
            "uq_assignments_active",
            "ticket_id",
            "role_id",
            unique=True,
            postgresql_where=text("unassigned_at IS NULL"),
        ),
        SCHEMA,
    )

    assignment_id: Mapped[uuid.UUID] = pk()
    ticket_id: Mapped[uuid.UUID] = fk("tickets.ticket_id", nullable=False)
    role_id: Mapped[uuid.UUID] = fk("roles.role_id", nullable=False)
    user_id: Mapped[uuid.UUID] = fk("users.user_id", nullable=False)
    assigned_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    assigned_at: Mapped[datetime] = created()
    unassigned_at: Mapped[datetime | None] = ts()
    access_granted_at: Mapped[datetime | None] = ts()
    access_revoked_at: Mapped[datetime | None] = ts()


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = SCHEMA

    notification_id: Mapped[uuid.UUID] = pk()
    ticket_id: Mapped[uuid.UUID | None] = fk("tickets.ticket_id")
    recipient_user_id: Mapped[uuid.UUID | None] = fk("users.user_id")
    recipient_role_id: Mapped[uuid.UUID | None] = fk("roles.role_id")
    alert_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # FK: later slice
    event: Mapped[NotificationEvent] = mapped_column(
        pg_enum(NotificationEvent, "notification_event"), nullable=False
    )
    channel: Mapped[Channel] = mapped_column(
        pg_enum(Channel, "channel"), nullable=False, default=Channel.IN_APP
    )
    priority: Mapped[Priority] = mapped_column(
        pg_enum(Priority, "priority"), nullable=False, default=Priority.NORMAL
    )
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")  # addition
    sent_at: Mapped[datetime] = created()
    read_at: Mapped[datetime | None] = ts()


# ----- Config details (stages 6-6b) ------------------------------------------


class ConfigModel(Base):
    __tablename__ = "config_models"
    __table_args__ = SCHEMA

    config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ct.agent_configs.config_id"), primary_key=True
    )
    model_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ct.models.model_id"), primary_key=True
    )


class ConfigTool(Base):
    __tablename__ = "config_tools"
    __table_args__ = SCHEMA

    config_tool_id: Mapped[uuid.UUID] = pk()
    config_id: Mapped[uuid.UUID] = fk("agent_configs.config_id", nullable=False)
    registry_entry: Mapped[str | None] = mapped_column(Text)
    requested_tool_text: Mapped[str | None] = mapped_column(Text)
    access_mode: Mapped[ToolAccessMode] = mapped_column(
        pg_enum(ToolAccessMode, "tool_access_mode"), nullable=False
    )
    access_reason: Mapped[str | None] = mapped_column(Text)


class ConfigCalledAgent(Base):
    __tablename__ = "config_called_agents"
    __table_args__ = SCHEMA

    config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ct.agent_configs.config_id"), primary_key=True
    )
    called_ticket_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ct.tickets.ticket_id"), primary_key=True
    )


class ConfigDataSource(Base):
    __tablename__ = "config_data_sources"
    __table_args__ = SCHEMA

    data_source_id: Mapped[uuid.UUID] = pk()
    config_id: Mapped[uuid.UUID] = fk("agent_configs.config_id", nullable=False)
    source_name: Mapped[str] = mapped_column(Text, nullable=False)
    access_mode: Mapped[DataAccessMode] = mapped_column(
        pg_enum(DataAccessMode, "data_access_mode"), nullable=False
    )


class PrivilegeException(Base):
    """Exception register entry (section 4.5)."""

    __tablename__ = "exceptions"
    __table_args__ = SCHEMA

    exception_id: Mapped[uuid.UUID] = pk()
    ticket_id: Mapped[uuid.UUID] = fk("tickets.ticket_id", nullable=False)
    config_id: Mapped[uuid.UUID] = fk("agent_configs.config_id", nullable=False)
    owner_id: Mapped[uuid.UUID] = fk("users.user_id", nullable=False)
    decided_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    privilege: Mapped[str] = mapped_column(Text, nullable=False)
    justification: Mapped[str] = mapped_column(Text, nullable=False)
    duration: Mapped[str | None] = mapped_column(Text)
    conditions: Mapped[str | None] = mapped_column(Text)
    review_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[ExceptionStatus | None] = mapped_column(  # null until approved at 6b
        pg_enum(ExceptionStatus, "exception_status")
    )
    decided_at: Mapped[datetime | None] = ts()
    removed_at: Mapped[datetime | None] = ts()


# ----- Audit -----------------------------------------------------------------


class AuditLog(Base):
    """Append-only. Rows are written only by the ct.audit_row() trigger."""

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_ticket", "ticket_id", "changed_at"),
        Index("ix_audit_log_config", "config_id", "changed_at"),
        SCHEMA,
    )

    log_id: Mapped[uuid.UUID] = pk()
    ticket_id: Mapped[uuid.UUID | None] = fk("tickets.ticket_id")
    config_id: Mapped[uuid.UUID | None] = fk("agent_configs.config_id")
    changed_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    # Addition (demo mode): the real Admin who acted as changed_by.
    acted_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    # Addition (slice 2): the service account email when a pipeline or job changed the row.
    actor_principal: Mapped[str | None] = mapped_column(Text)
    table_name: Mapped[str] = mapped_column(Text, nullable=False)
    row_id: Mapped[str | None] = mapped_column(Text)
    action: Mapped[AuditAction] = mapped_column(
        pg_enum(AuditAction, "audit_action"), nullable=False
    )
    actor_type: Mapped[ActorType] = mapped_column(pg_enum(ActorType, "actor_type"), nullable=False)
    changes: Mapped[dict] = mapped_column(JSONB, nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()"), nullable=False
    )


# ----- Risk (stages 3-4) -------------------------------------------------------


class Questionnaire(Base):
    __tablename__ = "questionnaires"
    __table_args__ = (
        UniqueConstraint("version_number"),
        Index(
            "uq_questionnaires_one_active",
            "status",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        SCHEMA,
    )

    questionnaire_id: Mapped[uuid.UUID] = pk()
    version_number: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[QuestionnaireStatus] = mapped_column(
        pg_enum(QuestionnaireStatus, "questionnaire_status"), nullable=False
    )


class Question(Base):
    __tablename__ = "questions"
    __table_args__ = (UniqueConstraint("questionnaire_id", "question_number", "ai_type"), SCHEMA)

    question_id: Mapped[uuid.UUID] = pk()
    questionnaire_id: Mapped[uuid.UUID] = fk("questionnaires.questionnaire_id", nullable=False)
    question_number: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    section: Mapped[QuestionSection | None] = mapped_column(  # null for Q0 (setup)
        pg_enum(QuestionSection, "question_section")
    )
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    ai_type: Mapped[str | None] = mapped_column(Text)  # null = every AI type


class QuestionOption(Base):
    __tablename__ = "question_options"
    __table_args__ = (UniqueConstraint("question_id", "label"), SCHEMA)

    option_id: Mapped[uuid.UUID] = pk()
    question_id: Mapped[uuid.UUID] = fk("questions.question_id", nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)  # A / B / C
    option_text: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    is_tier2_trigger: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class RiskAssessment(Base):
    __tablename__ = "risk_assessments"
    __table_args__ = SCHEMA

    assessment_id: Mapped[uuid.UUID] = pk()
    config_id: Mapped[uuid.UUID] = fk("agent_configs.config_id", nullable=False)
    questionnaire_id: Mapped[uuid.UUID] = fk("questionnaires.questionnaire_id", nullable=False)
    submitted_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    finalised_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    business_score: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    tech_score: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    triggers_fired: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    computed_tier: Mapped[RiskTier | None] = mapped_column(pg_enum(RiskTier, "risk_tier"))
    final_tier: Mapped[RiskTier | None] = mapped_column(pg_enum(RiskTier, "risk_tier"))
    override_reason: Mapped[str | None] = mapped_column(Text)
    submitted_at: Mapped[datetime | None] = ts()
    finalised_at: Mapped[datetime | None] = ts()


class RiskAnswer(Base):
    __tablename__ = "risk_answers"
    __table_args__ = SCHEMA

    assessment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ct.risk_assessments.assessment_id"), primary_key=True
    )
    question_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ct.questions.question_id"), primary_key=True
    )
    option_id: Mapped[uuid.UUID] = fk("question_options.option_id", nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)


# ----- Deploy (stages 9, 11-12) and gate (section 4.1) ------------------------


class StagedCommit(Base):
    __tablename__ = "staged_commits"
    __table_args__ = (
        Index(
            "uq_staged_commits_current",
            "config_id",
            unique=True,
            postgresql_where=text("status IN ('staged', 'approved')"),
        ),
        SCHEMA,
    )

    staged_commit_id: Mapped[uuid.UUID] = pk()
    config_id: Mapped[uuid.UUID] = fk("agent_configs.config_id", nullable=False)
    recorded_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    approved_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    commit_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[StagedCommitStatus] = mapped_column(
        pg_enum(StagedCommitStatus, "staged_commit_status"), nullable=False
    )
    recorded_at: Mapped[datetime] = created()
    approved_for_production_at: Mapped[datetime | None] = ts()
    # Addition (slice 2): the image that passed staging; production must deploy it.
    staging_image_digest: Mapped[str | None] = mapped_column(Text)


class CommitCheck(Base):
    """Addition (slice 2): the build pipeline asked before it built (or reused) an image."""

    __tablename__ = "commit_checks"
    __table_args__ = SCHEMA

    check_id: Mapped[uuid.UUID] = pk()
    ticket_id: Mapped[uuid.UUID | None] = fk("tickets.ticket_id")
    config_id: Mapped[uuid.UUID | None] = fk("agent_configs.config_id")
    source_repo: Mapped[str] = mapped_column(Text, nullable=False)
    environment: Mapped[Environment] = mapped_column(
        pg_enum(Environment, "environment"), nullable=False
    )
    commit_id: Mapped[str] = mapped_column(Text, nullable=False)
    git_ref: Mapped[str | None] = mapped_column(Text)
    pipeline_run_id: Mapped[str | None] = mapped_column(Text)
    decision: Mapped[GateDecision] = mapped_column(
        pg_enum(GateDecision, "gate_decision"), nullable=False
    )
    mode: Mapped[str | None] = mapped_column(Text)  # build | reuse
    reason: Mapped[str | None] = mapped_column(Text)
    checks: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    image_digest: Mapped[str | None] = mapped_column(Text)  # production: the staging image
    requested_by_sa: Mapped[str | None] = mapped_column(Text)
    checked_at: Mapped[datetime] = created()


class BuildReport(Base):
    """An image the build pipeline reported, with the commit it was built from."""

    __tablename__ = "build_reports"
    __table_args__ = SCHEMA

    image_digest: Mapped[str] = mapped_column(Text, primary_key=True)
    repo: Mapped[str] = mapped_column(Text, nullable=False)
    commit_id: Mapped[str] = mapped_column(Text, nullable=False)
    image_tag: Mapped[str | None] = mapped_column(Text)
    pipeline_run_id: Mapped[str | None] = mapped_column(Text)
    built_at: Mapped[datetime] = created()
    # Additions (slice 2)
    commit_check_id: Mapped[uuid.UUID | None] = fk("commit_checks.check_id")
    eval_cases_uri: Mapped[str | None] = mapped_column(Text)
    eval_cases_sha256: Mapped[str | None] = mapped_column(Text)


class GateRequest(Base):
    __tablename__ = "gate_requests"
    __table_args__ = SCHEMA

    request_id: Mapped[uuid.UUID] = pk()
    config_id: Mapped[uuid.UUID | None] = fk("agent_configs.config_id")
    image_digest: Mapped[str | None] = mapped_column(
        Text, ForeignKey("ct.build_reports.image_digest")
    )
    environment: Mapped[Environment] = mapped_column(
        pg_enum(Environment, "environment"), nullable=False
    )
    pipeline_name: Mapped[str | None] = mapped_column(Text)
    config_repo_folder: Mapped[str | None] = mapped_column(Text)
    config_commit_id: Mapped[str | None] = mapped_column(Text)
    image_tag: Mapped[str | None] = mapped_column(Text)
    decision: Mapped[GateDecision] = mapped_column(
        pg_enum(GateDecision, "gate_decision"), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(Text)
    mismatch_details: Mapped[dict | None] = mapped_column(JSONB)
    deploy_token_hash: Mapped[str | None] = mapped_column(Text)
    requested_at: Mapped[datetime] = created()
    token_expires_at: Mapped[datetime | None] = ts()
    token_returned_at: Mapped[datetime | None] = ts()
    deploy_result: Mapped[DeployResult | None] = mapped_column(
        pg_enum(DeployResult, "deploy_result")
    )
    deploy_url: Mapped[str | None] = mapped_column(Text)
    request_payload: Mapped[dict] = mapped_column(JSONB, nullable=False)  # addition
    requested_by_sa: Mapped[str | None] = mapped_column(Text)  # addition
    idempotency_key: Mapped[str | None] = mapped_column(Text, unique=True)  # addition


# ----- Go-live -----------------------------------------------------------------


class SanityCheck(Base):
    """One row per check per run (Appendix 6)."""

    __tablename__ = "sanity_checks"
    __table_args__ = SCHEMA

    check_run_id: Mapped[uuid.UUID] = pk()
    config_id: Mapped[uuid.UUID] = fk("agent_configs.config_id", nullable=False)
    check_name: Mapped[str] = mapped_column(Text, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)
    run_at: Mapped[datetime] = created()
    # Additions (slice 2)
    release_id: Mapped[uuid.UUID | None] = fk("releases.release_id")
    result: Mapped[str] = mapped_column(Text, nullable=False)  # passed | failed | skipped
    evidence: Mapped[dict | None] = mapped_column(JSONB)


# ----- Releases and evals (slice 2) ----------------------------------------------


class Release(Base):
    """Addition: what happened after the gate said "allowed" (one per deploy token)."""

    __tablename__ = "releases"
    __table_args__ = SCHEMA

    release_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ct.gate_requests.request_id"), primary_key=True
    )
    config_id: Mapped[uuid.UUID] = fk("agent_configs.config_id", nullable=False)
    environment: Mapped[Environment] = mapped_column(
        pg_enum(Environment, "environment"), nullable=False
    )
    commit_id: Mapped[str] = mapped_column(Text, nullable=False)
    image_digest: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[ReleaseState] = mapped_column(
        pg_enum(ReleaseState, "release_state"), nullable=False
    )
    requested_by_sa: Mapped[str | None] = mapped_column(Text)
    service: Mapped[str | None] = mapped_column(Text)
    gcp_project: Mapped[str | None] = mapped_column(Text)
    region: Mapped[str | None] = mapped_column(Text)
    revision: Mapped[str | None] = mapped_column(Text)
    tag: Mapped[str | None] = mapped_column(Text)
    candidate_url: Mapped[str | None] = mapped_column(Text)
    previous_revision: Mapped[str | None] = mapped_column(Text)
    traffic_percent: Mapped[int | None] = mapped_column(SmallInteger)
    first_deploy: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    eval_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    sanity_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    switch_token_hash: Mapped[str | None] = mapped_column(Text)
    switch_token_expires_at: Mapped[datetime | None] = ts()
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created()
    state_changed_at: Mapped[datetime] = created()


class EvalRun(Base):
    """One eval of one release by the eval runner job."""

    __tablename__ = "eval_runs"
    __table_args__ = SCHEMA

    eval_run_id: Mapped[uuid.UUID] = pk()
    release_id: Mapped[uuid.UUID] = fk("releases.release_id", nullable=False)
    config_id: Mapped[uuid.UUID] = fk("agent_configs.config_id", nullable=False)
    phase: Mapped[EvalPhase] = mapped_column(pg_enum(EvalPhase, "eval_phase"), nullable=False)
    attempt: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)  # running | completed | error
    decision: Mapped[str | None] = mapped_column(Text)  # passed | failed | error
    cases_uri: Mapped[str | None] = mapped_column(Text)
    cases_sha256: Mapped[str | None] = mapped_column(Text)
    results_uri: Mapped[str | None] = mapped_column(Text)
    results_sha256: Mapped[str | None] = mapped_column(Text)
    total: Mapped[int | None] = mapped_column(SmallInteger)
    passed: Mapped[int | None] = mapped_column(SmallInteger)
    failed: Mapped[int | None] = mapped_column(SmallInteger)
    errors: Mapped[int | None] = mapped_column(SmallInteger)
    pass_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    threshold: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    judge_model: Mapped[str | None] = mapped_column(Text)
    observed_revision: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    requested_by_sa: Mapped[str | None] = mapped_column(Text)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime] = created()
    finished_at: Mapped[datetime | None] = ts()


class EvalScore(Base):
    """One test case of one eval run."""

    __tablename__ = "eval_scores"
    __table_args__ = SCHEMA

    eval_score_id: Mapped[uuid.UUID] = pk()
    eval_run_id: Mapped[uuid.UUID] = fk("eval_runs.eval_run_id", nullable=False)
    config_id: Mapped[uuid.UUID] = fk("agent_configs.config_id", nullable=False)
    case_id: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)  # pass | fail | error
    judge_score: Mapped[Decimal | None] = mapped_column(Numeric(4, 2))
    latency_ms: Mapped[int | None] = mapped_column(BigInteger)
    checks: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    error: Mapped[str | None] = mapped_column(Text)


class EnvironmentRecordProposal(Base):
    """Addition: values from terraform apply, waiting for the PE to use them (8 / 12)."""

    __tablename__ = "environment_record_proposals"
    __table_args__ = SCHEMA

    proposal_id: Mapped[uuid.UUID] = pk()
    ticket_id: Mapped[uuid.UUID] = fk("tickets.ticket_id", nullable=False)
    config_id: Mapped[uuid.UUID] = fk("agent_configs.config_id", nullable=False)
    environment: Mapped[Environment] = mapped_column(
        pg_enum(Environment, "environment"), nullable=False
    )
    record: Mapped[dict] = mapped_column(JSONB, nullable=False)
    terraform: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(Text, nullable=False)  # pending | used | replaced
    proposed_by_sa: Mapped[str | None] = mapped_column(Text)
    proposed_at: Mapped[datetime] = created()
    used_by: Mapped[uuid.UUID | None] = fk("users.user_id")
    used_at: Mapped[datetime | None] = ts()


# Primary-key columns per table, used by the audit trigger for row_id.
AUDIT_PK_COLUMNS: dict[str, list[str]] = {
    t.name: [c.name for c in t.primary_key.columns]
    for t in Base.metadata.sorted_tables
    if t.name != "audit_log"
}
