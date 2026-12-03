"""Role grants by Admins, second sign-off for privileged roles, access report (Appendix 9)."""

import csv
import io
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.enums import UserStatus
from app.domain import role_rules
from app.models import Role, User, UserRole
from app.services.common import ServiceError, now, role_id, user_roles


def _all_role_rows(db: Session, user_id: uuid.UUID) -> list[tuple[UserRole, str]]:
    return list(
        db.execute(
            select(UserRole, Role.name)
            .join(Role, Role.role_id == UserRole.role_id)
            .where(UserRole.user_id == user_id, UserRole.revoked_at.is_(None))
        ).all()
    )


def grant(db: Session, admin_id: uuid.UUID, target_id: uuid.UUID, role: str) -> UserRole:
    if db.get(User, target_id) is None:
        raise ServiceError(404, "not_found", "user not found")
    pending_or_active = frozenset(name for _, name in _all_role_rows(db, target_id))
    try:
        role_rules.check_grant(
            admin_id, user_roles(db, admin_id), target_id, role, pending_or_active
        )
    except role_rules.RoleRuleError as exc:
        raise ServiceError(422, "role_rule", str(exc)) from exc
    row = UserRole(user_id=target_id, role_id=role_id(db, role), assigned_by=admin_id)
    if not role_rules.needs_second_signoff(role):
        row.approved_by = admin_id
        row.approved_at = now()
    db.add(row)
    db.flush()
    return row


def revoke(db: Session, admin_id: uuid.UUID, target_id: uuid.UUID, role: str) -> None:
    try:
        role_rules.check_revoke(admin_id, user_roles(db, admin_id), target_id)
    except role_rules.RoleRuleError as exc:
        raise ServiceError(422, "role_rule", str(exc)) from exc
    for row, name in _all_role_rows(db, target_id):
        if name == role:
            row.revoked_at = now()
            db.flush()
            return
    raise ServiceError(404, "not_found", "the user does not hold this role")


def sign_off(db: Session, approver_id: uuid.UUID, user_role_id: uuid.UUID) -> UserRole:
    row = db.get(UserRole, user_role_id)
    if row is None or row.revoked_at is not None:
        raise ServiceError(404, "not_found", "role grant not found")
    if row.approved_at is not None:
        raise ServiceError(409, "already_approved", "this grant is already signed off")
    name = db.scalar(select(Role.name).where(Role.role_id == row.role_id))
    try:
        role_rules.check_signoff(
            approver_id,
            user_roles(db, approver_id),
            role_rules.PendingGrant(row.user_id, name, row.assigned_by),
        )
    except role_rules.RoleRuleError as exc:
        raise ServiceError(422, "role_rule", str(exc)) from exc
    row.approved_by = approver_id
    row.approved_at = now()
    db.flush()
    return row


def bootstrap_admin(db: Session, email: str, display_name: str | None = None) -> User:
    """First Admins from CT_BOOTSTRAP_ADMINS: no second sign-off (Appendix 9)."""
    user = db.scalar(select(User).where(User.email == email.lower()))
    if user is None:
        user = User(
            email=email.lower(),
            display_name=display_name or email.split("@")[0],
            status=UserStatus.ACTIVE,
            sign_in_allowed=True,
        )
        db.add(user)
        db.flush()
    if "admin" not in user_roles(db, user.user_id):
        db.add(UserRole(user_id=user.user_id, role_id=role_id(db, "admin"), approved_at=now()))
        db.flush()
    return user


def access_report_csv(db: Session) -> str:
    rows = db.execute(
        select(
            User.email,
            User.display_name,
            User.status,
            Role.name,
            UserRole.assigned_at,
            UserRole.approved_at,
            UserRole.approved_by,
        )
        .join(UserRole, UserRole.user_id == User.user_id)
        .join(Role, Role.role_id == UserRole.role_id)
        .where(UserRole.revoked_at.is_(None))
        .order_by(User.email, Role.name)
    ).all()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        [
            "email",
            "display_name",
            "status",
            "role",
            "assigned_at",
            "approved_at",
            "pending_second_signoff",
        ]
    )
    for email, name, status, role, assigned, approved, _ in rows:
        writer.writerow(
            [
                email,
                name,
                status.value,
                role,
                assigned.isoformat(),
                approved.isoformat() if approved else "",
                "yes" if not approved else "",
            ]
        )
    return out.getvalue()
