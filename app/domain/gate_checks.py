"""Pipeline gate decision (design doc section 4.1). Pure: no database.

The pipeline sends what it is about to deploy; the record is what the ticket says
for that environment. Every check is returned with expected and actual values, so
a blocked deploy lists each difference.
"""

import re
from dataclasses import dataclass, field

_SECRET_PREFIX = re.compile(r"^projects/[^/]+/secrets/")
_SECRET_VERSION = re.compile(r"/versions/[^/]+$")
# Roles that give direct model access or full project control: never on an agent account.
FORBIDDEN_ROLE_PREFIXES = ("roles/aiplatform.", "roles/ml.", "roles/owner", "roles/editor")


def normalise_secret(name: str | None) -> str:
    if not name:
        return ""
    return _SECRET_VERSION.sub("", _SECRET_PREFIX.sub("", name.strip()))


def normalise_resource(name: str, project_id: str = "", project_number: str = "") -> str:
    """One spelling for a resource name: no leading //, project id instead of number."""
    out = name.strip().lstrip("/").lower()
    if project_number and project_id:
        out = out.replace(f"projects/{project_number}/", f"projects/{project_id.lower()}/")
    return _SECRET_VERSION.sub("", out)


def binding_key(binding: dict, project_id: str = "", project_number: str = "") -> str:
    """'<role> on <resource>[ if <condition>]' for one resource-level IAM binding."""
    condition = binding.get("condition") or ""
    if isinstance(condition, dict):
        condition = condition.get("expression") or ""
    key = f"{binding['role'].strip()} on "
    key += normalise_resource(binding["resource"], project_id, project_number)
    condition = "".join(str(condition).split())
    return f"{key} if {condition}" if condition else key


@dataclass(frozen=True)
class GateInput:
    environment: str
    source_repo: str
    image_digest: str
    service_account_email: str
    iam_roles: list[str]
    litellm_key_secret_name: str
    iam_bindings: list[dict] = field(default_factory=list)  # resource-level, read live
    iam_incomplete: list[str] = field(default_factory=list)  # resources the pipeline could not read
    project_number: str = ""


@dataclass(frozen=True)
class GateRecord:
    ticket_found: bool
    state_error: str | None = None  # set when the ticket may not deploy to this env
    expected_commit: str | None = None
    env_recorded: bool = False
    service_account_email: str | None = None
    iam_roles: list[str] = field(default_factory=list)
    litellm_key_secret_name: str | None = None
    build_found: bool = False
    build_repo: str | None = None
    build_commit: str | None = None
    env_confirmed: bool = False  # the PE marked stage 8 / 12 done
    gcp_project: str = ""
    iam_bindings: list[dict] = field(default_factory=list)
    staging_image_digest: str | None = None  # production: the image that passed staging
    release_in_progress: bool = False  # production: another release is not finished


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    expected: object = None
    actual: object = None
    message: str = ""


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    checks: list[Check]

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if not c.passed]


def evaluate_gate(inp: GateInput, rec: GateRecord) -> GateDecision:
    checks: list[Check] = []

    if not rec.ticket_found:
        checks.append(
            Check(
                "repository_registered",
                False,
                "a ticket with this repository",
                inp.source_repo,
                "no ticket has this repository identifier (set at stage 7)",
            )
        )
        return GateDecision(False, checks)
    checks.append(Check("repository_registered", True, inp.source_repo, inp.source_repo))

    checks.append(
        Check(
            "ticket_state",
            rec.state_error is None,
            "approved for this environment",
            rec.state_error or "approved for this environment",
            rec.state_error or "",
        )
    )
    checks.append(
        Check(
            "environment_recorded",
            rec.env_recorded,
            f"{inp.environment} record on the ticket",
            "present" if rec.env_recorded else "missing",
            "" if rec.env_recorded else "the Platform Engineer has not recorded this environment",
        )
    )
    if rec.env_recorded:
        checks.append(
            Check(
                "environment_confirmed",
                rec.env_confirmed,
                "record confirmed (step done)",
                "confirmed" if rec.env_confirmed else "not confirmed",
                "" if rec.env_confirmed else "the Platform Engineer has not completed this step",
            )
        )
    checks.append(
        Check(
            "image_reported",
            rec.build_found,
            "image reported by the build pipeline",
            inp.image_digest,
            "" if rec.build_found else "no build report for this image digest",
        )
    )
    if rec.build_found:
        checks.append(
            Check(
                "image_repository",
                rec.build_repo == inp.source_repo,
                inp.source_repo,
                rec.build_repo,
                "" if rec.build_repo == inp.source_repo else "image was built from another repo",
            )
        )
        commit_ok = rec.expected_commit is not None and rec.build_commit == rec.expected_commit
        checks.append(
            Check(
                "commit_matches",
                commit_ok,
                rec.expected_commit,
                rec.build_commit,
                "" if commit_ok else "image commit is not the approved commit",
            )
        )

    if inp.environment == "production":
        same = rec.staging_image_digest is not None and rec.staging_image_digest == inp.image_digest
        checks.append(
            Check(
                "image_matches_staging",
                same,
                rec.staging_image_digest,
                inp.image_digest,
                "" if same else "this is not the image that passed staging",
            )
        )
        checks.append(
            Check(
                "no_release_in_progress",
                not rec.release_in_progress,
                "no unfinished production release",
                "one is in progress" if rec.release_in_progress else "none",
                "another production release is not finished" if rec.release_in_progress else "",
            )
        )

    if rec.env_recorded:
        sa_ok = (rec.service_account_email or "").lower() == inp.service_account_email.lower()
        checks.append(
            Check(
                "identity_matches",
                sa_ok,
                rec.service_account_email,
                inp.service_account_email,
                "" if sa_ok else "runtime identity differs from the record",
            )
        )
        expected_roles = set(rec.iam_roles)
        actual_roles = set(inp.iam_roles)
        missing = sorted(expected_roles - actual_roles)
        extra = sorted(actual_roles - expected_roles)
        roles_ok = not missing and not extra
        message = ""
        if not roles_ok:
            parts = []
            if extra:
                parts.append(f"not on record: {', '.join(extra)}")
            if missing:
                parts.append(f"missing: {', '.join(missing)}")
            message = "IAM roles differ (" + "; ".join(parts) + ")"
        checks.append(
            Check(
                "iam_roles_match",
                roles_ok,
                sorted(expected_roles),
                sorted(actual_roles),
                message,
            )
        )
        key_ok = normalise_secret(rec.litellm_key_secret_name) == normalise_secret(
            inp.litellm_key_secret_name
        )
        checks.append(
            Check(
                "key_secret_matches",
                key_ok,
                normalise_secret(rec.litellm_key_secret_name),
                normalise_secret(inp.litellm_key_secret_name),
                "" if key_ok else "LiteLLM key secret differs from the record",
            )
        )

        checks += _iam_checks(inp, rec)

    return GateDecision(all(c.passed for c in checks), checks)


def _iam_checks(inp: GateInput, rec: GateRecord) -> list[Check]:
    complete = not inp.iam_incomplete
    out = [
        Check(
            "iam_read_complete",
            complete,
            "every resource readable",
            sorted(inp.iam_incomplete),
            "" if complete else "the pipeline could not read IAM on some resources",
        )
    ]
    expected = {binding_key(b, rec.gcp_project) for b in rec.iam_bindings}
    actual = {binding_key(b, rec.gcp_project, inp.project_number) for b in inp.iam_bindings}
    missing, extra = sorted(expected - actual), sorted(actual - expected)
    parts = []
    if extra:
        parts.append(f"not on record: {', '.join(extra)}")
    if missing:
        parts.append(f"missing: {', '.join(missing)}")
    out.append(
        Check(
            "resource_iam_matches",
            not parts,
            sorted(expected),
            sorted(actual),
            "resource roles differ (" + "; ".join(parts) + ")" if parts else "",
        )
    )
    roles = set(inp.iam_roles) | {b["role"] for b in inp.iam_bindings}
    forbidden = sorted(r for r in roles if r.startswith(FORBIDDEN_ROLE_PREFIXES))
    out.append(
        Check(
            "no_model_access_roles",
            not forbidden,
            "no model or owner/editor roles",
            forbidden,
            f"the account holds forbidden roles: {', '.join(forbidden)}" if forbidden else "",
        )
    )
    return out
