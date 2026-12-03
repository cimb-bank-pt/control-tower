"""IAP policy read-modify-write for sign-in access (no network: a fake IAP API)."""

import copy

import pytest

from app.services.sign_in_access import ROLE, IapWebAccess, SignInAccessError, member_for

RESOURCE = "projects/1/iap_web/cloud_run-asia-southeast2/services/cimb-tower-web"


class FakeResp:
    def __init__(self, status: int, body: dict) -> None:
        self.status_code = status
        self._body = body
        self.text = str(body)

    def json(self) -> dict:
        return self._body


class FakeIap:
    """Holds one policy; setIamPolicy checks the etag like the real API."""

    def __init__(self, policy: dict, conflicts: int = 0) -> None:
        self.policy = {"etag": "e1", "version": 1, **policy}
        self.conflicts = conflicts
        self.calls: list[str] = []

    def post(self, url: str, json: dict, timeout: int) -> FakeResp:
        assert url.startswith("https://iap.googleapis.com/v1/" + RESOURCE + ":")
        verb = url.rsplit(":", 1)[1]
        self.calls.append(verb)
        if verb == "getIamPolicy":
            return FakeResp(200, copy.deepcopy(self.policy))
        if self.conflicts:
            self.conflicts -= 1
            self.policy["etag"] = self.policy["etag"] + "x"  # someone else wrote
            return FakeResp(409, {"error": "etag"})
        new = json["policy"]
        if new.get("etag") != self.policy["etag"]:
            return FakeResp(409, {"error": "stale etag"})
        self.policy = {**new, "etag": self.policy["etag"] + "+"}
        return FakeResp(200, self.policy)


def members(policy: dict) -> list[str]:
    return next(
        (b["members"] for b in policy["bindings"] if b["role"] == ROLE and not b.get("condition")),
        [],
    )


def test_member_prefix():
    assert member_for("A@Bank.com") == "user:a@bank.com"
    assert (
        member_for("ci@p.iam.gserviceaccount.com") == "serviceAccount:ci@p.iam.gserviceaccount.com"
    )


def test_allow_adds_to_the_existing_binding_and_keeps_others():
    other = {"role": "roles/iap.admin", "members": ["user:boss@x.com"]}
    cond = {"role": ROLE, "members": ["user:temp@x.com"], "condition": {"title": "until Friday"}}
    iap = FakeIap({"bindings": [other, cond, {"role": ROLE, "members": ["user:a@x.com"]}]})
    IapWebAccess(RESOURCE, session=iap).allow("b@x.com")
    assert members(iap.policy) == ["user:a@x.com", "user:b@x.com"]
    assert other in iap.policy["bindings"] and cond in iap.policy["bindings"]
    assert iap.policy["version"] == 3


def test_allow_creates_the_binding_and_is_idempotent():
    iap = FakeIap({"bindings": []})
    access = IapWebAccess(RESOURCE, session=iap)
    access.allow("a@x.com")
    access.allow("A@x.com")
    assert members(iap.policy) == ["user:a@x.com"]
    assert iap.calls.count("setIamPolicy") == 1


def test_remove_drops_an_empty_binding():
    iap = FakeIap({"bindings": [{"role": ROLE, "members": ["user:a@x.com"]}]})
    IapWebAccess(RESOURCE, session=iap).remove("a@x.com")
    assert iap.policy["bindings"] == []


def test_members_ignore_conditional_bindings():
    iap = FakeIap(
        {"bindings": [{"role": ROLE, "members": ["user:t@x.com"], "condition": {"t": 1}}]}
    )
    assert IapWebAccess(RESOURCE, session=iap).members() == set()


def test_a_concurrent_change_is_read_again_and_retried():
    iap = FakeIap({"bindings": []}, conflicts=2)
    IapWebAccess(RESOURCE, session=iap).allow("a@x.com")
    assert members(iap.policy) == ["user:a@x.com"]
    assert iap.calls.count("getIamPolicy") == 3


def test_a_refusal_raises():
    class Denied(FakeIap):
        def post(self, url, json, timeout):
            return FakeResp(403, {"error": "PERMISSION_DENIED"})

    with pytest.raises(SignInAccessError):
        IapWebAccess(RESOURCE, session=Denied({"bindings": []})).allow("a@x.com")


def test_service_account_members_keep_their_case():
    sa = "ci@p.iam.gserviceaccount.com"
    iap = FakeIap({"bindings": []})
    access = IapWebAccess(RESOURCE, session=iap)
    access.allow(sa)
    assert members(iap.policy) == [f"serviceAccount:{sa}"]
    assert member_for(sa) in access.members()
    access.allow(sa.upper())
    assert iap.calls.count("setIamPolicy") == 1
    access.remove(sa)
    assert iap.policy["bindings"] == []
