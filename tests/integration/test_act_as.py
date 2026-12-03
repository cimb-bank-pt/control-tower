"""Demo mode: one real Admin acts as the seeded demo people."""

import pytest
from sqlalchemy import text

from app.config import Settings, get_settings
from tests.helpers import USERS, Api, ok


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setattr(get_settings(), "act_as", True)


def as_(api: Api, real: str, persona: str | None) -> dict:
    h = api._h(real)
    if persona:
        h["X-CT-Act-As"] = persona
    return h


def test_an_admin_acts_as_a_demo_person(client, demo, connection):
    api = Api(client)
    h = as_(api, "admin", USERS["owner"])
    me = ok(client.get("/api/v1/me", headers=h))
    assert me["user"]["email"] == USERS["owner"]
    assert me["roles"] == ["idea_owner"]
    assert me["act_as"]["real_user"]["email"] == USERS["admin"]
    bu = ok(client.get("/api/v1/reference", headers=h))["business_units"][0]["business_unit_id"]
    t = ok(
        client.post(
            "/api/v1/tickets",
            headers=h,
            json={
                "title": "Demo idea",
                "description": "made by an Admin acting as the owner",
                "business_unit_id": bu,
            },
        ),
        201,
    )
    assert t["owner"]["email"] == USERS["owner"]
    rows = connection.execute(
        text(
            "SELECT cb.email, ab.email FROM ct.audit_log a "
            "JOIN ct.users cb ON cb.user_id = a.changed_by "
            "JOIN ct.users ab ON ab.user_id = a.acted_by "
            "WHERE a.ticket_id = :t AND a.table_name = 'tickets'"
        ),
        {"t": t["ticket_id"]},
    ).all()
    assert rows and all(r == (USERS["owner"], USERS["admin"]) for r in rows)
    audit = ok(api.get("admin", f"/api/v1/tickets/{t['ticket_id']}/audit"))
    first = next(r for r in audit if r["table_name"] == "tickets")
    assert first["changed_by"]["email"] == USERS["owner"]
    assert first["acted_by"]["email"] == USERS["admin"]


def test_the_persona_has_only_its_own_rights(client, demo):
    api = Api(client)
    # Acting as the owner, the Admin cannot use the Admin pages.
    r = client.get("/api/v1/admin/users", headers=as_(api, "admin", USERS["owner"]))
    assert r.status_code == 403


def test_only_an_admin_may_act(client, demo):
    api = Api(client)
    r = client.get("/api/v1/me", headers=as_(api, "dev", USERS["owner"]))
    assert r.status_code == 403 and "Only an Admin" in r.json()["message"]


def test_only_demo_people(client, demo):
    api = Api(client)
    ok(
        api.post(
            "admin",
            "/api/v1/admin/users",
            {"email": "real.person@bank.co.id", "display_name": "Real", "allow_sign_in": False},
        ),
        201,
    )
    r = client.get("/api/v1/me", headers=as_(api, "admin", "real.person@bank.co.id"))
    assert r.status_code == 403 and "demo people" in r.json()["message"]


def test_off_by_default(client):
    api = Api(client)
    r = client.get("/api/v1/me", headers=as_(api, "admin", USERS["owner"]))
    assert r.status_code == 403 and "off here" in r.json()["message"]
    assert (
        ok(client.get("/api/v1/me", headers=as_(api, "admin", None)))["act_as"]["available"]
        is False
    )


def test_no_act_as_header_means_yourself(client, demo):
    api = Api(client)
    me = ok(client.get("/api/v1/me", headers=as_(api, "admin", None)))
    assert me["user"]["email"] == USERS["admin"] and me["act_as"]["available"] is True
    assert me["act_as"]["real_user"] is None


def test_demo_mode_is_refused_in_production():
    with pytest.raises(RuntimeError):
        Settings(env="prod", dev_auth=False, act_as=True).assert_safe()
    with pytest.raises(RuntimeError):
        Settings(env="demo", dev_auth=True).assert_safe()
    Settings(env="demo", dev_auth=False, act_as=True, traffic_verify="cloud_run").assert_safe()
    with pytest.raises(RuntimeError):
        Settings(env="demo", traffic_verify="trust").assert_safe()
