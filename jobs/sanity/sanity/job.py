"""Control Tower sanity job (Cloud Run job `ct-sanity`).

Control Tower starts this job after a production eval passes, with RELEASE_ID set.
The job asks Control Tower for the context (POST /releases/{id}/sanity-runs), runs
four read-only checks with its own service account, and posts the results
(POST /releases/{id}/sanity-results). Control Tower decides: all four must pass
before the traffic switch.

- no_direct_model_access: Policy Troubleshooter says the agent account cannot use Vertex AI.
- gateway_routing: LiteLLM spend logs show the agent's key in use during the eval window.
- guardrails: the Model Armor template has its filters on, and LiteLLM applies it.
- traces: Cloud Trace has spans with the release's ct.* attributes.
"""

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

import httpx

API = "/api/machine/v1"
TROUBLESHOOTER = "https://policytroubleshooter.googleapis.com/v3/iam:troubleshoot"
TRACE = "https://cloudtrace.googleapis.com/v1/projects/{project}/traces"
MODEL_ARMOR = (
    "https://modelarmor.{loc}.rep.googleapis.com/v1/projects/{project}/locations/{loc}"
    "/templates/{template}"
)
TRACE_POLL_SECONDS = 15
SKIPPED = ("vpcsc_perimeter", "cmek", "psc_routing", "residency")


class Auth(Protocol):
    def id_token(self, audience: str) -> str: ...
    def access_token(self) -> str: ...


class GoogleAuth:
    """Tokens of the job's own service account (metadata server on Cloud Run)."""

    def id_token(self, audience: str) -> str:
        from google.auth.transport.requests import Request
        from google.oauth2 import id_token

        return id_token.fetch_id_token(Request(), audience)

    def access_token(self) -> str:
        import google.auth
        from google.auth.transport.requests import Request

        creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        creds.refresh(Request())
        return creds.token


@dataclass(frozen=True)
class Config:
    release_id: str
    ct_api_url: str
    litellm_base_url: str
    litellm_viewer_key: str
    dev_machine: str = ""  # local tests only: CT accepts X-CT-Dev-Machine when CT_DEV_AUTH=true

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            release_id=os.environ["RELEASE_ID"],
            ct_api_url=os.environ["CT_API_URL"].rstrip("/"),
            litellm_base_url=os.environ["LITELLM_BASE_URL"].rstrip("/"),
            litellm_viewer_key=os.environ["LITELLM_VIEWER_KEY"],
            dev_machine=os.environ.get("CT_DEV_MACHINE", ""),
        )


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _result(check: str, passed: bool, detail: str, evidence: dict | None = None) -> dict:
    return {
        "check": check,
        "result": "passed" if passed else "failed",
        "detail": detail,
        "evidence": evidence or {},
    }


class Sanity:
    def __init__(
        self,
        cfg: Config,
        auth: Auth,
        http: httpx.Client,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cfg = cfg
        self.auth = auth
        self.http = http
        self.sleep = sleep
        self.clock = clock

    def _ct_post(self, path: str, body: dict) -> dict:
        if self.cfg.dev_machine:
            headers = {"X-CT-Dev-Machine": self.cfg.dev_machine}
        else:
            headers = {"Authorization": f"Bearer {self.auth.id_token(self.cfg.ct_api_url)}"}
        r = self.http.post(f"{self.cfg.ct_api_url}{API}{path}", json=body, headers=headers)
        r.raise_for_status()
        return r.json()

    def _google(self, method: str, url: str, **kwargs) -> dict:
        headers = {"Authorization": f"Bearer {self.auth.access_token()}"}
        r = self.http.request(method, url, headers=headers, **kwargs)
        r.raise_for_status()
        return r.json()

    def _litellm(self, path: str, params: dict | None = None):
        r = self.http.get(
            f"{self.cfg.litellm_base_url}{path}",
            params=params,
            headers={"Authorization": f"Bearer {self.cfg.litellm_viewer_key}"},
        )
        r.raise_for_status()
        return r.json()

    # ----- the four checks ------------------------------------------------

    def no_direct_model_access(self, ctx: dict) -> dict:
        resource = f"//cloudresourcemanager.googleapis.com/projects/{ctx['project']}"
        states = {}
        for permission in ctx["settings"]["vertex_permissions"]:
            answer = self._google(
                "POST",
                TROUBLESHOOTER,
                json={
                    "accessTuple": {
                        "principal": ctx["agent_service_account"],
                        "fullResourceName": resource,
                        "permission": permission,
                    }
                },
            )
            states[permission] = answer.get("overallAccessState", "UNKNOWN")
        # Only a clear CANNOT_ACCESS counts; UNKNOWN_* is not proof.
        passed = bool(states) and all(s == "CANNOT_ACCESS" for s in states.values())
        detail = "the agent account cannot use Vertex AI" if passed else f"not proven: {states}"
        return _result("no_direct_model_access", passed, detail, {"access": states})

    def gateway_routing(self, ctx: dict) -> dict:
        alias = ctx["litellm_key_alias"]
        found = self._litellm("/key/list", {"key_alias": alias, "return_full_object": "true"})
        keys = [k for k in found.get("keys") or [] if k.get("key_alias") == alias]
        if not keys:
            return _result("gateway_routing", False, f"no LiteLLM key with alias {alias}")
        start = _time(ctx["eval_window"]["start"])
        end = _time(ctx["eval_window"]["end"])
        logs = self._litellm(
            "/spend/logs",
            {
                "api_key": keys[0]["token"],
                "start_date": start.date().isoformat(),
                "end_date": (end.date() + timedelta(days=1)).isoformat(),
                "summarize": "false",
            },
        )
        rows = logs if isinstance(logs, list) else logs.get("data") or []
        calls = [r for r in rows if start <= _time(r["startTime"]) <= end]
        minimum = ctx["settings"]["min_calls"]
        models = sorted({str(r.get("model")) for r in calls})
        return _result(
            "gateway_routing",
            len(calls) >= minimum,
            f"{len(calls)} calls with key {alias} in the eval window (min {minimum})",
            {"calls": len(calls), "models": models},
        )

    def guardrails(self, ctx: dict) -> dict:
        settings = ctx["settings"]
        template = self._google(
            "GET",
            MODEL_ARMOR.format(
                loc=settings["model_armor_location"],
                project=ctx["project"],
                template=settings["model_armor_template"],
            ),
        )
        filters = template.get("filterConfig", {})
        jailbreak_on = (
            filters.get("piAndJailbreakFilterSettings", {}).get("filterEnforcement") == "ENABLED"
        )
        rai_on = bool(filters.get("raiSettings", {}).get("raiFilters"))

        def applied(g: dict) -> bool:
            params = g.get("litellm_params") or {}
            mode = params.get("mode") or []
            modes = {mode} if isinstance(mode, str) else set(mode)
            return (
                params.get("guardrail") == "model_armor"
                and params.get("default_on") is True
                and {"pre_call", "post_call"} <= modes
            )

        listed = self._litellm("/guardrails/list").get("guardrails") or []
        in_gateway = any(applied(g) for g in listed)
        passed = jailbreak_on and rai_on and in_gateway
        evidence = {"jailbreak_filter": jailbreak_on, "rai_filters": rai_on, "litellm": in_gateway}
        detail = "Model Armor is on for every call" if passed else f"not on: {evidence}"
        return _result("guardrails", passed, detail, evidence)

    def traces(self, ctx: dict) -> dict:
        attrs = ctx["expected_attributes"]
        keys = ("ct.release_id", "ct.agent_identifier")
        params = {
            "startTime": ctx["eval_window"]["start"],
            "filter": " ".join(f"+{k}:{attrs[k]}" for k in keys),
            "view": "MINIMAL",
            "pageSize": 5,
        }
        url = TRACE.format(project=ctx["project"])
        deadline = self.clock() + ctx["settings"]["trace_wait_seconds"]
        while True:
            params["endTime"] = datetime.now(UTC).isoformat()
            found = self._google("GET", url, params=params).get("traces") or []
            if found:
                ids = [t.get("traceId") for t in found]
                return _result("traces", True, f"{len(found)} traces found", {"trace_ids": ids})
            if self.clock() >= deadline:
                return _result("traces", False, f"no trace matched {params['filter']}")
            self.sleep(TRACE_POLL_SECONDS)

    # ----- one run --------------------------------------------------------

    def run(self) -> dict:
        ctx = self._ct_post(f"/releases/{self.cfg.release_id}/sanity-runs", {})
        checks = {
            "no_direct_model_access": self.no_direct_model_access,
            "gateway_routing": self.gateway_routing,
            "guardrails": self.guardrails,
            "traces": self.traces,
        }
        results = []
        for name, check in checks.items():
            try:
                results.append(check(ctx))
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                results.append(_result(name, False, f"the check could not run: {exc}"))
            print(f"{name}: {results[-1]['result']}", flush=True)
        results += [
            {"check": c, "result": "skipped", "detail": "not checked in this slice"}
            for c in SKIPPED
        ]
        return self._ct_post(
            f"/releases/{self.cfg.release_id}/sanity-results", {"results": results}
        )


def main() -> int:
    with httpx.Client(timeout=60.0) as http:
        reply = Sanity(Config.from_env(), GoogleAuth(), http).run()
    print(json.dumps(reply), flush=True)
    return 0
