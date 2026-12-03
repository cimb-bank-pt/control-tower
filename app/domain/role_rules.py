"""Rules for granting roles (Appendix 9: separation of duties, privileged roles)."""

import uuid
from dataclasses import dataclass

from app.domain.stages import APPROVER_ROLES, PRIVILEGED_ROLES, RoleCode


class RoleRuleError(ValueError):
    pass


@dataclass(frozen=True)
class PendingGrant:
    user_id: uuid.UUID
    role: str
    assigned_by: uuid.UUID | None


def needs_second_signoff(role: str) -> bool:
    return role in {r.value for r in PRIVILEGED_ROLES}


def check_grant(
    granter_id: uuid.UUID,
    granter_roles: frozenset[str],
    target_id: uuid.UUID,
    role: str,
    target_roles: frozenset[str],
) -> None:
    if RoleCode.ADMIN.value not in granter_roles:
        raise RoleRuleError("only an Admin assigns roles")
    if granter_id == target_id:
        raise RoleRuleError("nobody can change their own roles")
    if role not in {r.value for r in RoleCode}:
        raise RoleRuleError(f"unknown role '{role}'")
    if role in target_roles:
        raise RoleRuleError("the user already holds this role")
    approver = {r.value for r in APPROVER_ROLES}
    if role == RoleCode.ADMIN.value and target_roles & approver:
        raise RoleRuleError("an Admin may not hold a role that approves tickets")
    if role in approver and RoleCode.ADMIN.value in target_roles:
        raise RoleRuleError("an Admin may not hold a role that approves tickets")


def check_revoke(
    granter_id: uuid.UUID, granter_roles: frozenset[str], target_id: uuid.UUID
) -> None:
    if RoleCode.ADMIN.value not in granter_roles:
        raise RoleRuleError("only an Admin removes roles")
    if granter_id == target_id:
        raise RoleRuleError("nobody can change their own roles")


def check_signoff(
    approver_id: uuid.UUID, approver_roles: frozenset[str], grant: PendingGrant
) -> None:
    if not approver_roles & {RoleCode.ADMIN.value, RoleCode.AI_GOVERNANCE.value}:
        raise RoleRuleError("a second sign-off needs another Admin or AI Governance")
    if approver_id == grant.assigned_by:
        raise RoleRuleError("the person who granted the role cannot sign it off")
    if approver_id == grant.user_id:
        raise RoleRuleError("nobody can sign off their own role")
