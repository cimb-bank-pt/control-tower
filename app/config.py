"""Runtime settings. Every value comes from a CT_* environment variable or .env."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CT_", env_file=".env", extra="ignore")

    env: str = "local"  # local | test | demo | prod (demo = cloud demo deployment)
    public_url: str = "http://localhost:8000"

    # Database: the app connects as ct_app; migrations run as ct_owner.
    database_url: str = "postgresql+psycopg://ct_app:ct_app_local@localhost:5432/control_tower"
    migration_database_url: str = (
        "postgresql+psycopg://ct_owner:ct_owner_local@localhost:5432/control_tower"
    )
    app_db_role: str = "ct_app"

    # People: IAP in front (prod). Dev headers only when dev_auth is on in local/test.
    dev_auth: bool = False
    iap_audience: str = ""
    iap_user_claim: str = "email"
    # IAP resource of the web service, for sign-in access from the Admin page:
    # projects/<number>/iap_web/cloud_run-<region>/services/<service>. Empty = record only.
    iap_resource: str = ""
    bootstrap_admins: list[str] = Field(default_factory=list)

    # Machines: Google service-account ID tokens + allow-list per API key:
    # commit-checks, builds, gate:staging, gate:production, deployments, releases,
    # traffic (deploy pipelines) · evals (eval runner job) · sanity (sanity job) ·
    # terraform (IaC pipeline).
    machine_audience: str = ""
    machine_allowlist: dict[str, list[str]] = Field(default_factory=dict)

    # Deploy token
    deploy_token_ttl_seconds: int = 600
    token_signing_key_path: str = ""  # PEM EC P-256 private key; empty = ephemeral key

    # Control Tower starts its two Cloud Run jobs (eval runner, sanity) after a deploy
    # report or a passed eval. "none": nobody starts them (tests, local runs).
    job_starter: str = "none"  # none | cloud_run
    jobs_project: str = ""
    jobs_region: str = "asia-southeast2"
    eval_job: str = "ct-eval-runner"
    sanity_job: str = "ct-sanity"
    # Before going live, Control Tower reads the Cloud Run traffic itself.
    # "trust" accepts the pipeline's report (local and tests only).
    traffic_verify: str = "cloud_run"  # cloud_run | trust

    # Demo mode only: a real Admin (signed in through IAP) may act as one of the
    # seeded demo people (emails @act_as_domain), so one person can walk the whole
    # journey. The audit log records the real Admin as acted_by.
    act_as: bool = False
    act_as_domain: str = "demo.local"

    upload_dir: str = "uploads"
    max_upload_bytes: int = 20 * 1024 * 1024
    frontend_dist: str = "frontend/dist"

    def assert_safe(self) -> None:
        if self.dev_auth and self.env not in {"local", "test"}:
            raise RuntimeError("CT_DEV_AUTH is allowed only when CT_ENV is local or test")
        if self.traffic_verify == "trust" and self.env not in {"local", "test"}:
            raise RuntimeError(
                "CT_TRAFFIC_VERIFY=trust is allowed only when CT_ENV is local or test"
            )
        if self.act_as and self.env not in {"local", "test", "demo"}:
            raise RuntimeError("CT_ACT_AS is allowed only when CT_ENV is local, test or demo")


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.assert_safe()
    return settings
