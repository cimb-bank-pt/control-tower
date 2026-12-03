"""slice 1 schema

Revision ID: 0001
Revises:
"""

import os

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


# Every enum type from Appendix 8, created once (tables reference them).
ENUM_TYPES = [
    (
        "ticket_status",
        ["idea", "in_review", "live", "decommissioning", "decommissioned", "rejected"],
    ),
    (
        "config_status",
        ["draft", "in_review", "staged", "live", "superseded", "rejected", "withdrawn"],
    ),
    ("change_type", ["onboarding", "change", "config_only"]),
    (
        "stage",
        [
            "1",
            "2",
            "3",
            "4",
            "5",
            "6",
            "6a",
            "6b",
            "7",
            "8",
            "9",
            "10",
            "10a",
            "11",
            "12",
            "D1",
            "D2",
            "D3",
            "D4",
            "D5",
        ],
    ),
    ("risk_tier", ["tier_0", "tier_1", "tier_2"]),
    ("personal_data_level", ["none", "general", "sensitive"]),
    ("environment", ["staging", "production"]),
    ("approval_decision", ["approved", "returned", "rejected"]),
    ("decider_type", ["user", "system"]),
    (
        "notification_event",
        [
            "stage_assigned",
            "ticket_returned",
            "ticket_approved",
            "ticket_rejected",
            "sanity_check_failed",
            "deploy_blocked",
            "exception_review_due",
            "decommission_requested",
            "alert",
        ],
    ),
    ("channel", ["in_app", "email"]),
    ("priority", ["normal", "urgent"]),
    ("alert_status", ["open", "resolved"]),
    ("pane", ["security", "finance", "risk", "regulator"]),
    ("alert_source", ["bigquery", "litellm", "control_tower"]),
    ("tool_access_mode", ["user_oauth", "agent_identity"]),
    ("data_access_mode", ["read", "write"]),
    ("exception_status", ["active", "removed"]),
    ("audit_action", ["insert", "update", "delete"]),
    ("actor_type", ["user", "pipeline", "scheduled_job"]),
    ("questionnaire_status", ["draft", "active", "retired"]),
    ("question_section", ["business", "technical"]),
    ("staged_commit_status", ["staged", "approved", "superseded"]),
    ("gate_decision", ["allowed", "blocked"]),
    ("deploy_result", ["succeeded", "failed"]),
    ("eval_phase", ["staging", "pairwise", "production"]),
    ("quality_setting_type", ["threshold", "pairwise", "sampling_rate"]),
    ("user_status", ["active", "disabled"]),
    ("decommission_step", ["D1", "D2", "D3", "D4", "D5"]),
    ("runtime", ["cloud_run", "agent_runtime", "gke"]),
]


def _create_enums() -> None:
    for name, values in ENUM_TYPES:
        quoted = ", ".join("'" + v + "'" for v in values)
        op.execute(f"CREATE TYPE ct.{name} AS ENUM ({quoted})")


# ----- Audit log (design doc 6.2) --------------------------------------------
# Every table except audit_log gets the audit_row() trigger. Arguments are the
# primary-key columns (row_id). The function is SECURITY DEFINER (owned by the
# migration role), so the app role needs no INSERT right on audit_log at all.
AUDITED_TABLES = {
    "agent_configs": ["config_id"],
    "approvals": ["approval_id"],
    "assignments": ["assignment_id"],
    "build_reports": ["image_digest"],
    "business_units": ["business_unit_id"],
    "config_called_agents": ["config_id", "called_ticket_id"],
    "config_data_sources": ["data_source_id"],
    "config_environments": ["config_id", "environment"],
    "config_models": ["config_id", "model_id"],
    "config_tools": ["config_tool_id"],
    "exceptions": ["exception_id"],
    "gate_requests": ["request_id"],
    "models": ["model_id"],
    "notifications": ["notification_id"],
    "permissions": ["permission_id"],
    "question_options": ["option_id"],
    "questionnaires": ["questionnaire_id"],
    "questions": ["question_id"],
    "risk_answers": ["assessment_id", "question_id"],
    "risk_assessments": ["assessment_id"],
    "role_permissions": ["role_id", "permission_id"],
    "roles": ["role_id"],
    "sanity_checks": ["check_run_id"],
    "settings": ["setting_key"],
    "staged_commits": ["staged_commit_id"],
    "tickets": ["ticket_id"],
    "user_roles": ["user_role_id"],
    "users": ["user_id"],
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
    (log_id, ticket_id, config_id, changed_by, table_name, row_id,
     action, actor_type, changes, changed_at)
  VALUES
    (gen_random_uuid(), v_ticket, v_config, nullif(v_actor_id, '')::uuid, TG_TABLE_NAME, v_row,
     lower(TG_OP)::ct.audit_action, v_actor_type::ct.actor_type, diff, clock_timestamp());
  RETURN NULL;
END
$fn$;
"""

GUARD_FUNCTION = r"""
CREATE OR REPLACE FUNCTION ct.audit_log_immutable() RETURNS trigger
LANGUAGE plpgsql AS $fn$
BEGIN
  RAISE EXCEPTION 'audit_log is append-only: % is not allowed', TG_OP;
END
$fn$;
"""


def _install_audit() -> None:
    op.execute(AUDIT_FUNCTION)
    op.execute(GUARD_FUNCTION)
    op.execute("REVOKE ALL ON FUNCTION ct.audit_row() FROM PUBLIC")
    for table, pk_cols in AUDITED_TABLES.items():
        args = ", ".join(f"'{c}'" for c in pk_cols)
        op.execute(
            f"CREATE TRIGGER audit_row AFTER INSERT OR UPDATE OR DELETE ON ct.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION ct.audit_row({args})"
        )
    op.execute(
        "CREATE TRIGGER audit_log_immutable BEFORE UPDATE OR DELETE ON ct.audit_log "
        "FOR EACH ROW EXECUTE FUNCTION ct.audit_log_immutable()"
    )
    op.execute(
        "CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON ct.audit_log "
        "FOR EACH STATEMENT EXECUTE FUNCTION ct.audit_log_immutable()"
    )


def _grant_app_role() -> None:
    role = os.environ.get("CT_APP_DB_ROLE", "ct_app")
    op.execute(f"GRANT USAGE ON SCHEMA ct TO {role}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA ct TO {role}")
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA ct TO {role}")
    op.execute(f"REVOKE ALL ON ct.audit_log FROM {role}")
    op.execute(f"GRANT SELECT ON ct.audit_log TO {role}")
    op.execute(f"REVOKE ALL ON ct.alembic_version FROM {role}")


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS ct")
    _create_enums()
    op.create_table(
        "build_reports",
        sa.Column("image_digest", sa.Text(), nullable=False),
        sa.Column("repo", sa.Text(), nullable=False),
        sa.Column("commit_id", sa.Text(), nullable=False),
        sa.Column("image_tag", sa.Text(), nullable=True),
        sa.Column("pipeline_run_id", sa.Text(), nullable=True),
        sa.Column(
            "built_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("image_digest"),
        schema="ct",
    )
    op.create_table(
        "business_units",
        sa.Column(
            "business_unit_id",
            sa.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("is_sharia", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("business_unit_id"),
        sa.UniqueConstraint("name"),
        schema="ct",
    )
    op.create_table(
        "models",
        sa.Column(
            "model_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("region", sa.Text(), nullable=False),
        sa.Column("is_onshore", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("model_id"),
        sa.UniqueConstraint("name"),
        schema="ct",
    )
    op.create_table(
        "permissions",
        sa.Column(
            "permission_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("permission_id"),
        sa.UniqueConstraint("code"),
        schema="ct",
    )
    op.create_table(
        "questionnaires",
        sa.Column(
            "questionnaire_id",
            sa.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("version_number", sa.SmallInteger(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column(
            "status",
            postgresql.ENUM(
                "draft",
                "active",
                "retired",
                name="questionnaire_status",
                schema="ct",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("questionnaire_id"),
        sa.UniqueConstraint("version_number"),
        schema="ct",
    )
    op.create_index(
        "uq_questionnaires_one_active",
        "questionnaires",
        ["status"],
        unique=True,
        schema="ct",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "roles",
        sa.Column(
            "role_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("role_id"),
        sa.UniqueConstraint("name"),
        schema="ct",
    )
    op.create_table(
        "users",
        sa.Column(
            "user_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("entra_object_id", sa.UUID(), nullable=True),
        sa.Column("entra_tenant_id", sa.UUID(), nullable=True),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column(
            "status",
            postgresql.ENUM(
                "active", "disabled", name="user_status", schema="ct", create_type=False
            ),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("user_id"),
        schema="ct",
    )
    op.create_index(
        "uq_users_email", "users", [sa.literal_column("lower(email)")], unique=True, schema="ct"
    )
    op.create_table(
        "questions",
        sa.Column(
            "question_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("questionnaire_id", sa.UUID(), nullable=False),
        sa.Column("question_number", sa.SmallInteger(), nullable=False),
        sa.Column(
            "section",
            postgresql.ENUM(
                "business", "technical", name="question_section", schema="ct", create_type=False
            ),
            nullable=True,
        ),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("ai_type", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["questionnaire_id"],
            ["ct.questionnaires.questionnaire_id"],
        ),
        sa.PrimaryKeyConstraint("question_id"),
        sa.UniqueConstraint("questionnaire_id", "question_number", "ai_type"),
        schema="ct",
    )
    op.create_table(
        "role_permissions",
        sa.Column("role_id", sa.UUID(), nullable=False),
        sa.Column("permission_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["permission_id"],
            ["ct.permissions.permission_id"],
        ),
        sa.ForeignKeyConstraint(
            ["role_id"],
            ["ct.roles.role_id"],
        ),
        sa.PrimaryKeyConstraint("role_id", "permission_id"),
        schema="ct",
    )
    op.create_table(
        "settings",
        sa.Column("setting_key", sa.Text(), nullable=False),
        sa.Column("set_by", sa.UUID(), nullable=True),
        sa.Column("setting_value", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "set_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["set_by"],
            ["ct.users.user_id"],
        ),
        sa.PrimaryKeyConstraint("setting_key"),
        schema="ct",
    )
    op.create_table(
        "tickets",
        sa.Column(
            "ticket_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("ticket_number", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("raised_by", sa.UUID(), nullable=False),
        sa.Column("business_unit_id", sa.UUID(), nullable=False),
        sa.Column("staging_config_id", sa.UUID(), nullable=True),
        sa.Column("production_config_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("agent_identifier", sa.Text(), nullable=True),
        sa.Column("source_repo", sa.Text(), nullable=True),
        sa.Column("agent_registry_entry", sa.Text(), nullable=True),
        sa.Column(
            "risk_tier",
            postgresql.ENUM(
                "tier_0", "tier_1", "tier_2", name="risk_tier", schema="ct", create_type=False
            ),
            nullable=True,
        ),
        sa.Column(
            "status",
            postgresql.ENUM(
                "idea",
                "in_review",
                "live",
                "decommissioning",
                "decommissioned",
                "rejected",
                name="ticket_status",
                schema="ct",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "current_stage",
            postgresql.ENUM(
                "1",
                "2",
                "3",
                "4",
                "5",
                "6",
                "6a",
                "6b",
                "7",
                "8",
                "9",
                "10",
                "10a",
                "11",
                "12",
                "D1",
                "D2",
                "D3",
                "D4",
                "D5",
                name="stage",
                schema="ct",
                create_type=False,
            ),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("decommissioned_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["business_unit_id"],
            ["ct.business_units.business_unit_id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["production_config_id"],
            ["ct.agent_configs.config_id"],
            name="fk_tickets_prod_cfg",
            use_alter=True,
        ),
        sa.ForeignKeyConstraint(
            ["raised_by"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["staging_config_id"],
            ["ct.agent_configs.config_id"],
            name="fk_tickets_staging_cfg",
            use_alter=True,
        ),
        sa.PrimaryKeyConstraint("ticket_id"),
        sa.UniqueConstraint("agent_identifier"),
        sa.UniqueConstraint("source_repo"),
        sa.UniqueConstraint("ticket_number"),
        schema="ct",
    )
    op.create_table(
        "user_roles",
        sa.Column(
            "user_role_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("role_id", sa.UUID(), nullable=False),
        sa.Column("assigned_by", sa.UUID(), nullable=True),
        sa.Column("approved_by", sa.UUID(), nullable=True),
        sa.Column(
            "assigned_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["approved_by"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["assigned_by"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["role_id"],
            ["ct.roles.role_id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["ct.users.user_id"],
        ),
        sa.PrimaryKeyConstraint("user_role_id"),
        schema="ct",
    )
    op.create_index(
        "uq_user_roles_active",
        "user_roles",
        ["user_id", "role_id"],
        unique=True,
        schema="ct",
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "agent_configs",
        sa.Column(
            "config_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("ticket_id", sa.UUID(), nullable=False),
        sa.Column("based_on_config_id", sa.UUID(), nullable=True),
        sa.Column("requested_by", sa.UUID(), nullable=True),
        sa.Column("submitted_by", sa.UUID(), nullable=True),
        sa.Column("version_number", sa.SmallInteger(), nullable=False),
        sa.Column(
            "change_type",
            postgresql.ENUM(
                "onboarding",
                "change",
                "config_only",
                name="change_type",
                schema="ct",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            postgresql.ENUM(
                "draft",
                "in_review",
                "staged",
                "live",
                "superseded",
                "rejected",
                "withdrawn",
                name="config_status",
                schema="ct",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column("change_reason", sa.Text(), nullable=True),
        sa.Column("purpose", sa.Text(), nullable=True),
        sa.Column("permissions_requested", sa.Text(), nullable=True),
        sa.Column(
            "personal_data_level",
            postgresql.ENUM(
                "none",
                "general",
                "sensitive",
                name="personal_data_level",
                schema="ct",
                create_type=False,
            ),
            nullable=True,
        ),
        sa.Column("requested_budget", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("production_budget", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("solution_doc_ref", sa.Text(), nullable=True),
        sa.Column("approved_commit_id", sa.Text(), nullable=True),
        sa.Column("residency_regions", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["based_on_config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["submitted_by"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["ct.tickets.ticket_id"],
        ),
        sa.PrimaryKeyConstraint("config_id"),
        sa.UniqueConstraint("ticket_id", "version_number"),
        schema="ct",
    )
    op.create_index(
        "uq_agent_configs_one_open",
        "agent_configs",
        ["ticket_id"],
        unique=True,
        schema="ct",
        postgresql_where=sa.text("status IN ('draft', 'in_review', 'staged')"),
    )
    op.create_table(
        "assignments",
        sa.Column(
            "assignment_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("ticket_id", sa.UUID(), nullable=False),
        sa.Column("role_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("assigned_by", sa.UUID(), nullable=True),
        sa.Column(
            "assigned_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("unassigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("access_granted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("access_revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["assigned_by"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["role_id"],
            ["ct.roles.role_id"],
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["ct.tickets.ticket_id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["ct.users.user_id"],
        ),
        sa.PrimaryKeyConstraint("assignment_id"),
        schema="ct",
    )
    op.create_index(
        "uq_assignments_active",
        "assignments",
        ["ticket_id", "role_id"],
        unique=True,
        schema="ct",
        postgresql_where=sa.text("unassigned_at IS NULL"),
    )
    op.create_table(
        "notifications",
        sa.Column(
            "notification_id",
            sa.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("ticket_id", sa.UUID(), nullable=True),
        sa.Column("recipient_user_id", sa.UUID(), nullable=True),
        sa.Column("recipient_role_id", sa.UUID(), nullable=True),
        sa.Column("alert_id", sa.UUID(), nullable=True),
        sa.Column(
            "event",
            postgresql.ENUM(
                "stage_assigned",
                "ticket_returned",
                "ticket_approved",
                "ticket_rejected",
                "sanity_check_failed",
                "deploy_blocked",
                "exception_review_due",
                "decommission_requested",
                "alert",
                name="notification_event",
                schema="ct",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "channel",
            postgresql.ENUM("in_app", "email", name="channel", schema="ct", create_type=False),
            nullable=False,
        ),
        sa.Column(
            "priority",
            postgresql.ENUM("normal", "urgent", name="priority", schema="ct", create_type=False),
            nullable=False,
        ),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "sent_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["recipient_role_id"],
            ["ct.roles.role_id"],
        ),
        sa.ForeignKeyConstraint(
            ["recipient_user_id"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["ct.tickets.ticket_id"],
        ),
        sa.PrimaryKeyConstraint("notification_id"),
        schema="ct",
    )
    op.create_table(
        "question_options",
        sa.Column(
            "option_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("question_id", sa.UUID(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("option_text", sa.Text(), nullable=False),
        sa.Column("score", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("is_tier2_trigger", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["ct.questions.question_id"],
        ),
        sa.PrimaryKeyConstraint("option_id"),
        sa.UniqueConstraint("question_id", "label"),
        schema="ct",
    )
    op.create_table(
        "approvals",
        sa.Column(
            "approval_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("config_id", sa.UUID(), nullable=False),
        sa.Column("approver_id", sa.UUID(), nullable=True),
        sa.Column("eval_run_id", sa.UUID(), nullable=True),
        sa.Column(
            "stage",
            postgresql.ENUM(
                "1",
                "2",
                "3",
                "4",
                "5",
                "6",
                "6a",
                "6b",
                "7",
                "8",
                "9",
                "10",
                "10a",
                "11",
                "12",
                "D1",
                "D2",
                "D3",
                "D4",
                "D5",
                name="stage",
                schema="ct",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "decision",
            postgresql.ENUM(
                "approved",
                "returned",
                "rejected",
                name="approval_decision",
                schema="ct",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "decided_by_type",
            postgresql.ENUM("user", "system", name="decider_type", schema="ct", create_type=False),
            nullable=False,
        ),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("subject_hash", sa.Text(), nullable=True),
        sa.Column(
            "decided_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["approver_id"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.PrimaryKeyConstraint("approval_id"),
        schema="ct",
    )
    op.create_table(
        "audit_log",
        sa.Column("log_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("ticket_id", sa.UUID(), nullable=True),
        sa.Column("config_id", sa.UUID(), nullable=True),
        sa.Column("changed_by", sa.UUID(), nullable=True),
        sa.Column("table_name", sa.Text(), nullable=False),
        sa.Column("row_id", sa.Text(), nullable=True),
        sa.Column(
            "action",
            postgresql.ENUM(
                "insert", "update", "delete", name="audit_action", schema="ct", create_type=False
            ),
            nullable=False,
        ),
        sa.Column(
            "actor_type",
            postgresql.ENUM(
                "user",
                "pipeline",
                "scheduled_job",
                name="actor_type",
                schema="ct",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column("changes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["changed_by"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["ct.tickets.ticket_id"],
        ),
        sa.PrimaryKeyConstraint("log_id"),
        schema="ct",
    )
    op.create_index(
        "ix_audit_log_config", "audit_log", ["config_id", "changed_at"], unique=False, schema="ct"
    )
    op.create_index(
        "ix_audit_log_ticket", "audit_log", ["ticket_id", "changed_at"], unique=False, schema="ct"
    )
    op.create_table(
        "config_called_agents",
        sa.Column("config_id", sa.UUID(), nullable=False),
        sa.Column("called_ticket_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["called_ticket_id"],
            ["ct.tickets.ticket_id"],
        ),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.PrimaryKeyConstraint("config_id", "called_ticket_id"),
        schema="ct",
    )
    op.create_table(
        "config_data_sources",
        sa.Column(
            "data_source_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("config_id", sa.UUID(), nullable=False),
        sa.Column("source_name", sa.Text(), nullable=False),
        sa.Column(
            "access_mode",
            postgresql.ENUM(
                "read", "write", name="data_access_mode", schema="ct", create_type=False
            ),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.PrimaryKeyConstraint("data_source_id"),
        schema="ct",
    )
    op.create_table(
        "config_environments",
        sa.Column("config_id", sa.UUID(), nullable=False),
        sa.Column(
            "environment",
            postgresql.ENUM(
                "staging", "production", name="environment", schema="ct", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("recorded_by", sa.UUID(), nullable=True),
        sa.Column(
            "runtime",
            postgresql.ENUM(
                "cloud_run", "agent_runtime", "gke", name="runtime", schema="ct", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("gcp_project", sa.Text(), nullable=False),
        sa.Column("service_account_email", sa.Text(), nullable=False),
        sa.Column("iam_roles", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("invoker_grants", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("litellm_key_secret_name", sa.Text(), nullable=False),
        sa.Column("litellm_key_alias", sa.Text(), nullable=False),
        sa.Column("budget", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("credentials_secret_name", sa.Text(), nullable=True),
        sa.Column("guardrail_names", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("cmek_key_name", sa.Text(), nullable=True),
        sa.Column("vpc_egress_setting", sa.Text(), nullable=True),
        sa.Column("in_vpcsc_perimeter", sa.Boolean(), nullable=False),
        sa.Column("config_repo_folder", sa.Text(), nullable=True),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.ForeignKeyConstraint(
            ["recorded_by"],
            ["ct.users.user_id"],
        ),
        sa.PrimaryKeyConstraint("config_id", "environment"),
        schema="ct",
    )
    op.create_table(
        "config_models",
        sa.Column("config_id", sa.UUID(), nullable=False),
        sa.Column("model_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["ct.models.model_id"],
        ),
        sa.PrimaryKeyConstraint("config_id", "model_id"),
        schema="ct",
    )
    op.create_table(
        "config_tools",
        sa.Column(
            "config_tool_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("config_id", sa.UUID(), nullable=False),
        sa.Column("registry_entry", sa.Text(), nullable=True),
        sa.Column("requested_tool_text", sa.Text(), nullable=True),
        sa.Column(
            "access_mode",
            postgresql.ENUM(
                "user_oauth",
                "agent_identity",
                name="tool_access_mode",
                schema="ct",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column("access_reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.PrimaryKeyConstraint("config_tool_id"),
        schema="ct",
    )
    op.create_table(
        "exceptions",
        sa.Column(
            "exception_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("ticket_id", sa.UUID(), nullable=False),
        sa.Column("config_id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("decided_by", sa.UUID(), nullable=True),
        sa.Column("privilege", sa.Text(), nullable=False),
        sa.Column("justification", sa.Text(), nullable=False),
        sa.Column("duration", sa.Text(), nullable=True),
        sa.Column("conditions", sa.Text(), nullable=True),
        sa.Column("review_date", sa.Date(), nullable=True),
        sa.Column(
            "status",
            postgresql.ENUM(
                "active", "removed", name="exception_status", schema="ct", create_type=False
            ),
            nullable=True,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["ct.tickets.ticket_id"],
        ),
        sa.PrimaryKeyConstraint("exception_id"),
        schema="ct",
    )
    op.create_table(
        "gate_requests",
        sa.Column(
            "request_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("config_id", sa.UUID(), nullable=True),
        sa.Column("image_digest", sa.Text(), nullable=True),
        sa.Column(
            "environment",
            postgresql.ENUM(
                "staging", "production", name="environment", schema="ct", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("pipeline_name", sa.Text(), nullable=True),
        sa.Column("config_repo_folder", sa.Text(), nullable=True),
        sa.Column("config_commit_id", sa.Text(), nullable=True),
        sa.Column("image_tag", sa.Text(), nullable=True),
        sa.Column(
            "decision",
            postgresql.ENUM(
                "allowed", "blocked", name="gate_decision", schema="ct", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("mismatch_details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("deploy_token_hash", sa.Text(), nullable=True),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("token_returned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "deploy_result",
            postgresql.ENUM(
                "succeeded", "failed", name="deploy_result", schema="ct", create_type=False
            ),
            nullable=True,
        ),
        sa.Column("deploy_url", sa.Text(), nullable=True),
        sa.Column("request_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("requested_by_sa", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.ForeignKeyConstraint(
            ["image_digest"],
            ["ct.build_reports.image_digest"],
        ),
        sa.PrimaryKeyConstraint("request_id"),
        sa.UniqueConstraint("idempotency_key"),
        schema="ct",
    )
    op.create_table(
        "risk_assessments",
        sa.Column(
            "assessment_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("config_id", sa.UUID(), nullable=False),
        sa.Column("questionnaire_id", sa.UUID(), nullable=False),
        sa.Column("submitted_by", sa.UUID(), nullable=True),
        sa.Column("finalised_by", sa.UUID(), nullable=True),
        sa.Column("business_score", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("tech_score", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("triggers_fired", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column(
            "computed_tier",
            postgresql.ENUM(
                "tier_0", "tier_1", "tier_2", name="risk_tier", schema="ct", create_type=False
            ),
            nullable=True,
        ),
        sa.Column(
            "final_tier",
            postgresql.ENUM(
                "tier_0", "tier_1", "tier_2", name="risk_tier", schema="ct", create_type=False
            ),
            nullable=True,
        ),
        sa.Column("override_reason", sa.Text(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finalised_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.ForeignKeyConstraint(
            ["finalised_by"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["questionnaire_id"],
            ["ct.questionnaires.questionnaire_id"],
        ),
        sa.ForeignKeyConstraint(
            ["submitted_by"],
            ["ct.users.user_id"],
        ),
        sa.PrimaryKeyConstraint("assessment_id"),
        schema="ct",
    )
    op.create_table(
        "sanity_checks",
        sa.Column(
            "check_run_id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("config_id", sa.UUID(), nullable=False),
        sa.Column("check_name", sa.Text(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column(
            "run_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.PrimaryKeyConstraint("check_run_id"),
        schema="ct",
    )
    op.create_table(
        "staged_commits",
        sa.Column(
            "staged_commit_id",
            sa.UUID(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("config_id", sa.UUID(), nullable=False),
        sa.Column("recorded_by", sa.UUID(), nullable=True),
        sa.Column("approved_by", sa.UUID(), nullable=True),
        sa.Column("commit_id", sa.Text(), nullable=False),
        sa.Column(
            "status",
            postgresql.ENUM(
                "staged",
                "approved",
                "superseded",
                name="staged_commit_status",
                schema="ct",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("approved_for_production_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["approved_by"],
            ["ct.users.user_id"],
        ),
        sa.ForeignKeyConstraint(
            ["config_id"],
            ["ct.agent_configs.config_id"],
        ),
        sa.ForeignKeyConstraint(
            ["recorded_by"],
            ["ct.users.user_id"],
        ),
        sa.PrimaryKeyConstraint("staged_commit_id"),
        schema="ct",
    )
    op.create_index(
        "uq_staged_commits_current",
        "staged_commits",
        ["config_id"],
        unique=True,
        schema="ct",
        postgresql_where=sa.text("status IN ('staged', 'approved')"),
    )
    op.create_table(
        "risk_answers",
        sa.Column("assessment_id", sa.UUID(), nullable=False),
        sa.Column("question_id", sa.UUID(), nullable=False),
        sa.Column("option_id", sa.UUID(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["assessment_id"],
            ["ct.risk_assessments.assessment_id"],
        ),
        sa.ForeignKeyConstraint(
            ["option_id"],
            ["ct.question_options.option_id"],
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["ct.questions.question_id"],
        ),
        sa.PrimaryKeyConstraint("assessment_id", "question_id"),
        schema="ct",
    )
    # use_alter FKs are skipped by create_table (tickets <-> agent_configs cycle).
    op.create_foreign_key(
        "fk_tickets_staging_cfg",
        "tickets",
        "agent_configs",
        ["staging_config_id"],
        ["config_id"],
        source_schema="ct",
        referent_schema="ct",
    )
    op.create_foreign_key(
        "fk_tickets_prod_cfg",
        "tickets",
        "agent_configs",
        ["production_config_id"],
        ["config_id"],
        source_schema="ct",
        referent_schema="ct",
    )
    _install_audit()
    _grant_app_role()


def downgrade() -> None:
    op.drop_table("risk_answers", schema="ct")
    op.drop_index(
        "uq_staged_commits_current",
        table_name="staged_commits",
        schema="ct",
        postgresql_where=sa.text("status IN ('staged', 'approved')"),
    )
    op.drop_table("staged_commits", schema="ct")
    op.drop_table("sanity_checks", schema="ct")
    op.drop_table("risk_assessments", schema="ct")
    op.drop_table("gate_requests", schema="ct")
    op.drop_table("exceptions", schema="ct")
    op.drop_table("config_tools", schema="ct")
    op.drop_table("config_models", schema="ct")
    op.drop_table("config_environments", schema="ct")
    op.drop_table("config_data_sources", schema="ct")
    op.drop_table("config_called_agents", schema="ct")
    op.drop_index("ix_audit_log_ticket", table_name="audit_log", schema="ct")
    op.drop_index("ix_audit_log_config", table_name="audit_log", schema="ct")
    op.drop_table("audit_log", schema="ct")
    op.drop_table("approvals", schema="ct")
    op.drop_table("question_options", schema="ct")
    op.drop_table("notifications", schema="ct")
    op.drop_index(
        "uq_assignments_active",
        table_name="assignments",
        schema="ct",
        postgresql_where=sa.text("unassigned_at IS NULL"),
    )
    op.drop_table("assignments", schema="ct")
    op.drop_index(
        "uq_agent_configs_one_open",
        table_name="agent_configs",
        schema="ct",
        postgresql_where=sa.text("status IN ('draft', 'in_review', 'staged')"),
    )
    op.drop_table("agent_configs", schema="ct")
    op.drop_index(
        "uq_user_roles_active",
        table_name="user_roles",
        schema="ct",
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.drop_table("user_roles", schema="ct")
    op.drop_table("tickets", schema="ct")
    op.drop_table("settings", schema="ct")
    op.drop_table("role_permissions", schema="ct")
    op.drop_table("questions", schema="ct")
    op.drop_index("uq_users_email", table_name="users", schema="ct")
    op.drop_table("users", schema="ct")
    op.drop_table("roles", schema="ct")
    op.drop_index(
        "uq_questionnaires_one_active",
        table_name="questionnaires",
        schema="ct",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.drop_table("questionnaires", schema="ct")
    op.drop_table("permissions", schema="ct")
    op.drop_table("models", schema="ct")
    op.drop_table("business_units", schema="ct")
    op.drop_table("build_reports", schema="ct")
    op.execute("DROP FUNCTION IF EXISTS ct.audit_row() CASCADE")
    op.execute("DROP FUNCTION IF EXISTS ct.audit_log_immutable() CASCADE")
    for name, _values in reversed(ENUM_TYPES):
        op.execute(f"DROP TYPE IF EXISTS ct.{name}")
