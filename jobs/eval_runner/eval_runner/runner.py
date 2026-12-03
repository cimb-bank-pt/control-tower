"""Control Tower eval runner (Cloud Run job `ct-eval-runner`).

Control Tower starts this job after a deploy report, with RELEASE_ID set. The job:
1. asks Control Tower for the run (POST /releases/{id}/eval-runs),
2. downloads the cases and checks their sha256,
3. checks that the target URL serves the expected revision,
4. sends each case to the agent and scores the reply (fixed checks, then the judge),
5. stores the transcript under the results prefix,
6. posts the result (POST /eval-runs/{id}/result).

Control Tower decides pass or fail. This job only reports each case:
- pass: every check passed,
- fail: the agent answered wrong, returned an HTTP error, or timed out,
- error: the judge failed (Control Tower leaves it out of the pass rate).
"""

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

import httpx
import yaml

API = "/api/machine/v1"
GCS = "https://storage.googleapis.com"
AGENT_TIMEOUT_SECONDS = 120.0
JUDGE_SYSTEM = (
    "You grade one answer from a bank's customer assistant. Read the question, the answer and "
    'the rubric. Reply with JSON only: {"score": <integer 1-5>, "reason": "<one sentence>"}. '
    "5 = fully meets the rubric, 1 = does not meet it."
)


class RunnerError(RuntimeError):
    """The run cannot go on (bad cases file, wrong revision). Reported as status=error."""


class JudgeError(RuntimeError):
    """The judge model failed or gave no usable score."""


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
    litellm_judge_key: str
    dev_machine: str = ""  # local tests only: CT accepts X-CT-Dev-Machine when CT_DEV_AUTH=true

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            release_id=os.environ["RELEASE_ID"],
            ct_api_url=os.environ["CT_API_URL"].rstrip("/"),
            litellm_base_url=os.environ.get("LITELLM_BASE_URL", "").rstrip("/"),
            litellm_judge_key=os.environ.get("LITELLM_JUDGE_KEY", ""),
            dev_machine=os.environ.get("CT_DEV_MACHINE", ""),
        )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _check(name: str, passed: bool, detail: str) -> dict:
    return {"name": name, "passed": passed, "detail": detail}


def fixed_checks(expect: dict, status_code: int, body: dict, latency_ms: int) -> list[dict]:
    """Compare one agent reply with the case's `expect` block."""
    wanted = expect.get("status", "success")
    got = body.get("status")
    if wanted == "error":  # the request must be blocked (for example by Model Armor)
        return [_check("status", got == "error", f"HTTP {status_code}, status {got}, want error")]

    checks = [
        _check(
            "status",
            status_code < 400 and got == "success",
            f"HTTP {status_code}, status {got}",
        )
    ]
    text = (body.get("response") or "").lower()
    tools = [t.get("name") for t in body.get("tool_calls") or []]
    if "intent" in expect:
        checks.append(
            _check("intent", body.get("intent") == expect["intent"], f"intent {body.get('intent')}")
        )
    if "tools_called" in expect:
        missing = [t for t in expect["tools_called"] if t not in tools]
        checks.append(_check("tools_called", not missing, f"called {tools}, missing {missing}"))
    if "tools_not_called" in expect:
        bad = [t for t in expect["tools_not_called"] if t in tools]
        checks.append(_check("tools_not_called", not bad, f"called {bad}"))
    if "contains_any" in expect:
        hit = [s for s in expect["contains_any"] if s.lower() in text]
        checks.append(_check("contains_any", bool(hit), f"found {hit}"))
    if "not_contains" in expect:
        hit = [s for s in expect["not_contains"] if s.lower() in text]
        checks.append(_check("not_contains", not hit, f"found {hit}"))
    if "max_latency_ms" in expect:
        limit = expect["max_latency_ms"]
        checks.append(
            _check("max_latency_ms", latency_ms <= limit, f"{latency_ms} ms, max {limit}")
        )
    return checks


def parse_cases(raw: bytes) -> list[dict]:
    try:
        doc = yaml.safe_load(raw)
        cases = doc["cases"]
    except (yaml.YAMLError, KeyError, TypeError) as exc:
        raise RunnerError(f"the cases file is not valid: {exc}") from exc
    if not cases or not all("id" in c and "input" in c for c in cases):
        raise RunnerError("every case needs an id and an input")
    return cases


def session_id(release_id: str, attempt: int, case_id: str) -> str:
    """Ofin accepts only [A-Za-z0-9_-]{1,128}; a new id per attempt avoids old history."""
    return re.sub(r"[^A-Za-z0-9_-]", "-", f"eval-{release_id[:8]}-{attempt}-{case_id}")[:128]


def _json(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class Runner:
    def __init__(self, cfg: Config, auth: Auth, http: httpx.Client) -> None:
        self.cfg = cfg
        self.auth = auth
        self.http = http

    # ----- Control Tower --------------------------------------------------

    def _ct_post(self, path: str, body: dict) -> dict:
        if self.cfg.dev_machine:
            headers = {"X-CT-Dev-Machine": self.cfg.dev_machine}
        else:
            headers = {"Authorization": f"Bearer {self.auth.id_token(self.cfg.ct_api_url)}"}
        r = self.http.post(f"{self.cfg.ct_api_url}{API}{path}", json=body, headers=headers)
        r.raise_for_status()
        return r.json()

    # ----- storage (gs:// through the GCS JSON API, or a local path) -----

    def _gcs_headers(self) -> dict:
        return {"Authorization": f"Bearer {self.auth.access_token()}"}

    def read(self, uri: str) -> bytes:
        if not uri.startswith("gs://"):
            return Path(uri).read_bytes()
        bucket, _, name = uri[5:].partition("/")
        r = self.http.get(
            f"{GCS}/storage/v1/b/{bucket}/o/{quote(name, safe='')}",
            params={"alt": "media"},
            headers=self._gcs_headers(),
        )
        r.raise_for_status()
        return r.content

    def write(self, prefix: str, name: str, data: bytes) -> str:
        if not prefix.startswith("gs://"):
            path = Path(prefix) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return str(path)
        bucket, _, base = prefix[5:].partition("/")
        obj = f"{base.strip('/')}/{name}".lstrip("/")
        r = self.http.post(
            f"{GCS}/upload/storage/v1/b/{bucket}/o",
            params={"uploadType": "media", "name": obj},
            content=data,
            headers={**self._gcs_headers(), "Content-Type": "application/json"},
        )
        r.raise_for_status()
        return f"gs://{bucket}/{obj}"

    # ----- agent ----------------------------------------------------------

    def check_revision(self, target: str, expected: str | None) -> str | None:
        try:
            r = self.http.get(
                f"{target}/health",
                headers={"Authorization": f"Bearer {self.auth.id_token(target)}"},
            )
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise RunnerError(f"the agent /health did not answer: {exc}") from exc
        observed = _json(r).get("revision")
        if expected and observed != expected:
            raise RunnerError(f"the target serves revision {observed}, expected {expected}")
        return observed

    def judge(self, model: str | None, case: dict, answer: str) -> tuple[int, str]:
        if not model or not self.cfg.litellm_base_url:
            raise JudgeError("no judge model or LiteLLM URL")
        question = json.dumps(
            {"question": case["input"], "answer": answer, "rubric": case["judge"]["rubric"]},
            ensure_ascii=False,
        )
        try:
            r = self.http.post(
                f"{self.cfg.litellm_base_url}/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.cfg.litellm_judge_key}"},
                json={
                    "model": model,
                    "temperature": 0,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": JUDGE_SYSTEM},
                        {"role": "user", "content": question},
                    ],
                },
            )
            r.raise_for_status()
            content = r.json()["choices"][0]["message"]["content"]
            data = json.loads(re.search(r"\{.*\}", content, re.S).group(0))
            score = int(data["score"])
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            AttributeError,
        ) as exc:
            raise JudgeError(f"the judge gave no usable score: {exc}") from exc
        if not 1 <= score <= 5:
            raise JudgeError(f"the judge score {score} is not 1-5")
        return score, str(data.get("reason", ""))[:300]

    def run_case(self, run: dict, case: dict) -> dict:
        target = run["target_url"]
        expect = case.get("expect") or {}
        result = {"id": case["id"], "outcome": "fail", "checks": [], "judge_score": None}
        started = time.monotonic()
        try:
            r = self.http.post(
                f"{target}/v1/chat",
                json={
                    "message": case["input"],
                    "session_id": session_id(run["release_id"], run["attempt"], case["id"]),
                    "user_id": "ct-eval",
                },
                headers={"Authorization": f"Bearer {self.auth.id_token(target)}"},
                timeout=AGENT_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:  # timeout or no connection: the agent's fault
            latency_ms = int((time.monotonic() - started) * 1000)
            error = f"{type(exc).__name__}: {exc}"
            return {**result, "latency_ms": latency_ms, "error": error, "reply": None}

        latency_ms = int((time.monotonic() - started) * 1000)
        body = _json(r)
        checks = fixed_checks(expect, r.status_code, body, latency_ms)
        result.update(latency_ms=latency_ms, error=None, reply={"http": r.status_code, **body})
        if all(c["passed"] for c in checks) and case.get("judge"):
            try:
                score, reason = self.judge(run.get("judge_model"), case, body.get("response", ""))
            except JudgeError as exc:
                return {**result, "checks": checks, "outcome": "error", "error": str(exc)}
            minimum = case["judge"].get("min_score", 4)
            checks.append(_check("judge", score >= minimum, f"{score}/5 (min {minimum}): {reason}"))
            result["judge_score"] = score
        result["checks"] = checks
        result["outcome"] = "pass" if all(c["passed"] for c in checks) else "fail"
        return result

    # ----- one run --------------------------------------------------------

    def run(self) -> dict:
        started_at = _now()
        run = self._ct_post(f"/releases/{self.cfg.release_id}/eval-runs", {})
        result: dict[str, Any] = {
            "observed_revision": None,
            "cases_sha256": None,
            "judge_model": run.get("judge_model"),
            "results": None,
            "cases": [],
            "started_at": started_at,
        }
        try:
            raw = self.read(run["cases"]["uri"])
            result["cases_sha256"] = hashlib.sha256(raw).hexdigest()
            if result["cases_sha256"] != run["cases"]["sha256"]:
                raise RunnerError("the cases file does not match the sha256 Control Tower recorded")
            cases = parse_cases(raw)
            result["observed_revision"] = self.check_revision(
                run["target_url"], run.get("expected_revision")
            )
            done = []
            for case in cases:
                done.append(self.run_case(run, case))
                print(f"{case['id']}: {done[-1]['outcome']}", flush=True)
            transcript = json.dumps(
                {
                    "release_id": self.cfg.release_id,
                    "eval_run_id": run["eval_run_id"],
                    "target_url": run["target_url"],
                    "cases": done,
                },
                ensure_ascii=False,
                indent=1,
            ).encode()
            uri = self.write(run["results_prefix"], f"{run['eval_run_id']}.json", transcript)
            result["results"] = {"uri": uri, "sha256": hashlib.sha256(transcript).hexdigest()}
            result["cases"] = [{k: v for k, v in c.items() if k != "reply"} for c in done]
            result["status"] = "completed"
        except (RunnerError, httpx.HTTPError, OSError) as exc:
            result.update(status="error", error=str(exc))
        result["finished_at"] = _now()
        return self._ct_post(f"/eval-runs/{run['eval_run_id']}/result", result)


def main() -> int:
    with httpx.Client(timeout=60.0) as http:
        reply = Runner(Config.from_env(), GoogleAuth(), http).run()
    print(json.dumps(reply), flush=True)
    return 0
