"""Did the eval pass? Pure: no database.

The eval runner sends one outcome per test case. Control Tower decides:
- "fail": the agent answered wrongly, returned an HTTP error or timed out.
- "error": the runner or the judge broke. Errors are left out of the pass rate,
  but too many errors (or too few cases) make the whole run an error.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal


@dataclass(frozen=True)
class EvalRules:
    threshold: Decimal
    min_cases: int
    max_error_rate: Decimal


@dataclass(frozen=True)
class EvalDecision:
    decision: str  # passed | failed | error
    total: int
    passed: int
    failed: int
    errors: int
    pass_rate: Decimal | None
    reason: str


def decide_eval(
    outcomes: list[str], rules: EvalRules, runner_error: str | None = None
) -> EvalDecision:
    total = len(outcomes)
    passed = outcomes.count("pass")
    failed = outcomes.count("fail")
    errors = total - passed - failed
    scored = passed + failed
    rate = (Decimal(passed) / scored).quantize(Decimal("0.0001"), ROUND_HALF_UP) if scored else None

    def result(decision: str, reason: str) -> EvalDecision:
        return EvalDecision(decision, total, passed, failed, errors, rate, reason)

    if runner_error:
        return result("error", f"the eval runner failed: {runner_error}")
    if total < rules.min_cases:
        return result("error", f"only {total} test cases; at least {rules.min_cases} are needed")
    if Decimal(errors) / total > rules.max_error_rate:
        return result("error", f"{errors} of {total} cases could not be scored")
    if rate is None:
        return result("error", "no case could be scored")
    summary = f"pass rate {rate:.2%} ({passed}/{scored}), threshold {rules.threshold:.2%}"
    if rate >= rules.threshold:
        return result("passed", summary)
    return result("failed", summary)
