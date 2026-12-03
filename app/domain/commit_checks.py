"""May the build pipeline build (staging) or reuse (production) an image for this commit?

Pure: no database. The build pipeline asks before it builds anything.
- staging: the ticket is at stage 9 and this is the staged commit.
- production: the ticket is at stage 12 and this is the approved commit; the reply
  names the image that passed staging, so production never builds again.
"""

from dataclasses import dataclass

from app.domain.gate_checks import Check


@dataclass(frozen=True)
class CommitFacts:
    environment: str  # staging | production
    commit_id: str
    ticket_found: bool
    ticket_closed: str | None = None  # e.g. "ticket is rejected"
    stage: str | None = None
    current_commit: str | None = None
    current_commit_status: str | None = None  # staged | approved
    failed_eval_before: bool = False  # staging: this commit already failed the eval
    staging_image_digest: str | None = None  # production: image that passed staging


@dataclass(frozen=True)
class CommitDecision:
    allowed: bool
    mode: str | None  # build | reuse
    checks: list[Check]


def evaluate_commit(f: CommitFacts) -> CommitDecision:
    if not f.ticket_found:
        missing = Check(
            "repository_registered",
            False,
            "a ticket with this repository",
            None,
            "no ticket has this repository (set at stage 7)",
        )
        return CommitDecision(False, None, [missing])

    staging = f.environment == "staging"
    want_stage, want_status = ("9", "staged") if staging else ("12", "approved")
    checks = [
        Check("repository_registered", True),
        Check(
            "ticket_open",
            f.ticket_closed is None,
            "open",
            f.ticket_closed or "open",
            f.ticket_closed or "",
        ),
        Check(
            "ticket_stage",
            f.stage == want_stage,
            want_stage,
            f.stage,
            "" if f.stage == want_stage else f"the ticket must be at stage {want_stage}",
        ),
    ]
    commit_ok = f.current_commit == f.commit_id and f.current_commit_status == want_status
    checks.append(
        Check(
            "commit_matches",
            commit_ok,
            f.current_commit,
            f.commit_id,
            "" if commit_ok else _commit_mismatch(f, staging),
        )
    )
    if staging:
        checks.append(
            Check(
                "not_failed_before",
                not f.failed_eval_before,
                "a commit that has not failed the eval",
                "failed before" if f.failed_eval_before else "new",
                "this commit already failed the eval; record a new one"
                if f.failed_eval_before
                else "",
            )
        )
    else:
        checks.append(
            Check(
                "staging_image_known",
                f.staging_image_digest is not None,
                "the image that passed staging",
                f.staging_image_digest,
                "" if f.staging_image_digest else "no image passed staging for this commit",
            )
        )
    allowed = all(c.passed for c in checks)
    return CommitDecision(allowed, ("build" if staging else "reuse") if allowed else None, checks)


def _commit_mismatch(f: CommitFacts, staging: bool) -> str:
    """Why this commit may not go on: none recorded, another one recorded, or not yet approved."""
    if not f.current_commit:
        if staging:
            return "no commit is recorded for this version; record this commit at stage 9 first"
        return "no commit is approved for production; only the commit approved at stage 11 can go"
    recorded = f.current_commit[:12]
    if f.current_commit != f.commit_id:
        if staging:
            return (
                f"this is not the recorded commit ({recorded}); tag the recorded commit, "
                "or record this one at stage 9"
            )
        return f"this is not the commit approved at stage 11 ({recorded})"
    if staging:
        status = f.current_commit_status
        return f"this commit is {status}, not staged; record a new commit at stage 9"
    return "this commit is not approved for production yet; it needs the approval at stage 11"
