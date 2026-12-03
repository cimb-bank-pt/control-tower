"""A new version of a live agent (design doc 3.4): stages 6-12 again on the same ticket
while the live version keeps serving; the new version replaces it at go-live."""

from sqlalchemy import select

from app.models import AgentConfig
from tests.helpers import Api, ok
from tests.integration.journey import (
    COMMIT_A,
    COMMIT_B,
    commit_check,
    go_live,
    stage_and_deploy,
    tid,
    walk_to_stage_9,
    walk_to_stage_12,
)

D1 = "sha256:" + "1" * 64
D2 = "sha256:" + "2" * 64


def start(api: Api, who: str, t: dict, reason: str = "Friendlier greeting"):
    return api.post(who, f"/api/v1/tickets/{tid(t)}/versions", {"reason": reason})


def test_new_version_replaces_the_live_one(client, db):
    api = Api(client)
    t = go_live(api, walk_to_stage_12(api), COMMIT_A, D1)
    assert t["can_start_version"] is True  # go_live reads the ticket as its owner
    assert ok(api.get("quality", f"/api/v1/tickets/{tid(t)}"))["can_start_version"] is False

    assert start(api, "quality", t).status_code == 403  # not the owner or the developer
    assert start(api, "dev", t, reason=" ").status_code == 422
    t = ok(start(api, "dev", t))
    assert (t["status"], t["current_stage"]) == ("live", "6")
    assert (t["config"]["version_number"], t["config"]["change_type"]) == (2, "change")
    assert t["live_version_number"] == 1
    assert t["environments"]["staging"]["confirmed_at"] is None  # copied, not confirmed
    assert start(api, "dev", t).json()["code"] == "version_open"

    # 6 -> 7: same personal data as the approved version 1, so no new privacy review.
    t = ok(api.act("dev", t, "submit"))
    assert t["current_stage"] == "7"
    t = ok(api.act("arch", t, "approve"))  # the repository stays
    t = ok(api.act("pe", t, "complete"))  # the copied testing setup, confirmed again
    assert t["current_stage"] == "9"

    t = stage_and_deploy(api, t, COMMIT_B, D2)
    assert (t["current_stage"], t["status"], t["live_version_number"]) == ("10", "live", 1)
    t = ok(api.act("quality", t, "approve"))
    t = ok(api.act("security", t, "approve"))
    t = ok(api.act("lead", t, "approve"))
    t = ok(api.act("pe", t, "complete"))
    assert t["current_stage"] == "12"
    assert commit_check(api, "production", COMMIT_B).json()["image_digest"] == D2

    t = go_live(api, t, COMMIT_B, D2)
    assert (t["status"], t["current_stage"], t["live_version_number"]) == ("live", None, 2)
    statuses = dict(
        db.execute(
            select(AgentConfig.version_number, AgentConfig.status).where(
                AgentConfig.ticket_id == t["ticket_id"]
            )
        ).all()
    )
    assert {v: s.value for v, s in statuses.items()} == {1: "superseded", 2: "live"}


def test_only_a_live_agent_gets_a_new_version(client):
    api = Api(client)
    t = walk_to_stage_9(api)
    assert start(api, "dev", t).json()["code"] == "not_live"
