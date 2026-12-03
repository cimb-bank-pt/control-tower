"""Slice 2: two pipelines gated by Control Tower.

- commit_checks: the build pipeline asks before it builds (or reuses) an image.
- releases: what happens after the gate said "allowed": eval, sanity, traffic switch.
- eval_runs, eval_scores: results of the eval runner job (doc table names).
- environment_record_proposals: values from terraform apply for stage 8 / 12.
- New columns for resource-level IAM, the confirmed record, the staging image,
  the eval cases of a build and sanity results per release.
- audit_log.actor_principal: the service account that changed a row.

Revision ID: 0004
Revises: 0003
"""

import importlib.util
import os
from pathlib import Path

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

RELEASE_STATES = [
    "deploy_failed",
    "awaiting_eval",
    "eval_running",
    "eval_failed",
    "eval_error",
    "awaiting_sanity",
    "sanity_running",
    "sanity_failed",
    "awaiting_switch",
    "switch_failed",
    "completed",
    "superseded",
]
NEW_TABLES = {
    "commit_checks": ["check_id"],
    "releases": ["release_id"],
    "eval_runs": ["eval_run_id"],
    "eval_scores": ["eval_score_id"],
    "environment_record_proposals": ["proposal_id"],
}

AUDIT_FUNCTION = r"""
CREATE OR REPLACE FUNCTION ct.audit_row() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = ct, pg_temp AS $fn$
DECLARE
  old_j jsonb := CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END;
  new_j jsonb := CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END;
  row_j jsonb;
  diff jsonb := '{}'::jsonb;
  k text;
  ov jsonb;
  nv jsonb;
  v_ticket uuid;
  v_config uuid;
  v_row text;
  v_actor_type text := nullif(current_setting('ct.actor_type', true), '');
  v_actor_id text := nullif(current_setting('ct.actor_id', true), '');
  v_acted_by text := nullif(current_setting('ct.acted_by', true), '');
  v_principal text := nullif(current_setting('ct.actor_principal', true), '');
BEGIN
  IF v_actor_type IS NULL THEN
    RAISE EXCEPTION 'audit: ct.actor_type is not set; every change must name its actor';
  END IF;
  row_j := coalesce(new_j, old_j);
  FOR k IN SELECT jsonb_object_keys(coalesce(new_j, '{}'::jsonb) || coalesce(old_j, '{}'::jsonb))
  LOOP
    ov := nullif(old_j -> k, 'null'::jsonb);
    nv := nullif(new_j -> k, 'null'::jsonb);
    IF ov IS DISTINCT FROM nv THEN
      diff := diff || jsonb_build_object(k, jsonb_build_array(ov, nv));
    END IF;
  END LOOP;
  IF TG_OP = 'UPDATE' AND diff = '{}'::jsonb THEN
    RETURN NULL;
  END IF;
  v_ticket := nullif(row_j ->> 'ticket_id', '')::uuid;
  v_config := nullif(row_j ->> 'config_id', '')::uuid;
  IF v_config IS NULL AND row_j ? 'assessment_id' THEN
    SELECT config_id INTO v_config FROM ct.risk_assessments
      WHERE assessment_id = (row_j ->> 'assessment_id')::uuid;
  END IF;
  IF v_ticket IS NULL AND v_config IS NOT NULL THEN
    SELECT ticket_id INTO v_ticket FROM ct.agent_configs WHERE config_id = v_config;
  END IF;
  SELECT string_agg(row_j ->> a, ':') INTO v_row FROM unnest(TG_ARGV) AS a;
  INSERT INTO ct.audit_log
    (log_id, ticket_id, config_id, changed_by, acted_by, actor_principal, table_name, row_id,
     action, actor_type, changes, changed_at)
  VALUES
    (gen_random_uuid(), v_ticket, v_config, nullif(v_actor_id, '')::uuid, v_acted_by::uuid,
     v_principal, TG_TABLE_NAME, v_row,
     lower(TG_OP)::ct.audit_action, v_actor_type::ct.actor_type, diff, clock_timestamp());
  RETURN NULL;
END
$fn$;
"""


def _uuid_pk(name: str) -> sa.Column:
    return sa.Column(name, sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False)


def _now(name: str) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.text("clock_timestamp()"),
        nullable=False,
    )


def _enum(name: str) -> pg.ENUM:
    return pg.ENUM(name=name, schema="ct", create_type=False)


def _fk(column: str, target: str, nullable: bool = True) -> list:
    table, col = target.split(".")
    return [
        sa.Column(column, sa.UUID(), nullable=nullable),
        sa.ForeignKeyConstraint([column], [f"ct.{table}.{col}"]),
    ]


def upgrade() -> None:
    quoted = ", ".join(f"'{v}'" for v in RELEASE_STATES)
    op.execute(f"CREATE TYPE ct.release_state AS ENUM ({quoted})")
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE ct.notification_event ADD VALUE IF NOT EXISTS 'eval_failed'")
        op.execute("ALTER TYPE ct.notification_event ADD VALUE IF NOT EXISTS 'eval_error'")

    op.create_table(
        "commit_checks",
        _uuid_pk("check_id"),
        *_fk("ticket_id", "tickets.ticket_id"),
        *_fk("config_id", "agent_configs.config_id"),
        sa.Column("source_repo", sa.Text(), nullable=False),
        sa.Column("environment", _enum("environment"), nullable=False),
        sa.Column("commit_id", sa.Text(), nullable=False),
        sa.Column("git_ref", sa.Text(), nullable=True),
        sa.Column("pipeline_run_id", sa.Text(), nullable=True),
        sa.Column("decision", _enum("gate_decision"), nullable=False),
        sa.Column("mode", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("checks", pg.JSONB(), nullable=False),
        sa.Column("image_digest", sa.Text(), nullable=True),
        sa.Column("requested_by_sa", sa.Text(), nullable=True),
        _now("checked_at"),
        sa.PrimaryKeyConstraint("check_id"),
        schema="ct",
    )
    op.create_table(
        "releases",
        sa.Column("release_id", sa.UUID(), nullable=False),
        *_fk("config_id", "agent_configs.config_id", nullable=False),
        sa.Column("environment", _enum("environment"), nullable=False),
        sa.Column("commit_id", sa.Text(), nullable=False),
        sa.Column("image_digest", sa.Text(), nullable=False),
        sa.Column("state", _enum("release_state"), nullable=False),
        sa.Column("requested_by_sa", sa.Text(), nullable=True),
        sa.Column("service", sa.Text(), nullable=True),
        sa.Column("gcp_project", sa.Text(), nullable=True),
        sa.Column("region", sa.Text(), nullable=True),
        sa.Column("revision", sa.Text(), nullable=True),
        sa.Column("tag", sa.Text(), nullable=True),
        sa.Column("candidate_url", sa.Text(), nullable=True),
        sa.Column("previous_revision", sa.Text(), nullable=True),
        sa.Column("traffic_percent", sa.SmallInteger(), nullable=True),
        sa.Column("first_deploy", sa.Boolean(), nullable=False),
        sa.Column("eval_attempts", sa.SmallInteger(), nullable=False),
        sa.Column("sanity_attempts", sa.SmallInteger(), nullable=False),
        sa.Column("switch_token_hash", sa.Text(), nullable=True),
        sa.Column("switch_token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        _now("created_at"),
        _now("state_changed_at"),
        sa.ForeignKeyConstraint(["release_id"], ["ct.gate_requests.request_id"]),
        sa.PrimaryKeyConstraint("release_id"),
        schema="ct",
    )
    op.create_table(
        "eval_runs",
        _uuid_pk("eval_run_id"),
        *_fk("release_id", "releases.release_id", nullable=False),
        *_fk("config_id", "agent_configs.config_id", nullable=False),
        sa.Column("phase", _enum("eval_phase"), nullable=False),
        sa.Column("attempt", sa.SmallInteger(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=True),
        sa.Column("cases_uri", sa.Text(), nullable=True),
        sa.Column("cases_sha256", sa.Text(), nullable=True),
        sa.Column("results_uri", sa.Text(), nullable=True),
        sa.Column("results_sha256", sa.Text(), nullable=True),
        sa.Column("total", sa.SmallInteger(), nullable=True),
        sa.Column("passed", sa.SmallInteger(), nullable=True),
        sa.Column("failed", sa.SmallInteger(), nullable=True),
        sa.Column("errors", sa.SmallInteger(), nullable=True),
        sa.Column("pass_rate", sa.Numeric(5, 4), nullable=True),
        sa.Column("threshold", sa.Numeric(5, 4), nullable=True),
        sa.Column("judge_model", sa.Text(), nullable=True),
        sa.Column("observed_revision", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("requested_by_sa", sa.Text(), nullable=True),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        _now("started_at"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("eval_run_id"),
        schema="ct",
    )
    op.create_table(
        "eval_scores",
        _uuid_pk("eval_score_id"),
        *_fk("eval_run_id", "eval_runs.eval_run_id", nullable=False),
        *_fk("config_id", "agent_configs.config_id", nullable=False),
        sa.Column("case_id", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("judge_score", sa.Numeric(4, 2), nullable=True),
        sa.Column("latency_ms", sa.BigInteger(), nullable=True),
        sa.Column("checks", pg.JSONB(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("eval_score_id"),
        schema="ct",
    )
    op.create_table(
        "environment_record_proposals",
        _uuid_pk("proposal_id"),
        *_fk("ticket_id", "tickets.ticket_id", nullable=False),
        *_fk("config_id", "agent_configs.config_id", nullable=False),
        sa.Column("environment", _enum("environment"), nullable=False),
        sa.Column("record", pg.JSONB(), nullable=False),
        sa.Column("terraform", pg.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("proposed_by_sa", sa.Text(), nullable=True),
        _now("proposed_at"),
        *_fk("used_by", "users.user_id"),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("proposal_id"),
        schema="ct",
    )

    op.add_column(
        "config_environments",
        sa.Column(
            "iam_bindings", pg.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        schema="ct",
    )
    op.add_column(
        "config_environments",
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        schema="ct",
    )
    op.add_column("config_environments", sa.Column("confirmed_by", sa.UUID()), schema="ct")
    op.create_foreign_key(
        None,
        "config_environments",
        "users",
        ["confirmed_by"],
        ["user_id"],
        source_schema="ct",
        referent_schema="ct",
    )
    op.add_column("staged_commits", sa.Column("staging_image_digest", sa.Text()), schema="ct")
    op.add_column("build_reports", sa.Column("commit_check_id", sa.UUID()), schema="ct")
    op.create_foreign_key(
        None,
        "build_reports",
        "commit_checks",
        ["commit_check_id"],
        ["check_id"],
        source_schema="ct",
        referent_schema="ct",
    )
    op.add_column("build_reports", sa.Column("eval_cases_uri", sa.Text()), schema="ct")
    op.add_column("build_reports", sa.Column("eval_cases_sha256", sa.Text()), schema="ct")
    op.add_column("sanity_checks", sa.Column("release_id", sa.UUID()), schema="ct")
    op.create_foreign_key(
        None,
        "sanity_checks",
        "releases",
        ["release_id"],
        ["release_id"],
        source_schema="ct",
        referent_schema="ct",
    )
    op.add_column("sanity_checks", sa.Column("result", sa.Text()), schema="ct")
    op.add_column("sanity_checks", sa.Column("evidence", pg.JSONB()), schema="ct")
    op.create_foreign_key(
        None,
        "approvals",
        "eval_runs",
        ["eval_run_id"],
        ["eval_run_id"],
        source_schema="ct",
        referent_schema="ct",
    )
    op.add_column("audit_log", sa.Column("actor_principal", sa.Text()), schema="ct")
    op.execute(AUDIT_FUNCTION)

    # Old sanity rows get a result from their passed flag (needs an actor for the audit).
    op.execute(
        "SELECT set_config('ct.actor_type', 'scheduled_job', true);"
        "UPDATE ct.sanity_checks SET result = CASE WHEN passed THEN 'passed' ELSE 'failed' END"
    )
    op.alter_column("sanity_checks", "result", nullable=False, schema="ct")

    for table, pk_cols in NEW_TABLES.items():
        args = ", ".join(f"'{c}'" for c in pk_cols)
        op.execute(
            f"CREATE TRIGGER audit_row AFTER INSERT OR UPDATE OR DELETE ON ct.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION ct.audit_row({args})"
        )
    role = os.environ.get("CT_APP_DB_ROLE", "ct_app")
    for table in NEW_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ct.{table} TO {role}")


def downgrade() -> None:
    spec = importlib.util.spec_from_file_location(
        "m0003", Path(__file__).with_name("0003_audit_acted_by.py")
    )
    m0003 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m0003)
    op.execute(m0003.AUDIT_FUNCTION)
    op.drop_column("audit_log", "actor_principal", schema="ct")
    op.drop_constraint("approvals_eval_run_id_fkey", "approvals", schema="ct", type_="foreignkey")
    for column in ("evidence", "result", "release_id"):
        op.drop_column("sanity_checks", column, schema="ct")
    for column in ("eval_cases_sha256", "eval_cases_uri", "commit_check_id"):
        op.drop_column("build_reports", column, schema="ct")
    op.drop_column("staged_commits", "staging_image_digest", schema="ct")
    for column in ("confirmed_by", "confirmed_at", "iam_bindings"):
        op.drop_column("config_environments", column, schema="ct")
    for table in reversed(list(NEW_TABLES)):
        op.drop_table(table, schema="ct")
    op.execute("DROP TYPE ct.release_state")
    # PostgreSQL cannot drop enum values: notification_event keeps eval_failed / eval_error.
