"""Admin page sign-in access: rules, IAP first, audit trail."""

import pytest
from sqlalchemy import text

from app.api.v1 import routes
from app.services.sign_in_access import SignInAccessError, member_for
from tests.helpers import USERS, Api, ok


class FakeIap:
    managed = True

    def __init__(self) -> None:
        self.allowed: set[str] = {member_for(USERS["admin"])}
        self.fail = False

    def members(self):
        return set(self.allowed)

    def allow(self, email):
        if self.fail:
            raise SignInAccessError("PERMISSION_DENIED")
        self.allowed.add(member_for(email))

    def remove(self, email):
        if self.fail:
            raise SignInAccessError("PERMISSION_DENIED")
        self.allowed.discard(member_for(email))


@pytest.fixture
def iap(monkeypatch):
    fake = FakeIap()
    monkeypatch.setattr(routes, "get_sign_in_access", lambda: fake)
    return fake


def find(api, email):
    return next(u for u in ok(api.get("admin", "/api/v1/admin/users")) if u["email"] == email)


def test_adding_a_person_lets_them_sign_in(client, iap, connection):
    api = Api(client)
    u = ok(
        api.post(
            "admin",
            "/api/v1/admin/users",
            {"email": "New.Person@bank.co.id", "display_name": "New"},
        ),
        201,
    )
    assert u["sign_in"] == {"allowed": True, "in_iap": None}
    assert "user:new.person@bank.co.id" in iap.allowed
    assert find(api, "new.person@bank.co.id")["sign_in"] == {"allowed": True, "in_iap": True}
    # The audit log names the Admin who let the person in.
    row = connection.execute(
        text(
            "SELECT a.changes->'sign_in_allowed', u.email FROM ct.audit_log a "
            "JOIN ct.users u ON u.user_id = a.changed_by "
            "WHERE a.table_name = 'users' AND a.row_id = :id AND a.changes ? 'sign_in_allowed' "
            "ORDER BY a.changed_at DESC LIMIT 1"
        ),
        {"id": u["user_id"]},
    ).one()
    assert row[0][1] is True and row[1] == USERS["admin"]


def test_add_without_sign_in(client, iap):
    api = Api(client)
    u = ok(
        api.post(
            "admin",
            "/api/v1/admin/users",
            {"email": "later@bank.co.id", "display_name": "Later", "allow_sign_in": False},
        ),
        201,
    )
    assert u["sign_in"]["allowed"] is False and "user:later@bank.co.id" not in iap.allowed


def test_allow_and_remove(client, iap):
    api = Api(client)
    uid = api.user_id("dev")
    ok(api.put("admin", f"/api/v1/admin/users/{uid}/sign-in", {"allowed": True}))
    assert member_for(USERS["dev"]) in iap.allowed
    u = ok(api.put("admin", f"/api/v1/admin/users/{uid}/sign-in", {"allowed": False}))
    assert u["sign_in"] == {"allowed": False, "in_iap": False}


def test_nobody_removes_their_own_sign_in(client, iap):
    api = Api(client)
    r = api.put("admin", f"/api/v1/admin/users/{api.user_id('admin')}/sign-in", {"allowed": False})
    assert r.status_code == 422 and "your own" in r.json()["message"]


def test_only_an_admin_changes_sign_in(client, iap):
    api = Api(client)
    r = api.put("gov", f"/api/v1/admin/users/{api.user_id('dev')}/sign-in", {"allowed": True})
    assert r.status_code == 403


def test_disabling_takes_sign_in_away_and_enabling_gives_it_back(client, iap):
    api = Api(client)
    uid = api.user_id("dev")
    ok(api.put("admin", f"/api/v1/admin/users/{uid}/sign-in", {"allowed": True}))
    ok(api.patch("admin", f"/api/v1/admin/users/{uid}", {"status": "disabled"}))
    assert member_for(USERS["dev"]) not in iap.allowed
    r = api.put("admin", f"/api/v1/admin/users/{uid}/sign-in", {"allowed": True})
    assert r.status_code == 422  # turn the account on first
    ok(api.patch("admin", f"/api/v1/admin/users/{uid}", {"status": "active"}))
    assert member_for(USERS["dev"]) in iap.allowed


def test_when_iap_refuses_nothing_changes(client, iap):
    api = Api(client)
    uid = api.user_id("dev")
    iap.fail = True
    r = api.put("admin", f"/api/v1/admin/users/{uid}/sign-in", {"allowed": True})
    assert r.status_code == 502 and "IAP did not accept" in r.json()["message"]
    r = api.patch("admin", f"/api/v1/admin/users/{uid}", {"status": "disabled"})
    assert r.status_code == 502
    iap.fail = False
    u = find(api, USERS["dev"])
    assert u["status"] == "active" and u["sign_in"]["allowed"] is False


def test_overview_lists_iap_members_without_an_account(client, iap):
    api = Api(client)
    iap.allowed.add("group:everyone@bank.co.id")
    o = ok(api.get("admin", "/api/v1/admin/sign-in-access"))
    assert o["managed"] is True and o["outside_members"] == ["group:everyone@bank.co.id"]


def test_record_only_mode_by_default(client):
    api = Api(client)
    o = ok(api.get("admin", "/api/v1/admin/sign-in-access"))
    assert o["managed"] is False and o["outside_members"] == []
    uid = api.user_id("dev")
    u = ok(api.put("admin", f"/api/v1/admin/users/{uid}/sign-in", {"allowed": True}))
    assert u["sign_in"] == {"allowed": True, "in_iap": None}
