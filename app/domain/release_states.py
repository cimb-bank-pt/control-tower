"""Release states: what happens after the gate said "allowed". Pure: no database.

staging:    awaiting_eval -> eval_running -> completed | eval_failed | eval_error
production: awaiting_eval -> eval_running -> awaiting_sanity -> sanity_running
            -> awaiting_switch -> completed (traffic switched, live)
When a check is turned off (setting release_checks), "eval_skipped" or
"sanity_skipped" jumps over that job.
Any unfinished release becomes "superseded" when a newer one replaces it.
"""

from app.db.enums import ReleaseState as S

UNFINISHED = {
    S.AWAITING_EVAL,
    S.EVAL_RUNNING,
    S.EVAL_ERROR,
    S.AWAITING_SANITY,
    S.SANITY_RUNNING,
    S.SANITY_FAILED,
    S.AWAITING_SWITCH,
    S.SWITCH_FAILED,
}

# (state, event) -> next state, for both environments. Environment-specific rows below.
_COMMON = {
    (S.AWAITING_EVAL, "eval_started"): S.EVAL_RUNNING,
    (S.EVAL_ERROR, "eval_started"): S.EVAL_RUNNING,
    (S.EVAL_RUNNING, "eval_failed"): S.EVAL_FAILED,
    (S.EVAL_RUNNING, "eval_error"): S.EVAL_ERROR,
}
_STAGING = {
    (S.EVAL_RUNNING, "eval_passed"): S.COMPLETED,
    (S.AWAITING_EVAL, "eval_skipped"): S.COMPLETED,
}
_PRODUCTION = {
    (S.EVAL_FAILED, "eval_started"): S.EVAL_RUNNING,  # someone runs the eval again
    (S.EVAL_RUNNING, "eval_passed"): S.AWAITING_SANITY,
    (S.AWAITING_EVAL, "eval_skipped"): S.AWAITING_SANITY,
    (S.AWAITING_SANITY, "sanity_skipped"): S.AWAITING_SWITCH,
    (S.AWAITING_SANITY, "sanity_started"): S.SANITY_RUNNING,
    (S.SANITY_FAILED, "sanity_started"): S.SANITY_RUNNING,  # the PE fixed it and runs it again
    (S.SANITY_RUNNING, "sanity_started"): S.SANITY_RUNNING,  # the job was restarted
    (S.SANITY_RUNNING, "sanity_passed"): S.AWAITING_SWITCH,
    (S.SANITY_RUNNING, "sanity_failed"): S.SANITY_FAILED,
    (S.AWAITING_SWITCH, "switch_succeeded"): S.COMPLETED,
    (S.AWAITING_SWITCH, "switch_failed"): S.SWITCH_FAILED,
    (S.SWITCH_FAILED, "switch_succeeded"): S.COMPLETED,
    (S.SWITCH_FAILED, "switch_failed"): S.SWITCH_FAILED,
}


class ReleaseStateError(ValueError):
    pass


def next_state(environment: str, state: S, event: str) -> S:
    if event == "superseded" and state in UNFINISHED:
        return S.SUPERSEDED
    table = {**_COMMON, **(_STAGING if environment == "staging" else _PRODUCTION)}
    try:
        return table[(state, event)]
    except KeyError:
        raise ReleaseStateError(
            f"'{event}' is not possible while the release is {state.value}"
        ) from None


def next_action(state: S, job_start_failed: bool = False) -> str:
    """What the polling deploy pipeline does next: wait | kick_eval | switch | done | stop."""
    if state == S.AWAITING_EVAL:
        return "kick_eval" if job_start_failed else "wait"
    if state in (S.EVAL_RUNNING, S.AWAITING_SANITY, S.SANITY_RUNNING):
        return "wait"
    if state in (S.AWAITING_SWITCH, S.SWITCH_FAILED):
        return "switch"
    if state == S.COMPLETED:
        return "done"
    return "stop"
