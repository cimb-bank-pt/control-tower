"""People side of the journey: stages 1-8 through the real API (pipelines: test_pipelines)."""

from tests.helpers import Api, ok
from tests.integration.journey import (
    OFIN_ANSWERS,
    REPO,
    build_body,
    create_ticket,
    env_body,
    option_ids,
    tid,
    upload_doc,
)


def test_idea_to_developer_assignment(client):
    api = Api(client)
    # Only an Idea Owner raises a ticket.
    assert (
        api.post(
            "dev",
            "/api/v1/tickets",
            {
                "title": "x" * 5,
                "business_unit_id": api.ref()["business_units"][0]["business_unit_id"],
            },
        ).status_code
        == 403
    )
    t = create_ticket(api)
    assert (t["current_stage"], t["status"], t["config"]["version_number"]) == ("1", "idea", 1)
    t = ok(api.act("owner", t, "submit"))
    assert t["current_stage"] == "2"

    # Owner cannot approve (no role); approver must give a reason to return.
    assert api.act("owner", t, "approve").status_code == 403
    assert api.act("approver", t, "return").status_code == 422
    t = ok(api.act("approver", t, "return", reason="Add the business case"))
    assert t["current_stage"] == "1"
    notes = ok(api.get("owner", "/api/v1/notifications"))
    assert notes[0]["event"] == "stage_assigned"  # newest: back at stage 1 for the owner
    returned = next(n for n in notes if n["event"] == "ticket_returned")
    assert "business case" in returned["message"]

    # Stale stage is refused.
    stale = {"stage": "2", "action": "approve", "expected_stage": "2"}
    assert api.post("approver", f"/api/v1/tickets/{tid(t)}/actions", stale).status_code == 409

    ok(api.patch("owner", f"/api/v1/tickets/{tid(t)}", {"description": "Business case: ..."}))
    t = ok(api.act("owner", t, "submit"))
    t = ok(api.act("approver", t, "approve"))
    assert (t["current_stage"], t["status"]) == ("3", "in_review")

    # Stage 3: incomplete answers are refused; Ofin's answers give Tier 2 via Q5 and Q7.
    partial = option_ids(api, {0: "B", 1: "A"})
    ok(api.put("owner", f"/api/v1/tickets/{tid(t)}/risk-answers", {"option_ids": partial}))
    assert api.act("owner", t, "submit").json()["code"] == "risk_incomplete"
    ids = option_ids(api, OFIN_ANSWERS)
    preview = ok(api.post("owner", "/api/v1/risk/preview", {"option_ids": ids}))
    assert preview["computed_tier"] == "tier_2"
    assert preview["triggers_fired"] == ["Q5=C", "Q7=C"]
    ok(api.put("owner", f"/api/v1/tickets/{tid(t)}/risk-answers", {"option_ids": ids}))
    t = ok(api.act("owner", t, "submit"))
    assert t["risk"]["computed_tier"] == "tier_2"

    # Stage 4: an override needs a reason.
    bad = api.act("gov", t, "finalise", data={"final_tier": "tier_1"})
    assert bad.status_code == 422
    t = ok(api.act("gov", t, "finalise", data={"final_tier": "tier_2"}))
    assert (t["risk_tier"], t["current_stage"]) == ("tier_2", "5")

    # Stage 5: the developer must hold the Developer role.
    assert (
        api.act("owner", t, "assign_developer", data={"user_id": api.user_id("dpo")}).status_code
        == 422
    )
    t = ok(api.act("owner", t, "assign_developer", data={"user_id": api.user_id("dev")}))
    assert t["current_stage"] == "6"
    assert t["assignments"]["developer"]["email"] == "dan.dev@demo.local"


def test_build_reviews_and_conditional_stages(client):
    api = Api(client)
    t = create_ticket(api)
    t = ok(api.act("owner", t, "submit"))
    t = ok(api.act("approver", t, "approve"))
    ok(
        api.put(
            "owner",
            f"/api/v1/tickets/{tid(t)}/risk-answers",
            {"option_ids": option_ids(api, OFIN_ANSWERS)},
        )
    )
    t = ok(api.act("owner", t, "submit"))
    t = ok(api.act("gov", t, "finalise", data={"final_tier": "tier_2"}))
    t = ok(api.act("owner", t, "assign_developer", data={"user_id": api.user_id("dev")}))

    # Only the assigned developer edits the build form.
    assert (
        api.put("dev2", f"/api/v1/tickets/{tid(t)}/build", build_body(api, "sg")).status_code == 403
    )
    # Missing solution document.
    ok(api.put("dev", f"/api/v1/tickets/{tid(t)}/build", build_body(api, "global")))
    r = api.act("dev", t, "submit")
    assert r.status_code == 422 and any(e["field"] == "solution_doc" for e in r.json()["errors"])
    upload_doc(api, t)
    # Residency: a Tier 2 agent may not use the global endpoint.
    r = api.act("dev", t, "submit")
    assert r.json()["code"] == "residency" and "global" in r.json()["errors"][0]["message"]
    ok(api.put("dev", f"/api/v1/tickets/{tid(t)}/build", build_body(api, "sg")))
    t = ok(api.act("dev", t, "submit"))
    assert t["current_stage"] == "6a"  # sensitive personal data
    assert t["config"]["status"] == "in_review"
    assert t["build"]["residency_regions"] == ["asia-southeast1"]

    # Developer cannot review; DPO approves; the undecided exception routes to 6b.
    assert api.act("dev", t, "approve").status_code == 403
    t = ok(api.act("dpo", t, "approve"))
    assert t["current_stage"] == "6b"
    assert api.act("gov", t, "approve").status_code == 422  # every exception needs a decision
    exc = t["exceptions"][0]
    t = ok(
        api.act(
            "gov",
            t,
            "approve",
            data={
                "decisions": [
                    {
                        "exception_id": exc["exception_id"],
                        "conditions": "Replace before production",
                        "review_date": "2027-02-28",
                    }
                ]
            },
        )
    )
    assert t["current_stage"] == "7"
    assert t["exceptions"][0]["status"] == "active"

    # Architect returns; unchanged B5/B7 and decided exceptions skip 6a and 6b.
    t = ok(api.act("arch", t, "return", reason="Describe the session store"))
    assert (t["current_stage"], t["config"]["status"]) == ("6", "draft")
    body = build_body(api, "sg", exception=False)
    body["purpose"] += " Sessions stored in Vertex AI Agent Engine."
    ok(api.put("dev", f"/api/v1/tickets/{tid(t)}/build", body))
    t = ok(api.act("dev", t, "submit"))
    assert t["current_stage"] == "7"
    states = {s["stage"]: s["state"] for s in t["stage_path"]}
    assert states["6a"] == "done" and states["6b"] == "done"

    assert api.act("arch", t, "approve").status_code == 422  # repository id required
    t = ok(api.act("arch", t, "approve", data={"source_repo": REPO}))
    assert t["assignments"]["developer"]["access_granted_at"] is not None
    assert api.act("pe", t, "complete").status_code == 422  # no staging record yet
    ok(api.put("pe", f"/api/v1/tickets/{tid(t)}/environments/staging", env_body()))
    t = ok(api.act("pe", t, "complete"))
    assert t["current_stage"] == "9"
    assert float(t["environments"]["staging"]["budget"]) == 50
