"""Sanity job with fake Control Tower, Google APIs and LiteLLM (httpx MockTransport)."""

import json

import httpx
import pytest

from sanity.job import Config, Sanity

CT = "https://ct.test"
LLM = "https://litellm.test"
PROJECT = "devx-cimb-ct-poc"
CONTEXT = {
    "release_id": "rel-1",
    "project": PROJECT,
    "region": "asia-southeast2",
    "agent_service_account": f"agt-ofin-prod@{PROJECT}.iam.gserviceaccount.com",
    "litellm_key_alias": "ofin-prod",
    "service": "aix-agent-financial-advisor-prod",
    "revision": "aix-agent-financial-advisor-prod-r1a2b3c4",
    "eval_window": {"start": "2026-12-01T10:00:00Z", "end": "2026-12-01T10:05:00Z"},
    "expected_attributes": {"ct.release_id": "rel-1", "ct.agent_identifier": "ofin"},
    "required": ["no_direct_model_access", "gateway_routing", "guardrails", "traces"],
    "settings": {
        "vertex_permissions": ["aiplatform.endpoints.predict"],
        "min_calls": 2,
        "model_armor_template": "athena-model-armor",
        "model_armor_location": "asia-southeast1",
        "trace_wait_seconds": 60,
    },
}


class FakeAuth:
    def id_token(self, audience: str) -> str:
        return "id"

    def access_token(self) -> str:
        return "access"


class World:
    def __init__(self):
        self.access = "CANNOT_ACCESS"
        self.logs = [
            {"startTime": "2026-12-01T10:01:00Z", "model": "gemini-3.5-flash-sg"},
            {"startTime": "2026-12-01T10:02:00+00:00", "model": "gemini-3.5-flash-sg"},
            {"startTime": "2026-12-01T09:00:00Z", "model": "gemini-3.5-flash-sg"},  # before window
        ]
        self.template_filters = {
            "piAndJailbreakFilterSettings": {"filterEnforcement": "ENABLED"},
            "raiSettings": {"raiFilters": [{"filterType": "DANGEROUS"}]},
        }
        self.guardrails = [
            {
                "guardrail_name": "model-armor",
                "litellm_params": {
                    "guardrail": "model_armor",
                    "mode": ["pre_call", "post_call"],
                    "default_on": True,
                },
            }
        ]
        self.trace_polls = [[{"traceId": "t1"}]]  # one answer per poll; the last one repeats
        self.trace_filters = []
        self.posted = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        base = f"{url.scheme}://{url.host}{url.path}"
        if base == f"{CT}/api/machine/v1/releases/rel-1/sanity-runs":
            return httpx.Response(201, json=CONTEXT)
        if base == f"{CT}/api/machine/v1/releases/rel-1/sanity-results":
            self.posted = json.loads(request.content)
            return httpx.Response(200, json={"decision": "passed"})
        if base.startswith("https://policytroubleshooter.googleapis.com"):
            return httpx.Response(200, json={"overallAccessState": self.access})
        if base == f"{LLM}/key/list":
            alias = url.params["key_alias"]
            return httpx.Response(200, json={"keys": [{"key_alias": alias, "token": "hash-1"}]})
        if base == f"{LLM}/spend/logs":
            assert url.params["api_key"] == "hash-1"
            return httpx.Response(200, json=self.logs)
        if base == f"{LLM}/guardrails/list":
            return httpx.Response(200, json={"guardrails": self.guardrails})
        if base.startswith("https://modelarmor.asia-southeast1.rep.googleapis.com"):
            return httpx.Response(200, json={"filterConfig": self.template_filters})
        if base == f"https://cloudtrace.googleapis.com/v1/projects/{PROJECT}/traces":
            self.trace_filters.append(url.params["filter"])
            answer = self.trace_polls.pop(0) if len(self.trace_polls) > 1 else self.trace_polls[0]
            return httpx.Response(200, json={"traces": answer})
        raise AssertionError(f"unexpected request {url}")

    def run(self) -> dict:
        cfg = Config(
            release_id="rel-1", ct_api_url=CT, litellm_base_url=LLM, litellm_viewer_key="v"
        )
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds

        with httpx.Client(transport=httpx.MockTransport(self.handler)) as http:
            Sanity(cfg, FakeAuth(), http, sleep=sleep, clock=lambda: now[0]).run()
        return {r["check"]: r for r in self.posted["results"]}


@pytest.fixture
def world():
    return World()


def test_all_four_pass_and_others_skipped(world):
    results = world.run()
    for check in CONTEXT["required"]:
        assert results[check]["result"] == "passed", results[check]
    assert results["gateway_routing"]["evidence"]["calls"] == 2
    assert world.trace_filters[0] == "+ct.release_id:rel-1 +ct.agent_identifier:ofin"
    for check in ("vpcsc_perimeter", "cmek", "psc_routing", "residency"):
        assert results[check]["result"] == "skipped"


@pytest.mark.parametrize("state", ["CAN_ACCESS", "UNKNOWN_INFO"])
def test_vertex_access_not_proven_fails(world, state):
    world.access = state
    assert world.run()["no_direct_model_access"]["result"] == "failed"


def test_too_few_gateway_calls_fail(world):
    world.logs = world.logs[:1]
    assert world.run()["gateway_routing"]["result"] == "failed"


def test_guardrail_missing_in_litellm_fails(world):
    world.guardrails = []
    assert world.run()["guardrails"]["result"] == "failed"


def test_jailbreak_filter_off_fails(world):
    world.template_filters["piAndJailbreakFilterSettings"]["filterEnforcement"] = "DISABLED"
    assert world.run()["guardrails"]["result"] == "failed"


def test_traces_found_on_a_later_poll(world):
    world.trace_polls = [[], [], [{"traceId": "t9"}]]
    result = world.run()["traces"]
    assert result["result"] == "passed"
    assert result["evidence"]["trace_ids"] == ["t9"]


def test_no_traces_until_the_wait_ends_fails(world):
    world.trace_polls = [[]]
    assert world.run()["traces"]["result"] == "failed"
    assert len(world.trace_filters) == 5  # polls at 0, 15, 30, 45 and 60 seconds


def test_check_that_cannot_run_fails(world):
    def broken(request):
        if request.url.host == "policytroubleshooter.googleapis.com":
            return httpx.Response(403, json={"error": "denied"})
        return world.handler(request)

    cfg = Config(release_id="rel-1", ct_api_url=CT, litellm_base_url=LLM, litellm_viewer_key="v")
    with httpx.Client(transport=httpx.MockTransport(broken)) as http:
        Sanity(cfg, FakeAuth(), http, sleep=lambda s: None).run()
    result = {r["check"]: r for r in world.posted["results"]}["no_direct_model_access"]
    assert result["result"] == "failed"
    assert "could not run" in result["detail"]
