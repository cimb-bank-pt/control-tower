"""Who may reach the Control Tower web app through IAP (sign-in access).

Roles live in Control Tower; reaching the site at all is an IAP permission
(roles/iap.httpsResourceAccessor on the web service). This module lets an
Admin add and remove that permission from the Admin page, so a new colleague
can be let in without the Google Cloud console.

  CT_IAP_RESOURCE set   -> IapWebAccess: reads and writes the IAP policy of
                           projects/<n>/iap_web/cloud_run-<region>/services/<svc>
                           as the app's runtime account (needs roles/iap.admin on
                           that one resource).
  CT_IAP_RESOURCE empty -> RecordedOnly (local and tests): the decision is only
                           recorded in Control Tower (users.sign_in_allowed).

Each decision is also stored in users.sign_in_allowed, so the audit log shows
which Admin let whom in or out.
"""

import time
from functools import lru_cache
from typing import Any, Protocol

from app.config import get_settings

ROLE = "roles/iap.httpsResourceAccessor"
API = "https://iap.googleapis.com/v1/"


class SignInAccessError(Exception):
    pass


def normalise(member: str) -> str:
    """IAM member types are case-sensitive (serviceAccount:); the email part is not."""
    kind, _, ident = member.strip().partition(":")
    return f"{kind}:{ident.lower()}"


def member_for(email: str) -> str:
    email = email.strip().lower()
    return f"serviceAccount:{email}" if email.endswith(".gserviceaccount.com") else f"user:{email}"


class SignInAccess(Protocol):
    managed: bool  # True when changes are applied to IAP

    def members(self) -> set[str] | None: ...  # IAM members with access; None = not known

    def allow(self, email: str) -> None: ...

    def remove(self, email: str) -> None: ...


class RecordedOnly:
    managed = False

    def members(self) -> set[str] | None:
        return None

    def allow(self, email: str) -> None:
        return None

    def remove(self, email: str) -> None:
        return None


def _default_session():
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    return AuthorizedSession(creds)


class IapWebAccess:
    """Read-modify-write of one IAP resource policy, with etag and retry."""

    managed = True

    def __init__(self, resource: str, session: Any = None, retries: int = 4) -> None:
        self.resource = resource.strip("/")
        self._session = session
        self.retries = retries

    @property
    def session(self):
        if self._session is None:
            self._session = _default_session()
        return self._session

    def _post(self, verb: str, body: dict) -> dict:
        resp = self.session.post(f"{API}{self.resource}:{verb}", json=body, timeout=30)
        if resp.status_code == 409:
            raise _Conflict()
        if resp.status_code >= 400:
            raise SignInAccessError(f"IAP {verb} failed ({resp.status_code}): {resp.text[:300]}")
        return resp.json()

    def _policy(self) -> dict:
        return self._post("getIamPolicy", {"options": {"requestedPolicyVersion": 3}})

    def members(self) -> set[str] | None:
        policy = self._policy()
        found: set[str] = set()
        for b in policy.get("bindings", []):
            if b.get("role") == ROLE and not b.get("condition"):
                found.update(normalise(m) for m in b.get("members", []))
        return found

    def _change(self, member: str, add: bool) -> None:
        for attempt in range(self.retries):
            policy = self._policy()
            bindings = policy.setdefault("bindings", [])
            target = next(
                (b for b in bindings if b.get("role") == ROLE and not b.get("condition")), None
            )
            have = {normalise(m) for m in (target or {}).get("members", [])}
            if add == (member in have):
                return  # already as wanted
            if add:
                if target is None:
                    bindings.append({"role": ROLE, "members": [member]})
                else:
                    target["members"].append(member)
            else:
                target["members"] = [m for m in target["members"] if normalise(m) != member]
                if not target["members"]:
                    bindings.remove(target)
            policy["version"] = 3
            try:
                self._post("setIamPolicy", {"policy": policy})
                return
            except _Conflict:
                time.sleep(0.5 * (attempt + 1))  # someone else changed it; read again
        raise SignInAccessError("IAP policy kept changing; try again")

    def allow(self, email: str) -> None:
        self._change(member_for(email), add=True)

    def remove(self, email: str) -> None:
        self._change(member_for(email), add=False)


class _Conflict(Exception):
    pass


@lru_cache
def get_sign_in_access() -> SignInAccess:
    resource = get_settings().iap_resource
    return IapWebAccess(resource) if resource else RecordedOnly()
