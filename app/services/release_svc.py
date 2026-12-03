"""After the gate said "allowed": one release per deploy token (slice 2).

The deploy pipeline reports the deploy, then polls GET /releases/{id}. Control
Tower starts the eval runner job; in production, after a passed eval, the sanity
job. The jobs report back with their own service accounts. Control Tower decides
every step and, in production, hands out a one-time switch token at the end.

Functions that should start a job return "effects"; the route starts the job
after the database commit, so the job never sees an uncommitted state.
"""

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

import jwt
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.enums import DeployResult, Environment, EvalPhase, ReleaseState
from app.domain.eval_gate import EvalRules, decide_eval
from app.domain.release_states import (
    UNFINISHED,
    ReleaseStateError,
    next_action,
    next_state,
)
from app.models import (
    AgentConfig,
    BuildReport,
    ConfigEnvironment,
    EvalRun,
    EvalScore,
    GateRequest,
    Release,
    SanityCheck,
    Ticket,
)
from app.services import cloud_run, tokens, workflow
from app.services.common import ServiceError, get_setting, now, ticket_ref

Effects = list[tuple[str, str]]  # ("eval" | "sanity", release_id)
SWITCH_TOKEN_TTL_SECONDS = 600
OPTIONAL_SANITY_CHECKS = ("vpcsc_perimeter", "cmek", "psc_routing", "residency")


class Runtime(BaseModel):
    service: str | None = None
    project: str | None = None
    region: str | None = None
    revision: str | None = None
    tag: str | None = None
    candidate_url: str | None = None
    traffic_percent: int | None = None
    previous_revision: str | None = None
    first_deploy: bool = False


class DeployReportIn(BaseModel):
    deploy_token: str
    result: DeployResult
    deploy_url: str | None = None
    runtime: Runtime = Field(default_factory=Runtime)


class EvalCaseIn(BaseModel):
    id: str
    outcome: Literal["pass", "fail", "error"]
    checks: list[dict] = Field(default_factory=list)
    judge_score: float | None = None
    latency_ms: int | None = None
    error: str | None = None


class EvalResultIn(BaseModel):
    status: Literal["completed", "error"]
    observed_revision: str | None = None
    cases_sha256: str | None = None
    judge_model: str | None = None
    results: dict | None = None  # {uri, sha256}
    cases: list[EvalCaseIn] = Field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None


class SanityResult(BaseModel):
    check: str
    result: Literal["passed", "failed", "skipped"]
    detail: str | None = None
    evidence: dict | None = None


class SanityResultsIn(BaseModel):
    results: list[SanityResult]


class TrafficIn(BaseModel):
    switch_token: str
    result: Literal["succeeded", "failed"]
    observed: dict | None = None  # {revision, percent}


# ----- helpers -----------------------------------------------------------------


def _load(db: Session, release_id: uuid.UUID) -> Release:
    release = db.scalar(select(Release).where(Release.release_id == release_id).with_for_update())
    if release is None:
        raise ServiceError(404, "not_found", "release not found")
    return release


def _deployer_only(release: Release, caller: str) -> None:
    if (release.requested_by_sa or "").lower() != caller.lower():
        raise ServiceError(403, "forbidden", "only the account that asked the gate may do this")


def _move(release: Release, event: str) -> None:
    try:
        release.state = next_state(release.environment.value, release.state, event)
    except ReleaseStateError as exc:
        raise ServiceError(409, "wrong_state", str(exc)) from exc
    release.state_changed_at = now()


def _env_row(db: Session, release: Release) -> ConfigEnvironment | None:
    return db.get(ConfigEnvironment, (release.config_id, release.environment))


def _latest_eval(db: Session, release: Release) -> EvalRun | None:
    return db.scalar(
        select(EvalRun)
        .where(EvalRun.release_id == release.release_id)
        .order_by(EvalRun.attempt.desc())
        .limit(1)
    )


def _ticket(db: Session, release: Release) -> Ticket:
    return db.get(Ticket, db.get(AgentConfig, release.config_id).ticket_id)


# ----- deploy report -------------------------------------------------------------


def start(
    db: Session, gate: GateRequest, commit_id: str, runtime: Runtime
) -> tuple[Release, Effects]:
    """Called once per deploy report. A succeeded deploy waits for its eval."""
    for older in db.scalars(
        select(Release).where(
            Release.config_id == gate.config_id,
            Release.environment == gate.environment,
            Release.state.in_(UNFINISHED),
        )
    ):
        _move(older, "superseded")
    succeeded = gate.deploy_result == DeployResult.SUCCEEDED
    release = Release(
        release_id=gate.request_id,
        config_id=gate.config_id,
        environment=gate.environment,
        commit_id=commit_id,
        image_digest=gate.image_digest,
        state=ReleaseState.AWAITING_EVAL if succeeded else ReleaseState.DEPLOY_FAILED,
        requested_by_sa=gate.requested_by_sa,
        service=runtime.service,
        gcp_project=runtime.project,
        region=runtime.region,
        revision=runtime.revision,
        tag=runtime.tag,
        candidate_url=runtime.candidate_url or gate.deploy_url,
        previous_revision=runtime.previous_revision,
        traffic_percent=runtime.traffic_percent,
        first_deploy=runtime.first_deploy,
        eval_attempts=0,
        sanity_attempts=0,
    )
    db.add(release)
    db.flush()
    if not succeeded:
        return release, []
    if get_setting(db, "release_checks")["eval"]:
        return release, [("eval", str(release.release_id))]
    _move(release, "eval_skipped")
    return release, _after_eval(db, release, None, "the quality check is turned off")


def _after_eval(db: Session, release: Release, run: EvalRun | None, reason: str) -> Effects:
    """Ticket effects of the eval, then (production) the sanity job or its skip."""
    workflow.after_eval(db, release, run, reason)
    if release.state != ReleaseState.AWAITING_SANITY:
        return []
    if get_setting(db, "release_checks")["sanity"]:
        return [("sanity", str(release.release_id))]
    _move(release, "sanity_skipped")
    return []


def summary(db: Session, release: Release) -> dict:
    config = db.get(AgentConfig, release.config_id)
    ticket = db.get(Ticket, config.ticket_id)
    gate = db.get(GateRequest, release.release_id)
    return {
        "request_id": release.release_id,
        "release_id": release.release_id,
        "release_state": release.state.value,
        "deploy_result": gate.deploy_result.value if gate.deploy_result else None,
        "ticket_stage": ticket.current_stage.value if ticket.current_stage else None,
        "ticket_status": ticket.status.value,
        "config_status": config.status.value,
    }


def note_job_error(db: Session, release_id: str, error: str) -> None:
    release = _load(db, uuid.UUID(release_id))
    release.last_error = f"could not start the job: {error}"[:500]
    db.flush()


# ----- GET /releases/{id} and kick ----------------------------------------------------


def view(db: Session, release_id: uuid.UUID, caller: str) -> dict:
    release = _load(db, release_id)
    _deployer_only(release, caller)
    ticket = _ticket(db, release)
    run = _latest_eval(db, release)
    sanity = db.scalars(
        select(SanityCheck)
        .where(SanityCheck.release_id == release.release_id)
        .order_by(SanityCheck.run_at)
    ).all()
    switch = None
    if release.environment == Environment.PRODUCTION and release.state in (
        ReleaseState.AWAITING_SWITCH,
        ReleaseState.SWITCH_FAILED,
    ):
        token, expires = tokens.mint(
            {
                "jti": str(release.release_id),
                "ct_revision": release.revision,
                "ct_service": release.service,
            },
            SWITCH_TOKEN_TTL_SECONDS,
            tokens.TRAFFIC,
        )
        release.switch_token_hash = tokens.token_hash(token)
        release.switch_token_expires_at = expires
        switch = {
            "token": token,
            "revision": release.revision,
            "service": release.service,
            "project": release.gcp_project,
            "region": release.region,
            "expires_at": expires,
        }
    db.flush()
    return {
        "release_id": release.release_id,
        "environment": release.environment.value,
        "state": release.state.value,
        "next": next_action(release.state, job_start_failed=bool(release.last_error)),
        "reason": release.last_error or (run.error if run else None),
        "ticket": {
            "ref": ticket_ref(ticket),
            "stage": ticket.current_stage.value if ticket.current_stage else None,
            "status": ticket.status.value,
        },
        "eval": _eval_view(run),
        "sanity": [{"check": c.check_name, "result": c.result, "detail": c.detail} for c in sanity],
        "switch": switch,
    }


def _eval_view(run: EvalRun | None) -> dict | None:
    if run is None:
        return None
    return {
        "status": run.status,
        "decision": run.decision,
        "pass_rate": run.pass_rate,
        "threshold": run.threshold,
        "passed": run.passed,
        "failed": run.failed,
        "errors": run.errors,
        "total": run.total,
    }


def kick_eval(db: Session, release_id: uuid.UUID, caller: str) -> tuple[dict, Effects]:
    release = _load(db, release_id)
    _deployer_only(release, caller)
    retry_states = {ReleaseState.AWAITING_EVAL, ReleaseState.EVAL_ERROR}
    if release.environment == Environment.PRODUCTION:
        retry_states.add(ReleaseState.EVAL_FAILED)
    if release.state not in retry_states:
        raise ServiceError(409, "wrong_state", f"the release is {release.state.value}")
    release.last_error = None
    db.flush()
    return view(db, release_id, caller), [("eval", str(release.release_id))]


# ----- eval runner job ---------------------------------------------------------------


def start_eval_run(db: Session, release_id: uuid.UUID, caller: str) -> dict:
    release = _load(db, release_id)
    run = db.scalar(
        select(EvalRun).where(EvalRun.release_id == release.release_id, EvalRun.status == "running")
    )
    if run is None:
        _move(release, "eval_started")
        release.eval_attempts += 1
        release.last_error = None
        build = db.get(BuildReport, release.image_digest)
        rules = get_setting(db, "eval_rules")
        production = release.environment == Environment.PRODUCTION
        run = EvalRun(
            release_id=release.release_id,
            config_id=release.config_id,
            phase=EvalPhase.PRODUCTION if production else EvalPhase.STAGING,
            attempt=release.eval_attempts,
            status="running",
            cases_uri=build.eval_cases_uri if build else None,
            cases_sha256=build.eval_cases_sha256 if build else None,
            judge_model=rules["judge_model"],
            requested_by_sa=caller,
            deadline_at=now() + timedelta(minutes=rules["deadline_minutes"]),
        )
        db.add(run)
        db.flush()
    return {
        "eval_run_id": run.eval_run_id,
        "attempt": run.attempt,
        "release_id": release.release_id,
        "environment": release.environment.value,
        "target_url": release.candidate_url,
        "expected_revision": release.revision,
        "cases": {"uri": run.cases_uri, "sha256": run.cases_sha256},
        "results_prefix": f"releases/{release.release_id}/{run.eval_run_id}",
        "deadline_at": run.deadline_at,
        "min_cases": get_setting(db, "eval_rules")["min_cases"],
        "judge_model": run.judge_model,
    }


def _threshold(db: Session, release: Release) -> Decimal:
    ticket = _ticket(db, release)
    tier = ticket.risk_tier.value if ticket.risk_tier else "tier_2"
    return Decimal(str(get_setting(db, "quality_threshold")[release.environment.value][tier]))


def finish_eval_run(
    db: Session, eval_run_id: uuid.UUID, body: EvalResultIn
) -> tuple[dict, Effects]:
    run = db.scalar(select(EvalRun).where(EvalRun.eval_run_id == eval_run_id).with_for_update())
    if run is None:
        raise ServiceError(404, "not_found", "eval run not found")
    release = _load(db, run.release_id)
    if run.status != "running":
        return _eval_result(run, release), []

    runner_error = body.error if body.status == "error" else None
    if body.status == "error" and not runner_error:
        runner_error = "the runner reported an error"
    if release.revision and body.observed_revision and body.observed_revision != release.revision:
        runner_error = (
            f"the runner reached revision {body.observed_revision}, not {release.revision}"
        )
    if run.cases_sha256 and body.cases_sha256 != run.cases_sha256:
        runner_error = "the test cases differ from the ones reported with the build"
    rules = get_setting(db, "eval_rules")
    threshold = _threshold(db, release)
    decision = decide_eval(
        [c.outcome for c in body.cases],
        EvalRules(threshold, rules["min_cases"], Decimal(str(rules["max_error_rate"]))),
        runner_error,
    )
    run.status = "error" if decision.decision == "error" else "completed"
    run.decision = decision.decision
    run.total, run.passed, run.failed, run.errors = (
        decision.total,
        decision.passed,
        decision.failed,
        decision.errors,
    )
    run.pass_rate, run.threshold = decision.pass_rate, threshold
    run.results_uri = (body.results or {}).get("uri")
    run.results_sha256 = (body.results or {}).get("sha256")
    run.judge_model = body.judge_model or run.judge_model
    run.observed_revision = body.observed_revision
    run.error = None if decision.decision == "passed" else decision.reason
    run.finished_at = body.finished_at or now()
    for case in body.cases:
        db.add(
            EvalScore(
                eval_run_id=run.eval_run_id,
                config_id=run.config_id,
                case_id=case.id,
                outcome=case.outcome,
                judge_score=case.judge_score,
                latency_ms=case.latency_ms,
                checks=case.checks,
                error=case.error,
            )
        )
    db.flush()

    effects: Effects = []
    if release.state == ReleaseState.EVAL_RUNNING:  # not superseded meanwhile
        _move(release, f"eval_{decision.decision}")
        effects = _after_eval(db, release, run, decision.reason)
    db.flush()
    return _eval_result(run, release), effects


def _eval_result(run: EvalRun, release: Release) -> dict:
    return {
        "eval_run_id": run.eval_run_id,
        "decision": run.decision,
        "pass_rate": run.pass_rate,
        "threshold": run.threshold,
        "release_state": release.state.value,
        "reason": run.error,
    }


# ----- sanity job ------------------------------------------------------------------------


def start_sanity_run(db: Session, release_id: uuid.UUID) -> dict:
    release = _load(db, release_id)
    _move(release, "sanity_started")
    release.sanity_attempts += 1
    env_row = _env_row(db, release)
    ticket = _ticket(db, release)
    run = _latest_eval(db, release)
    rules = get_setting(db, "sanity_rules")
    db.flush()
    return {
        "release_id": release.release_id,
        "project": release.gcp_project or env_row.gcp_project,
        "region": release.region,
        "agent_service_account": env_row.service_account_email,
        "litellm_key_alias": env_row.litellm_key_alias,
        "service": release.service,
        "revision": release.revision,
        "eval_window": {"start": run.started_at, "end": run.finished_at} if run else None,
        "expected_attributes": {
            "ct.release_id": str(release.release_id),
            "ct.environment": release.environment.value,
            "ct.agent_identifier": ticket.agent_identifier,
        },
        "required": rules["required"],
        "settings": {k: v for k, v in rules.items() if k != "required"},
    }


def finish_sanity(db: Session, release_id: uuid.UUID, body: SanityResultsIn) -> dict:
    release = _load(db, release_id)
    if release.state != ReleaseState.SANITY_RUNNING:
        raise ServiceError(409, "wrong_state", f"the release is {release.state.value}")
    results = {r.check: r for r in body.results}
    for name in OPTIONAL_SANITY_CHECKS:
        results.setdefault(name, SanityResult(check=name, result="skipped", detail="not in scope"))
    for r in results.values():
        db.add(
            SanityCheck(
                config_id=release.config_id,
                release_id=release.release_id,
                check_name=r.check,
                passed=r.result == "passed",
                result=r.result,
                detail=r.detail,
                evidence=r.evidence,
            )
        )
    required = get_setting(db, "sanity_rules")["required"]
    failed = [name for name in required if name not in results or results[name].result != "passed"]
    _move(release, "sanity_failed" if failed else "sanity_passed")
    db.flush()
    workflow.after_sanity(db, release, failed)
    return {"decision": "failed" if failed else "passed", "release_state": release.state.value}


# ----- traffic switch ------------------------------------------------------------------------


def report_traffic(db: Session, release_id: uuid.UUID, body: TrafficIn, caller: str) -> dict:
    release = _load(db, release_id)
    _deployer_only(release, caller)
    try:
        claims = tokens.get_signer().verify(body.switch_token, audience=tokens.TRAFFIC)
    except jwt.PyJWTError as exc:
        raise ServiceError(401, "invalid_token", "the switch token is not valid") from exc
    if claims["jti"] != str(release.release_id) or release.switch_token_hash != tokens.token_hash(
        body.switch_token
    ):
        raise ServiceError(401, "invalid_token", "this switch token is not the current one")

    succeeded = body.result == "succeeded"
    if succeeded:
        percent = cloud_run.serving_percent(
            release.gcp_project, release.region, release.service, release.revision
        )
        if percent is not None and percent < 100:
            succeeded = False
            release.last_error = f"Cloud Run shows {percent}% on {release.revision}, not 100%"
    _move(release, "switch_succeeded" if succeeded else "switch_failed")
    release.switch_token_hash = None
    db.flush()
    if succeeded:
        release.last_error = None
        workflow.after_switch(db, release)
    ticket = _ticket(db, release)
    return {"release_state": release.state.value, "ticket_status": ticket.status.value}
