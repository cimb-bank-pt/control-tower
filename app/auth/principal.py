"""Who is calling (Appendix 9).

People: IAP in front of the app; the app verifies the signed IAP JWT
(x-goog-iap-jwt-assertion) and finds or creates the user (with no roles).
Machines: Google service-account ID tokens (Authorization: Bearer), audience
CT_MACHINE_AUDIENCE, plus an allow-list per API.
Dev: X-CT-Dev-User / X-CT-Dev-Machine headers, only when CT_DEV_AUTH=true and
CT_ENV is local or test (the app refuses to start otherwise).
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.enums import ActorType, UserStatus
from app.db.session import get_db, set_actor
from app.models import User
from app.services.common import ServiceError, user_roles

IAP_CERTS_URL = "https://www.gstatic.com/iap/verify/public_key"
IAP_ISSUER = "https://cloud.google.com/iap"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass(frozen=True)
class UserPrincipal:
    user: User
    roles: frozenset[str]
    acted_by: User | None = None  # demo mode: the real Admin acting as `user`

    @property
    def user_id(self):
        return self.user.user_id


@dataclass(frozen=True)
class MachinePrincipal:
    email: str


def _google_request():
    from google.auth.transport import requests as g_requests

    return g_requests.Request()


def verify_iap_assertion(assertion: str) -> dict:
    from google.oauth2 import id_token

    settings = get_settings()
    claims = id_token.verify_token(
        assertion, _google_request(), audience=settings.iap_audience, certs_url=IAP_CERTS_URL
    )
    if claims.get("iss") != IAP_ISSUER:
        raise ValueError("unexpected IAP issuer")
    return claims


def verify_machine_token(token: str) -> dict:
    from google.oauth2 import id_token

    settings = get_settings()
    claims = id_token.verify_oauth2_token(token, _google_request(), settings.machine_audience)
    if not claims.get("email_verified"):
        raise ValueError("service account email not verified")
    return claims


# Tests replace these to avoid network calls.
verifiers: dict[str, Callable[[str], dict]] = {
    "iap": verify_iap_assertion,
    "machine": verify_machine_token,
}


def _find_user(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(func.lower(User.email) == email.lower()))


def current_user(request: Request, db: Session = Depends(get_db)) -> UserPrincipal:
    settings = get_settings()
    dev_email = request.headers.get("x-ct-dev-user")
    if settings.dev_auth and dev_email:
        user = _find_user(db, dev_email)
        if user is None:
            raise ServiceError(401, "unauthenticated", f"dev user {dev_email} does not exist")
    else:
        assertion = request.headers.get("x-goog-iap-jwt-assertion")
        if not assertion:
            raise ServiceError(401, "unauthenticated", "sign in through IAP")
        try:
            claims = verifiers["iap"](assertion)
        except Exception as exc:
            raise ServiceError(401, "unauthenticated", "the IAP assertion is not valid") from exc
        email = claims.get(settings.iap_user_claim) or claims.get("email")
        if not email:
            raise ServiceError(401, "unauthenticated", "the IAP assertion has no user claim")
        user = _find_user(db, email)
        if user is None:
            # First sign-in: the new user is the actor of their own creation.
            new_id = uuid.uuid4()
            user = User(
                user_id=new_id,
                email=email.lower(),
                display_name=email.split("@")[0],
                status=UserStatus.ACTIVE,
                sign_in_allowed=True,  # IAP let them in
            )
            set_actor(db, ActorType.USER, new_id)
            db.add(user)
            db.commit()

    if user.status != UserStatus.ACTIVE:
        raise ServiceError(403, "disabled", "Your account is disabled. Ask an Admin.")
    if request.method not in SAFE_METHODS and request.headers.get("x-ct-client") != "web":
        raise ServiceError(403, "csrf", "missing X-CT-Client header")
    act_as = (request.headers.get("x-ct-act-as") or "").strip().lower()
    if act_as and act_as != user.email.lower():
        return _act_as(db, user, act_as)
    set_actor(db, ActorType.USER, user.user_id)
    return UserPrincipal(user, user_roles(db, user.user_id))


def _act_as(db: Session, real: User, email: str) -> UserPrincipal:
    """Demo mode: a real Admin acts as a seeded demo person (never a real colleague)."""
    settings = get_settings()
    if not settings.act_as:
        raise ServiceError(403, "forbidden", "Acting as another person is off here.")
    if "admin" not in user_roles(db, real.user_id):
        raise ServiceError(403, "forbidden", "Only an Admin can act as a demo person.")
    if not email.endswith("@" + settings.act_as_domain.lower()):
        raise ServiceError(
            403, "forbidden", f"You can act only as demo people (@{settings.act_as_domain})."
        )
    target = _find_user(db, email)
    if target is None or target.status != UserStatus.ACTIVE:
        raise ServiceError(403, "forbidden", "This demo person does not exist or is turned off.")
    set_actor(db, ActorType.USER, target.user_id, acted_by=real.user_id)
    return UserPrincipal(target, user_roles(db, target.user_id), acted_by=real)


def machine_principal(request: Request, db: Session = Depends(get_db)) -> MachinePrincipal:
    settings = get_settings()
    dev_sa = request.headers.get("x-ct-dev-machine")
    if settings.dev_auth and dev_sa:
        email = dev_sa.lower()
    else:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise ServiceError(401, "unauthenticated", "send a Google ID token as Bearer")
        try:
            claims = verifiers["machine"](auth.split(" ", 1)[1])
        except Exception as exc:
            raise ServiceError(401, "unauthenticated", "the ID token is not valid") from exc
        email = str(claims.get("email", "")).lower()
    set_actor(db, ActorType.PIPELINE, None, principal=email)
    return MachinePrincipal(email)


def require_machine(principal: MachinePrincipal, api: str) -> None:
    allowed = {e.lower() for e in get_settings().machine_allowlist.get(api, [])}
    if principal.email not in allowed:
        raise ServiceError(403, "forbidden", f"{principal.email} may not call {api}")


def require_role(principal: UserPrincipal, *roles: str) -> None:
    if not principal.roles & set(roles):
        raise ServiceError(403, "forbidden", "You do not have the role for this page.")
