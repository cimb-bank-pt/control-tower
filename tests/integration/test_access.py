"""Sign-in, machine auth, role grants and assignment (Appendix 9)."""

import pytest

from app.auth import principal
from app.config import Settings, get_settings
from tests.helpers import Api, ok
from tests.integration.journey import create_ticket, tid


def test_iap_sign_in_creates_user_without_roles(client, monkeypatch):
    monkeypatch.setitem(
        principal.verifiers, "iap", lambda token: {"email": "New.Person@cimb.example", "iss": "x"}
    )
    h = {"x-goog-iap-jwt-assertion": "signed-by-iap"}
    me = ok(client.get("/api/v1/me", headers=h))
    assert me["user"]["email"] == "new.person@cimb.example"
    assert me["roles"] == []
    # Same person again: same user, no duplicate.
    assert ok(client.get("/api/v1/me", headers=h))["user"]["user_id"] == me["user"]["user_id"]
    # No roles: cannot raise a ticket.
    r = client.post(
        "/api/v1/tickets",
        headers={**h, "X-CT-Client": "web"},
        json={"title": "abc", "business_unit_id": me["user"]["user_id"]},
    )
    assert r.status_code in (403, 422)


def test_bad_or_missing_iap_assertion(client, monkeypatch):
    assert client.get("/api/v1/me").status_code == 401

    def boom(token):
        raise ValueError("bad signature")

    monkeypatch.setitem(principal.verifiers, "iap", boom)
    r = client.get("/api/v1/me", headers={"x-goog-iap-jwt-assertion": "forged"})
    assert r.status_code == 401 and r.json()["code"] == "unauthenticated"


def test_writes_need_the_client_header(client):
    api = Api(client)
    ref = api.ref()
    h = {"X-CT-Dev-User": "ivy.owner@demo.local"}  # no X-CT-Client
    r = client.post(
        "/api/v1/tickets",
        headers=h,
        json={
            "title": "Some idea",
            "business_unit_id": ref["business_units"][0]["business_unit_id"],
        },
    )
    assert r.status_code == 403 and r.json()["code"] == "csrf"


def test_dev_headers_ignored_when_dev_auth_off(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "dev_auth", False)
    r = client.get("/api/v1/me", headers={"X-CT-Dev-User": "admin@demo.local"})
    assert r.status_code == 401


def test_dev_auth_refused_outside_local_and_test():
    with pytest.raises(RuntimeError, match="CT_DEV_AUTH"):
        Settings(env="prod", dev_auth=True).assert_safe()


def test_machine_bearer_token(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "dev_auth", False)
    monkeypatch.setitem(
        principal.verifiers,
        "machine",
        lambda token: {"email": "build@ci.iam.gserviceaccount.com", "email_verified": True},
    )
    body = {"source_repo": "AIP/x", "environment": "staging", "commit_id": "d" * 40}
    path = "/api/machine/v1/commit-checks"
    r = client.post(path, json=body, headers={"Authorization": "Bearer t"})
    assert r.status_code == 201 and r.json()["decision"] == "blocked"  # unknown repo
    assert client.post(path, json=body).status_code == 401


def test_disabled_user_is_refused(client):
    api = Api(client)
    fid = api.user_id("finance")
    ok(api.patch("admin", f"/api/v1/admin/users/{fid}", {"status": "disabled"}))
    assert api.get("finance", "/api/v1/me").status_code == 403
    assert (
        api.patch(
            "admin", f"/api/v1/admin/users/{api.user_id('admin')}", {"status": "disabled"}
        ).status_code
        == 422
    )  # not your own account


def test_role_grants_and_second_signoff(client):
    api = Api(client)
    fid = api.user_id("finance")
    # Ordinary role: active at once.
    u = ok(api.post("admin", f"/api/v1/admin/users/{fid}/roles", {"role": "developer"}), 201)
    assert next(r for r in u["roles"] if r["role"] == "developer")["approved"] is True
    # Privileged role: pending until another Admin or AI Governance signs off.
    u = ok(api.post("admin", f"/api/v1/admin/users/{fid}/roles", {"role": "tech_lead"}), 201)
    pending = next(r for r in u["roles"] if r["role"] == "tech_lead")
    assert pending["approved"] is False
    assert "tech_lead" in ok(api.get("finance", "/api/v1/me"))["pending_roles"]
    assert "tech_lead" not in ok(api.get("finance", "/api/v1/me"))["roles"]
    path = f"/api/v1/admin/user-roles/{pending['user_role_id']}/sign-off"
    assert api.post("admin", path).status_code == 422  # the granter cannot sign off
    assert api.post("dev", path).status_code == 422  # not Admin / AI Governance
    ok(api.post("gov", path))
    assert "tech_lead" in ok(api.get("finance", "/api/v1/me"))["roles"]

    # Separation of duties at grant time.
    aid = api.user_id("admin")
    assert (
        api.post("admin", f"/api/v1/admin/users/{aid}/roles", {"role": "dpo"}).status_code == 422
    )  # own roles
    assert (
        api.post("admin2", f"/api/v1/admin/users/{aid}/roles", {"role": "dpo"}).status_code == 422
    )  # Admin + approver role
    assert (
        api.post("dev", f"/api/v1/admin/users/{fid}/roles", {"role": "dpo"}).status_code == 422
    )  # only Admins grant

    ok(api.delete("admin", f"/api/v1/admin/users/{fid}/roles/developer"))
    report = api.get("admin", "/api/v1/admin/access-report")
    assert report.status_code == 200 and "fiona.finance@demo.local,Fiona Finance" in report.text
    assert api.get("dev", "/api/v1/admin/access-report").status_code == 403


def test_assignment_limits_who_acts(client):
    api = Api(client)
    t = create_ticket(api)
    t = ok(api.act("owner", t, "submit"))
    # Admin assigns a specific Idea Approver; only that user may act.
    fid = api.user_id("finance")
    ok(api.post("admin", f"/api/v1/admin/users/{fid}/roles", {"role": "idea_approver"}), 201)
    assert (
        api.put(
            "owner", f"/api/v1/tickets/{tid(t)}/assignments/idea_approver", {"user_id": fid}
        ).status_code
        == 403
    )  # only Admins assign
    t = ok(
        api.put("admin", f"/api/v1/tickets/{tid(t)}/assignments/idea_approver", {"user_id": fid})
    )
    assert t["assignments"]["idea_approver"]["email"] == "fiona.finance@demo.local"
    r = api.act("approver", t, "approve")
    assert r.status_code == 403 and r.json()["code"] == "not_assigned"
    t = ok(api.act("finance", t, "approve"))
    assert t["current_stage"] == "3"


def test_settings_editors(client):
    api = Api(client)
    value = {
        "onshore_only": True,
        "allowed_regions": {
            "tier_0": ["asia-southeast2"],
            "tier_1": ["asia-southeast2"],
            "tier_2": ["asia-southeast2"],
        },
    }
    assert (
        api.put("admin", "/api/v1/admin/settings/residency", {"value": value}).status_code == 403
    )  # AI Governance sets tier rules
    ok(api.put("gov", "/api/v1/admin/settings/residency", {"value": value}))
    assert api.ref()["residency"] == value
    ok(api.put("admin", "/api/v1/admin/settings/sod_strict_provisioning", {"value": True}))
    assert api.put("admin", "/api/v1/admin/settings/unknown", {"value": 1}).status_code == 404


def test_reject_at_idea_approval_closes_the_ticket(client):
    api = Api(client)
    t = ok(api.act("owner", create_ticket(api), "submit"))
    t = ok(api.act("approver", t, "reject", reason="Duplicate of an existing agent"))
    assert (t["status"], t["current_stage"], t["config"]["status"]) == (
        "rejected",
        None,
        "rejected",
    )
    assert t["allowed_actions"] == []
    assert any(
        n["event"] == "ticket_rejected" for n in ok(api.get("owner", "/api/v1/notifications"))
    )
