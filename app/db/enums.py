"""PostgreSQL enum types, exactly as listed in Appendix 8 of the design doc.

Members are stored by VALUE (for example Stage.S6A -> '6a').
"""

import enum

from sqlalchemy import Enum as SAEnum


class TicketStatus(enum.StrEnum):
    IDEA = "idea"
    IN_REVIEW = "in_review"
    LIVE = "live"
    DECOMMISSIONING = "decommissioning"
    DECOMMISSIONED = "decommissioned"
    REJECTED = "rejected"


class ConfigStatus(enum.StrEnum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    STAGED = "staged"
    LIVE = "live"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


class ChangeType(enum.StrEnum):
    ONBOARDING = "onboarding"
    CHANGE = "change"
    CONFIG_ONLY = "config_only"


class Stage(enum.StrEnum):
    S1 = "1"
    S2 = "2"
    S3 = "3"
    S4 = "4"
    S5 = "5"
    S6 = "6"
    S6A = "6a"
    S6B = "6b"
    S7 = "7"
    S8 = "8"
    S9 = "9"
    S10 = "10"
    S10A = "10a"
    S11 = "11"
    S12 = "12"
    D1 = "D1"
    D2 = "D2"
    D3 = "D3"
    D4 = "D4"
    D5 = "D5"


class RiskTier(enum.StrEnum):
    TIER_0 = "tier_0"
    TIER_1 = "tier_1"
    TIER_2 = "tier_2"


class PersonalDataLevel(enum.StrEnum):
    NONE = "none"
    GENERAL = "general"
    SENSITIVE = "sensitive"


class Environment(enum.StrEnum):
    STAGING = "staging"
    PRODUCTION = "production"


class ApprovalDecision(enum.StrEnum):
    APPROVED = "approved"
    RETURNED = "returned"
    REJECTED = "rejected"


class DeciderType(enum.StrEnum):
    USER = "user"
    SYSTEM = "system"


class NotificationEvent(enum.StrEnum):
    STAGE_ASSIGNED = "stage_assigned"
    TICKET_RETURNED = "ticket_returned"
    TICKET_APPROVED = "ticket_approved"
    TICKET_REJECTED = "ticket_rejected"
    SANITY_CHECK_FAILED = "sanity_check_failed"
    DEPLOY_BLOCKED = "deploy_blocked"
    EVAL_FAILED = "eval_failed"  # addition (slice 2)
    EVAL_ERROR = "eval_error"  # addition (slice 2)
    EXCEPTION_REVIEW_DUE = "exception_review_due"
    DECOMMISSION_REQUESTED = "decommission_requested"
    ALERT = "alert"


class Channel(enum.StrEnum):
    IN_APP = "in_app"
    EMAIL = "email"


class Priority(enum.StrEnum):
    NORMAL = "normal"
    URGENT = "urgent"


class AlertStatus(enum.StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"


class Pane(enum.StrEnum):
    SECURITY = "security"
    FINANCE = "finance"
    RISK = "risk"
    REGULATOR = "regulator"


class AlertSource(enum.StrEnum):
    BIGQUERY = "bigquery"
    LITELLM = "litellm"
    CONTROL_TOWER = "control_tower"


class ToolAccessMode(enum.StrEnum):
    USER_OAUTH = "user_oauth"
    AGENT_IDENTITY = "agent_identity"


class DataAccessMode(enum.StrEnum):
    READ = "read"
    WRITE = "write"


class ExceptionStatus(enum.StrEnum):
    ACTIVE = "active"
    REMOVED = "removed"


class AuditAction(enum.StrEnum):
    INSERT = "insert"
    UPDATE = "update"
    DELETE = "delete"


class ActorType(enum.StrEnum):
    USER = "user"
    PIPELINE = "pipeline"
    SCHEDULED_JOB = "scheduled_job"


class QuestionnaireStatus(enum.StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    RETIRED = "retired"


class QuestionSection(enum.StrEnum):
    BUSINESS = "business"
    TECHNICAL = "technical"


class StagedCommitStatus(enum.StrEnum):
    STAGED = "staged"
    APPROVED = "approved"
    SUPERSEDED = "superseded"


class GateDecision(enum.StrEnum):
    ALLOWED = "allowed"
    BLOCKED = "blocked"


class DeployResult(enum.StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class EvalPhase(enum.StrEnum):
    STAGING = "staging"
    PAIRWISE = "pairwise"
    PRODUCTION = "production"


class QualitySettingType(enum.StrEnum):
    THRESHOLD = "threshold"
    PAIRWISE = "pairwise"
    SAMPLING_RATE = "sampling_rate"


class UserStatus(enum.StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class DecommissionStep(enum.StrEnum):
    D1 = "D1"
    D2 = "D2"
    D3 = "D3"
    D4 = "D4"
    D5 = "D5"


class ReleaseState(enum.StrEnum):
    """Addition (slice 2): one deploy's path after the gate said allowed."""

    DEPLOY_FAILED = "deploy_failed"
    AWAITING_EVAL = "awaiting_eval"
    EVAL_RUNNING = "eval_running"
    EVAL_FAILED = "eval_failed"
    EVAL_ERROR = "eval_error"
    AWAITING_SANITY = "awaiting_sanity"
    SANITY_RUNNING = "sanity_running"
    SANITY_FAILED = "sanity_failed"
    AWAITING_SWITCH = "awaiting_switch"
    SWITCH_FAILED = "switch_failed"
    COMPLETED = "completed"
    SUPERSEDED = "superseded"


class Runtime(enum.StrEnum):
    CLOUD_RUN = "cloud_run"
    AGENT_RUNTIME = "agent_runtime"
    GKE = "gke"


def pg_enum(py_enum: type[enum.Enum], name: str) -> SAEnum:
    """SQLAlchemy column type bound to an existing PostgreSQL enum type."""
    return SAEnum(
        py_enum,
        name=name,
        schema="ct",
        values_callable=lambda members: [m.value for m in members],
        create_type=False,
        validate_strings=True,
    )
