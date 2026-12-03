"""Machine API (/api/machine/v1) for the pipelines and Control Tower's own jobs.

Every caller signs in with a Google service-account ID token; each endpoint has its
own allow-list key (see Settings.machine_allowlist). Jobs that a call should start
run after the commit (_start_jobs), so a job never sees uncommitted data.
"""

import uuid

import requests
from fastapi import APIRouter, Depends, Header
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from google.auth.exceptions import GoogleAuthError
from sqlalchemy.orm import Session

from app.auth.principal import MachinePrincipal, machine_principal, require_machine
from app.db.session import get_db
from app.services import cloud_run, commit_check_svc, env_svc, gate_svc, release_svc

router = APIRouter(prefix="/api/machine/v1")


def _start_jobs(db: Session, effects: release_svc.Effects) -> None:
    for kind, release_id in effects:
        try:
            started = cloud_run.start_job(kind, release_id)
        except (requests.RequestException, GoogleAuthError) as exc:  # pipeline sees kick_eval
            release_svc.note_job_error(db, release_id, str(exc))
            db.commit()
            continue
        if not started and kind == "eval":
            release_svc.note_job_error(db, release_id, "no job starter in this environment")
            db.commit()


def _json(payload: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(jsonable_encoder(payload), status_code=status)


# ----- build pipeline ----------------------------------------------------------------


@router.post("/commit-checks")
def commit_check(
    body: commit_check_svc.CommitCheckIn,
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, "commit-checks")
    payload = commit_check_svc.check(db, body, m.email)
    db.commit()
    return _json(payload, 201)


@router.post("/builds")
def report_build(
    body: gate_svc.BuildReportIn,
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, "builds")
    row, created = gate_svc.record_build(db, body)
    db.commit()
    payload = {"image_digest": row.image_digest, "commit_id": row.commit_id, "created": created}
    return _json(payload, 201 if created else 200)


# ----- deploy pipeline -------------------------------------------------------------------


@router.post("/gate-requests")
def gate_request(
    body: gate_svc.GateRequestIn,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, f"gate:{body.environment.value}")
    payload, status = gate_svc.request_gate(db, body, m.email, idempotency_key)
    db.commit()
    return _json(payload, status)


@router.post("/deployments")
def report_deploy(
    body: release_svc.DeployReportIn,
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, "deployments")
    payload, effects = gate_svc.report_deploy(db, body, m.email)
    db.commit()
    _start_jobs(db, effects)
    return _json(payload)


@router.get("/releases/{release_id}")
def get_release(
    release_id: uuid.UUID,
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, "releases")
    payload = release_svc.view(db, release_id, m.email)
    db.commit()  # a switch token hash may have been stored
    return _json(payload)


@router.post("/releases/{release_id}/eval:kick")
def kick_eval(
    release_id: uuid.UUID,
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, "releases")
    payload, effects = release_svc.kick_eval(db, release_id, m.email)
    db.commit()
    _start_jobs(db, effects)
    return _json(payload)


@router.post("/releases/{release_id}/traffic")
def report_traffic(
    release_id: uuid.UUID,
    body: release_svc.TrafficIn,
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, "traffic")
    payload = release_svc.report_traffic(db, release_id, body, m.email)
    db.commit()
    return _json(payload)


# ----- eval runner job ------------------------------------------------------------------------


@router.post("/releases/{release_id}/eval-runs")
def start_eval_run(
    release_id: uuid.UUID,
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, "evals")
    payload = release_svc.start_eval_run(db, release_id, m.email)
    db.commit()
    return _json(payload, 201)


@router.post("/eval-runs/{eval_run_id}/result")
def finish_eval_run(
    eval_run_id: uuid.UUID,
    body: release_svc.EvalResultIn,
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, "evals")
    payload, effects = release_svc.finish_eval_run(db, eval_run_id, body)
    db.commit()
    _start_jobs(db, effects)
    return _json(payload)


# ----- sanity job ------------------------------------------------------------------------------


@router.post("/releases/{release_id}/sanity-runs")
def start_sanity_run(
    release_id: uuid.UUID,
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, "sanity")
    payload = release_svc.start_sanity_run(db, release_id)
    db.commit()
    return _json(payload, 201)


@router.post("/releases/{release_id}/sanity-results")
def finish_sanity(
    release_id: uuid.UUID,
    body: release_svc.SanityResultsIn,
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, "sanity")
    payload = release_svc.finish_sanity(db, release_id, body)
    db.commit()
    return _json(payload)


# ----- IaC pipeline -------------------------------------------------------------------------------


@router.post("/environment-records")
def propose_environment_record(
    body: env_svc.ProposalIn,
    m: MachinePrincipal = Depends(machine_principal),
    db: Session = Depends(get_db),
):
    require_machine(m, "terraform")
    payload = env_svc.propose(db, body, m.email)
    db.commit()
    return _json(payload, 201)
