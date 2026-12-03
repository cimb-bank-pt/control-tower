"""Who may act on a ticket stage (Appendix 9: roles, assignment, separation of duties).

Pure: the same function decides server-side permission and the buttons the UI shows.
"""

import uuid
from dataclasses import dataclass, field

from app.db.enums import Stage, TicketStatus
from app.domain.stages import (
    APPROVAL_STAGES,
    DEVELOPER_STAGES,
    OWNER_STAGES,
    PROVISIONING_STAGES,
    ROLE_LABELS,
    STAGE_ROLE,
    RoleCode,
)


@dataclass(frozen=True)
class ActorFacts:
    user_id: uuid.UUID
    roles: frozenset[str]


@dataclass(frozen=True)
class TicketFacts:
    status: TicketStatus
    current_stage: Stage | None
    owner_id: uuid.UUID
    raised_by: uuid.UUID
    developer_id: uuid.UUID | None = None
    submitted_by: uuid.UUID | None = None
    commit_recorded_by: uuid.UUID | None = None
    # Active per-ticket assignments: role code -> user id.
    assignments: dict[str, uuid.UUID] = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    code: str = "ok"
    message: str = ""


DENY_CLOSED = {TicketStatus.REJECTED, TicketStatus.DECOMMISSIONED}


def can_act(
    actor: ActorFacts,
    ticket: TicketFacts,
    stage: Stage,
    sod_strict_provisioning: bool = False,
) -> Decision:
    # A live agent has an open step only while a new version is in progress (doc 3.4).
    live_and_idle = ticket.status == TicketStatus.LIVE and ticket.current_stage is None
    if ticket.status in DENY_CLOSED or live_and_idle:
        return Decision(
            False, "ticket_closed", f"This agent is {ticket.status.value}; no step is open."
        )
    if ticket.current_stage != stage:
        return Decision(
            False, "stale_stage", "This agent has moved to another step. Reload the page."
        )

    role = STAGE_ROLE[stage]
    if role.value not in actor.roles:
        return Decision(False, "missing_role", f"Only a {ROLE_LABELS[role]} can do this step.")

    if stage in OWNER_STAGES and actor.user_id != ticket.owner_id:
        return Decision(False, "not_owner", "Only this agent's Idea Owner can do this step.")

    if stage in DEVELOPER_STAGES and actor.user_id != ticket.developer_id:
        return Decision(
            False, "not_assigned", "Only the developer chosen for this agent can do this step."
        )

    assigned = ticket.assignments.get(role.value)
    if (
        stage not in OWNER_STAGES
        and stage not in DEVELOPER_STAGES
        and assigned is not None
        and actor.user_id != assigned
    ):
        return Decision(False, "not_assigned", "Another person is named for this step.")

    if stage in APPROVAL_STAGES:
        if RoleCode.ADMIN.value in actor.roles:
            return Decision(False, "sod_admin", "Admins do not approve agents.")
        conflicts = {
            ticket.owner_id: "You cannot approve an agent you own.",
            ticket.raised_by: "You cannot approve an agent you raised.",
            ticket.developer_id: "You cannot approve an agent you build.",
            ticket.submitted_by: "You cannot approve answers you submitted.",
            ticket.commit_recorded_by: "You cannot approve a version you sent to testing.",
        }
        reason = conflicts.get(actor.user_id)
        if reason:
            return Decision(False, "sod_violation", reason)

    if (
        sod_strict_provisioning
        and stage in PROVISIONING_STAGES
        and actor.user_id in {ticket.owner_id, ticket.developer_id}
    ):
        return Decision(False, "sod_violation", "The owner or developer cannot do this step.")

    return Decision(True)
