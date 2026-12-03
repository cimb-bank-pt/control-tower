"""UI API (/api/v1). Every route needs a signed-in user; writes need X-CT-Client: web."""

import uuid

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.auth.principal import UserPrincipal, current_user, require_role
from app.config import get_settings
from app.db.enums import Environment, Stage, UserStatus
from app.db.session import get_db
from app.domain.stages import ROLE_LABELS, STAGE_LABELS, STAGE_ROLE, RoleCode
from app.models import BusinessUnit, Model, Notification, Role, Setting, User, UserRole
from app.services import (
    build_svc,
    env_svc,
    risk_svc,
    roles_svc,
    tickets_svc,
    workflow,
)
from app.services.common import SETTING_DEFAULTS, ServiceError, get_setting, now, user_roles
from app.services.sign_in_access import SignInAccessError, get_sign_in_access, member_for

router = APIRouter(prefix="/api/v1")

# Which role may edit which setting (Admins manage settings; AI Governance sets
# the tier rules: residency per tier and the risk rules).
SETTING_EDITORS = {
    "residency": RoleCode.AI_GOVERNANCE,
    "risk_rules": RoleCode.AI_GOVERNANCE,
    "default_budgets": RoleCode.ADMIN,
    "sod_strict_provisioning": RoleCode.ADMIN,
    "registry_catalog": RoleCode.ADMIN,
    "release_checks": RoleCode.ADMIN,
    "quality_threshold": RoleCode.AI_GOVERNANCE,
    "eval_rules": RoleCode.AI_GOVERNANCE,
    "sanity_rules": RoleCode.ADMIN,
    "require_commit_check": RoleCode.ADMIN,
}


# ----- session and reference data ---------------------------------------------


@router.get("/me")
def me(p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)):
    pending = db.scalars(
        select(Role.name)
        .join(UserRole, UserRole.role_id == Role.role_id)
        .where(
            UserRole.user_id == p.user_id,
            UserRole.revoked_at.is_(None),
            UserRole.approved_at.is_(None),
        )
    ).all()
    return {
        "user": {
            "user_id": p.user.user_id,
            "email": p.user.email,
            "display_name": p.user.display_name,
        },
        "roles": sorted(p.roles),
        "pending_roles": sorted(pending),
        "dev_auth": get_settings().dev_auth,
        "act_as": _act_as_info(db, p),
    }


def _act_as_info(db: Session, p: UserPrincipal) -> dict:
    """Demo mode: may the real person act as demo people, and are they doing it now?"""
    settings = get_settings()
    real = p.acted_by or p.user
    available = settings.act_as and "admin" in user_roles(db, real.user_id)
    return {
        "available": bool(available),
        "domain": settings.act_as_domain if available else None,
        "real_user": (
            {"user_id": real.user_id, "email": real.email, "display_name": real.display_name}
            if p.acted_by
            else None
        ),
    }


@router.get("/reference")
def reference(p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)):
    return {
        "business_units": [
            {"business_unit_id": b.business_unit_id, "name": b.name, "is_sharia": b.is_sharia}
            for b in db.scalars(select(BusinessUnit).order_by(BusinessUnit.name))
        ],
        "models": [
            {"model_id": m.model_id, "name": m.name, "region": m.region, "is_onshore": m.is_onshore}
            for m in db.scalars(select(Model).order_by(Model.name))
        ],
        "roles": [{"code": r.value, "label": ROLE_LABELS[r]} for r in RoleCode],
        "stages": [
            {"stage": s.value, "label": label, "role": STAGE_ROLE[s].value}
            for s, label in STAGE_LABELS.items()
        ],
        "registry_catalog": get_setting(db, "registry_catalog"),
        "residency": get_setting(db, "residency"),
        "default_budgets": get_setting(db, "default_budgets"),
    }


@router.get("/users")
def users(
    role: str | None = None,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    stmt = select(User).where(User.status == UserStatus.ACTIVE).order_by(User.display_name)
    if role:
        stmt = (
            stmt.join(UserRole, UserRole.user_id == User.user_id)
            .join(Role, Role.role_id == UserRole.role_id)
            .where(
                Role.name == role, UserRole.revoked_at.is_(None), UserRole.approved_at.is_not(None)
            )
        )
    people = list(db.scalars(stmt))
    held: dict = {}
    for user_id, name in db.execute(
        select(UserRole.user_id, Role.name)
        .join(Role, Role.role_id == UserRole.role_id)
        .where(
            UserRole.user_id.in_([u.user_id for u in people]),
            UserRole.revoked_at.is_(None),
            UserRole.approved_at.is_not(None),
        )
    ):
        held.setdefault(user_id, []).append(name)
    return [
        {
            "user_id": u.user_id,
            "email": u.email,
            "display_name": u.display_name,
            "roles": sorted(held.get(u.user_id, [])),
        }
        for u in people
    ]


# ----- tickets ------------------------------------------------------------------


@router.get("/tickets")
def list_tickets(
    scope: str = Query("all", pattern="^(all|mine|actionable)$"),
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    return tickets_svc.list_tickets(db, p.user_id, scope)


@router.post("/tickets", status_code=201)
def create_ticket(
    body: tickets_svc.TicketIn,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    ticket = tickets_svc.create(db, p.user_id, body)
    db.commit()
    return tickets_svc.detail(db, p.user_id, ticket.ticket_id)


@router.get("/tickets/{ticket_id}")
def get_ticket(
    ticket_id: uuid.UUID, p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)
):
    return tickets_svc.detail(db, p.user_id, ticket_id)


@router.patch("/tickets/{ticket_id}")
def patch_ticket(
    ticket_id: uuid.UUID,
    body: tickets_svc.TicketPatch,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    tickets_svc.patch(db, p.user_id, ticket_id, body)
    db.commit()
    return tickets_svc.detail(db, p.user_id, ticket_id)


class ActionBody(BaseModel):
    stage: Stage
    action: str
    expected_stage: Stage
    reason: str | None = None
    return_to: Stage | None = None
    data: dict = Field(default_factory=dict)


@router.post("/tickets/{ticket_id}/actions")
def ticket_action(
    ticket_id: uuid.UUID,
    body: ActionBody,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    workflow.perform(db, p.user_id, ticket_id, workflow.ActionIn(**body.model_dump()))
    db.commit()
    return tickets_svc.detail(db, p.user_id, ticket_id)


class VersionBody(BaseModel):
    reason: str = ""


@router.post("/tickets/{ticket_id}/versions")
def start_version(
    ticket_id: uuid.UUID,
    body: VersionBody,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Doc 3.4: a change to a live agent is a new version on the same ticket."""
    workflow.start_version(db, p.user_id, ticket_id, body.reason)
    db.commit()
    return tickets_svc.detail(db, p.user_id, ticket_id)


@router.get("/tickets/{ticket_id}/audit")
def ticket_audit(
    ticket_id: uuid.UUID, p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)
):
    workflow.load_ticket(db, ticket_id)
    return tickets_svc.audit_trail(db, ticket_id)


class AssignmentBody(BaseModel):
    user_id: uuid.UUID | None = None


@router.put("/tickets/{ticket_id}/assignments/{role}")
def set_assignment(
    ticket_id: uuid.UUID,
    role: str,
    body: AssignmentBody,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    ticket = workflow.load_ticket(db, ticket_id, lock=True)
    workflow.set_assignment(db, p.user_id, ticket, role, body.user_id)
    db.commit()
    return tickets_svc.detail(db, p.user_id, ticket_id)


# ----- risk (stage 3) ------------------------------------------------------------


@router.get("/questionnaire")
def questionnaire(p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)):
    return risk_svc.questionnaire_payload(db, risk_svc.active_questionnaire(db))


class RiskAnswersBody(BaseModel):
    option_ids: list[uuid.UUID]


@router.put("/tickets/{ticket_id}/risk-answers")
def put_risk_answers(
    ticket_id: uuid.UUID,
    body: RiskAnswersBody,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    ticket = workflow.load_ticket(db, ticket_id, lock=True)
    workflow.require_can_act(db, p.user_id, ticket, Stage.S3)
    config = workflow.open_config(db, ticket)
    risk_svc.save_answers(db, config, body.option_ids)
    db.commit()
    return tickets_svc.detail(db, p.user_id, ticket_id)


@router.post("/risk/preview")
def risk_preview(
    body: RiskAnswersBody, p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)
):
    q = risk_svc.active_questionnaire(db)
    _, index = risk_svc.spec_for(db, q.questionnaire_id)
    answers: dict[int, str] = {}
    for oid in body.option_ids:
        if oid not in index:
            raise ServiceError(422, "validation", "Choose answers from the list.")
        number, _ai_type, label = index[oid]
        answers[number] = label
    r = risk_svc.preview(db, answers)
    return {
        "ai_type": r.ai_type,
        "business_score": r.business_score,
        "business_rating": r.business_rating,
        "tech_score": r.tech_score,
        "tech_rating": r.tech_rating,
        "triggers_fired": r.triggers_fired,
        "matrix_tier": r.matrix_tier.value,
        "tier0_guard_failed": r.tier0_guard_failed,
        "computed_tier": r.computed_tier.value,
    }


# ----- build (stage 6) ------------------------------------------------------------


@router.put("/tickets/{ticket_id}/build")
def put_build(
    ticket_id: uuid.UUID,
    body: build_svc.BuildDraft,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    ticket = workflow.load_ticket(db, ticket_id, lock=True)
    workflow.require_can_act(db, p.user_id, ticket, Stage.S6)
    build_svc.save_draft(db, ticket, workflow.open_config(db, ticket), body)
    db.commit()
    return tickets_svc.detail(db, p.user_id, ticket_id)


@router.post("/tickets/{ticket_id}/solution-doc")
async def upload_solution_doc(
    ticket_id: uuid.UUID,
    file: UploadFile = File(...),
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    data = await file.read(get_settings().max_upload_bytes + 1)
    ticket = workflow.load_ticket(db, ticket_id, lock=True)
    workflow.require_can_act(db, p.user_id, ticket, Stage.S6)
    config = workflow.open_config(db, ticket)
    config.solution_doc_ref = build_svc.store_solution_doc(
        config, file.filename or "", file.content_type or "", data
    )
    db.commit()
    return tickets_svc.detail(db, p.user_id, ticket_id)


# ----- environments (stages 8 and 12) ------------------------------------------------


@router.put("/tickets/{ticket_id}/environments/{environment}")
def put_environment(
    ticket_id: uuid.UUID,
    environment: Environment,
    body: env_svc.EnvironmentIn,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    ticket = workflow.load_ticket(db, ticket_id, lock=True)
    stage = Stage.S8 if environment == Environment.STAGING else Stage.S12
    workflow.require_can_act(db, p.user_id, ticket, stage)
    env_svc.save(db, ticket, workflow.open_config(db, ticket), environment, body, p.user_id)
    db.commit()
    return tickets_svc.detail(db, p.user_id, ticket_id)


# ----- notifications ---------------------------------------------------------------


@router.get("/notifications")
def notifications(
    unread: bool = False,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    stmt = (
        select(Notification)
        .where(Notification.recipient_user_id == p.user_id)
        .order_by(Notification.sent_at.desc())
        .limit(200)
    )
    if unread:
        stmt = stmt.where(Notification.read_at.is_(None))
    return [
        {
            "notification_id": n.notification_id,
            "ticket_id": n.ticket_id,
            "event": n.event.value,
            "priority": n.priority.value,
            "message": n.message,
            "sent_at": n.sent_at,
            "read_at": n.read_at,
        }
        for n in db.scalars(stmt)
    ]


@router.get("/notifications/unread-count")
def unread_count(p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)):
    count = db.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.recipient_user_id == p.user_id, Notification.read_at.is_(None))
    )
    return {"unread": count}


@router.post("/notifications/{notification_id}/read")
def mark_read(
    notification_id: uuid.UUID,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    db.execute(
        update(Notification)
        .where(
            Notification.notification_id == notification_id,
            Notification.recipient_user_id == p.user_id,
            Notification.read_at.is_(None),
        )
        .values(read_at=now())
    )
    db.commit()
    return {"ok": True}


@router.post("/notifications/read-all")
def mark_all_read(p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)):
    db.execute(
        update(Notification)
        .where(Notification.recipient_user_id == p.user_id, Notification.read_at.is_(None))
        .values(read_at=now())
    )
    db.commit()
    return {"ok": True}


# ----- admin -------------------------------------------------------------------------


def _iap_members() -> tuple[set[str] | None, str | None]:
    """Live IAP members (None when not managed or not readable) and the error, if any."""
    access = get_sign_in_access()
    if not access.managed:
        return None, None
    try:
        return access.members(), None
    except SignInAccessError as exc:
        return None, str(exc)


def _apply_sign_in(user: User, allowed: bool) -> None:
    """Change IAP first; record the decision only when IAP accepted it."""
    access = get_sign_in_access()
    try:
        (access.allow if allowed else access.remove)(user.email)
    except SignInAccessError as exc:
        raise ServiceError(502, "iap_error", f"IAP did not accept the change. {exc}") from exc
    user.sign_in_allowed = allowed


def _user_with_roles(db: Session, user: User, iap_members: set[str] | None = None) -> dict:
    rows = db.execute(
        select(UserRole, Role.name)
        .join(Role, Role.role_id == UserRole.role_id)
        .where(UserRole.user_id == user.user_id, UserRole.revoked_at.is_(None))
    ).all()
    return {
        "user_id": user.user_id,
        "email": user.email,
        "display_name": user.display_name,
        "status": user.status.value,
        "sign_in": {
            "allowed": user.sign_in_allowed,
            "in_iap": None if iap_members is None else member_for(user.email) in iap_members,
        },
        "roles": [
            {
                "user_role_id": ur.user_role_id,
                "role": name,
                "approved": ur.approved_at is not None,
                "assigned_by": ur.assigned_by,
                "assigned_at": ur.assigned_at,
            }
            for ur, name in rows
        ],
    }


@router.get("/admin/users")
def admin_users(p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)):
    require_role(p, RoleCode.ADMIN.value, RoleCode.AI_GOVERNANCE.value)
    members, _ = _iap_members()
    return [_user_with_roles(db, u, members) for u in db.scalars(select(User).order_by(User.email))]


@router.get("/admin/sign-in-access")
def admin_sign_in_access(p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)):
    """Is sign-in access applied to IAP here, and who has IAP access but no account?"""
    require_role(p, RoleCode.ADMIN.value, RoleCode.AI_GOVERNANCE.value)
    access = get_sign_in_access()
    members, error = _iap_members()
    known = {member_for(e) for e in db.scalars(select(User.email))}
    return {
        "managed": access.managed,
        "resource": get_settings().iap_resource or None,
        "error": error,
        "outside_members": sorted((members or set()) - known),
    }


class NewUserBody(BaseModel):
    email: str = Field(min_length=3)
    display_name: str = Field(min_length=1)
    allow_sign_in: bool = True


@router.post("/admin/users", status_code=201)
def admin_create_user(
    body: NewUserBody, p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)
):
    require_role(p, RoleCode.ADMIN.value)
    if db.scalar(select(User).where(func.lower(User.email) == body.email.lower())):
        raise ServiceError(409, "conflict", "A person with this email already exists.")
    user = User(email=body.email.lower(), display_name=body.display_name, status=UserStatus.ACTIVE)
    db.add(user)
    if body.allow_sign_in:
        _apply_sign_in(user, True)
    db.commit()
    return _user_with_roles(db, user)


class UserStatusBody(BaseModel):
    status: UserStatus


@router.patch("/admin/users/{user_id}")
def admin_user_status(
    user_id: uuid.UUID,
    body: UserStatusBody,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    require_role(p, RoleCode.ADMIN.value)
    if user_id == p.user_id:
        raise ServiceError(422, "role_rule", "You cannot change your own account.")
    user = db.get(User, user_id)
    if user is None:
        raise ServiceError(404, "not_found", "This person does not exist.")
    if body.status != user.status:
        # Turning an account off also takes away sign-in; turning it on gives it back.
        _apply_sign_in(user, body.status == UserStatus.ACTIVE)
    user.status = body.status
    db.commit()
    return _user_with_roles(db, user)


class SignInBody(BaseModel):
    allowed: bool


@router.put("/admin/users/{user_id}/sign-in")
def admin_sign_in(
    user_id: uuid.UUID,
    body: SignInBody,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Let a person reach the site through IAP, or take that away."""
    require_role(p, RoleCode.ADMIN.value)
    user = db.get(User, user_id)
    if user is None:
        raise ServiceError(404, "not_found", "This person does not exist.")
    if user_id == p.user_id and not body.allowed:
        raise ServiceError(422, "role_rule", "You cannot remove your own sign-in access.")
    if body.allowed and user.status != UserStatus.ACTIVE:
        raise ServiceError(422, "disabled", "Turn the account on first.")
    _apply_sign_in(user, body.allowed)
    db.commit()
    members, _ = _iap_members()
    return _user_with_roles(db, user, members)


class GrantBody(BaseModel):
    role: str


@router.post("/admin/users/{user_id}/roles", status_code=201)
def admin_grant(
    user_id: uuid.UUID,
    body: GrantBody,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    roles_svc.grant(db, p.user_id, user_id, body.role)
    db.commit()
    return _user_with_roles(db, db.get(User, user_id))


@router.delete("/admin/users/{user_id}/roles/{role}")
def admin_revoke(
    user_id: uuid.UUID,
    role: str,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    roles_svc.revoke(db, p.user_id, user_id, role)
    db.commit()
    return _user_with_roles(db, db.get(User, user_id))


@router.post("/admin/user-roles/{user_role_id}/sign-off")
def admin_sign_off(
    user_role_id: uuid.UUID, p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)
):
    row = roles_svc.sign_off(db, p.user_id, user_role_id)
    db.commit()
    return _user_with_roles(db, db.get(User, row.user_id))


@router.get("/admin/access-report", response_class=PlainTextResponse)
def access_report(p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)):
    require_role(p, RoleCode.ADMIN.value, RoleCode.AI_GOVERNANCE.value)
    return PlainTextResponse(
        roles_svc.access_report_csv(db),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=control-tower-access.csv"},
    )


@router.get("/admin/settings")
def admin_settings(p: UserPrincipal = Depends(current_user), db: Session = Depends(get_db)):
    require_role(p, RoleCode.ADMIN.value, RoleCode.AI_GOVERNANCE.value)
    return [
        {"key": key, "value": get_setting(db, key), "editor_role": SETTING_EDITORS[key].value}
        for key in SETTING_DEFAULTS
    ]


class SettingBody(BaseModel):
    value: dict | list | bool | int | float | str | None


@router.put("/admin/settings/{key}")
def admin_put_setting(
    key: str,
    body: SettingBody,
    p: UserPrincipal = Depends(current_user),
    db: Session = Depends(get_db),
):
    editor = SETTING_EDITORS.get(key)
    if editor is None:
        raise ServiceError(404, "not_found", "unknown setting")
    require_role(p, editor.value)
    row = db.get(Setting, key)
    if row is None:
        row = Setting(setting_key=key, setting_value=body.value)
        db.add(row)
    row.setting_value = body.value
    row.set_by = p.user_id
    row.set_at = now()
    db.commit()
    return {"key": key, "value": row.setting_value}
