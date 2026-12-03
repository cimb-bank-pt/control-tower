"""The two Cloud Run calls Control Tower makes itself.

- start_job: run the eval runner or the sanity job for one release
  (env override RELEASE_ID). CT_JOB_STARTER=none turns this off.
- serving_percent: how much traffic a revision gets, read before going live.
  CT_TRAFFIC_VERIFY=trust skips the read (local and tests only).
"""

from app.config import get_settings

RUN_API = "https://run.googleapis.com/v2"


def _session():
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    return AuthorizedSession(credentials)


def start_job(kind: str, release_id: str) -> bool:
    """kind: eval | sanity. Returns False when no job starter is set."""
    s = get_settings()
    if s.job_starter != "cloud_run":
        return False
    job = s.eval_job if kind == "eval" else s.sanity_job
    url = f"{RUN_API}/projects/{s.jobs_project}/locations/{s.jobs_region}/jobs/{job}:run"
    body = {
        "overrides": {
            "containerOverrides": [{"env": [{"name": "RELEASE_ID", "value": release_id}]}]
        }
    }
    resp = _session().post(url, json=body, timeout=30)
    resp.raise_for_status()
    return True


def serving_percent(project: str, region: str, service: str, revision: str) -> int | None:
    """Percent of traffic on the revision; None when CT_TRAFFIC_VERIFY=trust."""
    if get_settings().traffic_verify == "trust":
        return None
    url = f"{RUN_API}/projects/{project}/locations/{region}/services/{service}"
    resp = _session().get(url, timeout=30)
    resp.raise_for_status()
    return sum(
        t.get("percent", 0)
        for t in resp.json().get("trafficStatuses", [])
        if t.get("revision") == revision
    )
