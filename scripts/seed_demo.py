"""Create demo tickets through the real API of a running Control Tower.

    uv run python scripts/seed_demo.py                    # Ofin (CT-1) up to stage 9
    uv run python scripts/seed_demo.py --base-url http://localhost:8000

Uses the local dev sign-in headers (CT_DEV_AUTH=true). Every step goes through
the same API and checks as a real user, so the audit log fills up as in real use.
From stage 9 on, the real build and deploy pipelines take over.
"""

import argparse
import subprocess
import sys
from pathlib import Path

import httpx

USERS = {
    "owner": "ivy.owner@demo.local",
    "approver": "ian.approver@demo.local",
    "gov": "gina.gov@demo.local",
    "dev": "dan.dev@demo.local",
    "dpo": "dina.dpo@demo.local",
    "arch": "sara.arch@demo.local",
    "pe": "paul.platform@demo.local",
    "quality": "quinn.quality@demo.local",
    "security": "sam.security@demo.local",
    "lead": "tara.lead@demo.local",
    "admin": "admin@demo.local",
}
REPO = "AIP/aix-agent-financial-advisor"
PROJECT = "devx-cimb-ct-poc"
OFIN_SA = f"agt-ofin-dev@{PROJECT}.iam.gserviceaccount.com"
OFIN_ROLES = ["roles/cloudtrace.agent"]
OFIN_KEY = "litellm-key-ofin-dev"
# Gen AI, customer-facing (Q5=C), sensitive personal data (Q7=C) -> Tier 2.
OFIN_ANSWERS = {
    0: "B",
    1: "B",
    2: "B",
    3: "B",
    4: "C",
    5: "C",
    6: "B",
    7: "C",
    8: "B",
    9: "B",
    10: "C",
    11: "B",
}


class Client:
    def __init__(self, base_url: str) -> None:
        self.http = httpx.Client(base_url=base_url, timeout=30)

    def call(self, who: str, method: str, path: str, **kw):
        headers = {"X-CT-Dev-User": USERS[who], "X-CT-Client": "web"}
        resp = self.http.request(method, path, headers=headers, **kw)
        if resp.status_code >= 400:
            sys.exit(f"{method} {path} as {who} failed: {resp.status_code} {resp.text}")
        return resp.json()

    def act(self, who: str, t: dict, action: str, **kw) -> dict:
        body = {
            "stage": t["current_stage"],
            "action": action,
            "expected_stage": t["current_stage"],
            **kw,
        }
        t = self.call(who, "POST", f"/api/v1/tickets/{t['ticket_id']}/actions", json=body)
        print(f"  {who:9} {action:16} -> stage {t['current_stage']} ({t['status']})")
        return t


def athena_commit() -> str:
    repo = Path(__file__).resolve().parents[2] / "athena-ecosystem"
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "c67b60a5dd5ed8971160b9ad8e45c49e17795d37"


def user_id(c: Client, email: str) -> str:
    users = c.call("admin", "GET", "/api/v1/admin/users")
    return next(u["user_id"] for u in users if u["email"] == email)


def option_ids(c: Client, answers: dict[int, str]) -> list[str]:
    q = c.call("owner", "GET", "/api/v1/questionnaire")
    ai_type = q["ai_types"][answers[0]]
    return [
        o["option_id"]
        for qu in q["questions"]
        if qu["ai_type"] in (None, ai_type) and qu["question_number"] in answers
        for o in qu["options"]
        if o["label"] == answers[qu["question_number"]]
    ]


def ofin(c: Client) -> None:
    ref = c.call("owner", "GET", "/api/v1/reference")
    bu = next(
        b["business_unit_id"] for b in ref["business_units"] if b["name"] == "Wealth Management"
    )
    sg = next(m["model_id"] for m in ref["models"] if m["name"] == "gemini-3.5-flash-sg")
    print("Ofin financial advisor (Athena)")
    t = c.call(
        "owner",
        "POST",
        "/api/v1/tickets",
        json={
            "title": "Ofin financial advisor (Athena)",
            "description": "Customer-facing wealth and savings advisor on the Athena platform: "
            "intent routing, compound-interest tool, product knowledge base, "
            "PII masking and risk disclaimers. Models through the LiteLLM gateway.",
            "business_unit_id": bu,
        },
    )
    tid = t["ticket_id"]
    t = c.act("owner", t, "submit")
    t = c.act("approver", t, "approve")
    c.call(
        "owner",
        "PUT",
        f"/api/v1/tickets/{tid}/risk-answers",
        json={"option_ids": option_ids(c, OFIN_ANSWERS)},
    )
    t = c.act("owner", t, "submit")
    t = c.act("gov", t, "finalise", data={"final_tier": t["risk"]["computed_tier"]})
    t = c.act("owner", t, "assign_developer", data={"user_id": user_id(c, USERS["dev"])})
    files = {
        "file": (
            "ofin-solution-design.md",
            b"# Ofin solution design\n\nADK agent, FastAPI A2A, LiteLLM gateway.\n",
            "text/markdown",
        )
    }
    c.call("dev", "POST", f"/api/v1/tickets/{tid}/solution-doc", files=files)
    c.call(
        "dev",
        "PUT",
        f"/api/v1/tickets/{tid}/build",
        json={
            "purpose": "Answers CIMB Niaga customers' savings and mutual-fund questions; projects "
            "compound interest; quotes product documents. Used by retail customers.",
            "model_ids": [sg],
            "tools": [
                {
                    "registry_entry": "tool/finance/compound-interest",
                    "access_mode": "agent_identity",
                    "access_reason": "pure calculation, no customer data",
                },
                {
                    "registry_entry": "tool/rag/athena-kb",
                    "access_mode": "agent_identity",
                    "access_reason": "public product documents",
                },
            ],
            "called_ticket_ids": [],
            "data_sources": [
                {"source_name": "Athena knowledge base (RAG corpus)", "access_mode": "read"},
                {"source_name": "Agent Engine session store", "access_mode": "write"},
            ],
            "permissions_requested": "Read the RAG corpus; write sessions; read its LiteLLM key.",
            "personal_data_level": "sensitive",
            "requested_budget": "50",
            "exceptions": [],
        },
    )
    t = c.act("dev", t, "submit")
    t = c.act("dpo", t, "approve")
    t = c.act("arch", t, "approve", data={"source_repo": REPO})
    env = {
        "runtime": "cloud_run",
        "gcp_project": "devx-cimb-ct-poc",
        "service_account_email": OFIN_SA,
        "iam_roles": OFIN_ROLES,
        "iam_bindings": [
            {
                "resource": f"//secretmanager.googleapis.com/projects/{PROJECT}/secrets/{OFIN_KEY}",
                "role": "roles/secretmanager.secretAccessor",
            }
        ],
        "litellm_key_secret_name": OFIN_KEY,
        "litellm_key_alias": "ofin-dev",
        "vpc_egress_setting": "all-traffic",
        "config_repo_folder": "AIPC/cloudrun-athena-dev/aix-agent-financial-advisor",
    }
    c.call("pe", "PUT", f"/api/v1/tickets/{tid}/environments/staging", json=env)
    t = c.act("pe", t, "complete")
    commit = athena_commit()
    t = c.act("dev", t, "record_commit", data={"commit_id": commit})
    print(f"  stopped at stage 9; commit {commit[:12]} waits for the build pipeline")


def second_idea(c: Client) -> None:
    ref = c.call("owner", "GET", "/api/v1/reference")
    bu = next(b["business_unit_id"] for b in ref["business_units"] if b["is_sharia"])
    print("Branch FAQ assistant (Sharia BU)")
    t = c.call(
        "owner",
        "POST",
        "/api/v1/tickets",
        json={
            "title": "Branch FAQ assistant",
            "description": "Internal assistant that answers branch staff questions about Sharia "
            "savings products. Staff only.",
            "business_unit_id": bu,
        },
    )
    c.act("owner", t, "submit")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://localhost:8000")
    args = parser.parse_args()
    c = Client(args.base_url)
    ofin(c)
    second_idea(c)
    print("demo data created")


if __name__ == "__main__":
    main()
