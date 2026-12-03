"""Shared service helpers: errors, role lookups, settings, notifications."""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.enums import NotificationEvent, Priority, Stage, UserStatus
from app.domain.residency import DEFAULT_POLICY
from app.domain.risk import DEFAULT_RULES
from app.domain.stages import DEVELOPER_STAGES, OWNER_STAGES, STAGE_LABELS, STAGE_ROLE, RoleCode
from app.models import (
    Assignment,
    Notification,
    Role,
    Setting,
    Ticket,
    User,
    UserRole,
)


class ServiceError(Exception):
    def __init__(
        self, status: int, code: str, message: str, errors: list[dict] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.errors = errors or []


def now() -> datetime:
    return datetime.now(UTC)


def not_found(what: str) -> ServiceError:
    return ServiceError(404, "not_found", f"{what} not found")


# ----- settings --------------------------------------------------------------

SETTING_DEFAULTS: dict[str, Any] = {
    "residency": DEFAULT_POLICY,
    "risk_rules": DEFAULT_RULES,
    "default_budgets": {"dev": None, "production": None, "currency": "IDR", "period": "monthly"},
    "sod_strict_provisioning": False,
    # Stand-in for Agent Registry until it is connected (B3 pick list).
    "registry_catalog": [],
    # Slice 2: which checks run after a deploy. Off = the release skips that job:
    # staging moves 9 -> 10 after the deploy; production goes from 0 % to the switch.
    "release_checks": {"eval": True, "sanity": True},
    # Slice 2: eval gate after each deploy (example value 95 %, every tier).
    "quality_threshold": {
        env: {"tier_0": 0.95, "tier_1": 0.95, "tier_2": 0.95} for env in ("staging", "production")
    },
    "eval_rules": {
        "min_cases": 5,
        "max_error_rate": 0.1,
        "deadline_minutes": 30,
        "judge_model": "gemini-3.5-flash-sg",
    },
    # Slice 2: real sanity checks before the production traffic switch.
    "sanity_rules": {
        "required": ["no_direct_model_access", "gateway_routing", "guardrails", "traces"],
        "vertex_permissions": ["aiplatform.endpoints.predict"],
        "min_calls": 1,
        "trace_wait_seconds": 300,
        "model_armor_template": "",
        "model_armor_location": "asia-southeast1",
    },
    # Slice 2: the build pipeline must ask (commit check) before it reports a build.
    "require_commit_check": True,
}


def get_setting(db: Session, key: str) -> Any:
    row = db.get(Setting, key)
    if row is not None:
        return row.setting_value
    return SETTING_DEFAULTS.get(key)


# ----- roles -----------------------------------------------------------------


def role_id(db: Session, code: str | RoleCode) -> uuid.UUID:
    rid = db.scalar(select(Role.role_id).where(Role.name == str(code)))
    if rid is None:
        raise ServiceError(500, "missing_role", f"role {code} is not seeded")
    return rid


def user_roles(db: Session, user_id: uuid.UUID) -> frozenset[str]:
    rows = db.scalars(
        select(Role.name)
        .join(UserRole, UserRole.role_id == Role.role_id)
        .where(
            UserRole.user_id == user_id,
            UserRole.revoked_at.is_(None),
            UserRole.approved_at.is_not(None),
        )
    )
    return frozenset(rows)


def users_with_role(db: Session, code: str | RoleCode) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(UserRole.user_id)
            .join(Role, Role.role_id == UserRole.role_id)
            .join(User, User.user_id == UserRole.user_id)
            .where(
                Role.name == str(code),
                UserRole.revoked_at.is_(None),
                UserRole.approved_at.is_not(None),
                User.status == UserStatus.ACTIVE,
            )
        )
    )


def active_assignments(db: Session, ticket_id: uuid.UUID) -> dict[str, Assignment]:
    rows = db.execute(
        select(Role.name, Assignment)
        .join(Role, Role.role_id == Assignment.role_id)
        .where(Assignment.ticket_id == ticket_id, Assignment.unassigned_at.is_(None))
    ).all()
    return {name: a for name, a in rows}


def developer_id(db: Session, ticket_id: uuid.UUID) -> uuid.UUID | None:
    a = active_assignments(db, ticket_id).get(RoleCode.DEVELOPER.value)
    return a.user_id if a else None


def stage_actors(db: Session, ticket: Ticket, stage: Stage) -> list[uuid.UUID]:
    """Users expected to act at a stage (for stage_assigned notifications)."""
    if stage in OWNER_STAGES:
        return [ticket.owner_id]
    role = STAGE_ROLE[stage]
    assignments = active_assignments(db, ticket.ticket_id)
    if stage in DEVELOPER_STAGES:
        dev = assignments.get(RoleCode.DEVELOPER.value)
        return [dev.user_id] if dev else []
    if role.value in assignments:
        return [assignments[role.value].user_id]
    return users_with_role(db, role)


# ----- notifications (in-app now; email through the same path later) --------


def notify(
    db: Session,
    event: NotificationEvent,
    ticket: Ticket | None,
    recipients: Iterable[uuid.UUID | None],
    message: str,
    priority: Priority = Priority.NORMAL,
) -> None:
    seen: set[uuid.UUID] = set()
    for user_id in recipients:
        if user_id is None or user_id in seen:
            continue
        seen.add(user_id)
        db.add(
            Notification(
                ticket_id=ticket.ticket_id if ticket else None,
                recipient_user_id=user_id,
                event=event,
                priority=priority,
                message=message,
            )
        )


def ticket_ref(ticket: Ticket) -> str:
    return f"CT-{ticket.ticket_number} {ticket.title}"


def notify_stage_assigned(db: Session, ticket: Ticket) -> None:
    stage = ticket.current_stage
    if stage is None:
        return
    notify(
        db,
        NotificationEvent.STAGE_ASSIGNED,
        ticket,
        stage_actors(db, ticket, stage),
        f"{ticket_ref(ticket)} is waiting for you at stage {stage.value} ({STAGE_LABELS[stage]}).",
    )
