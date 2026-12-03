"""audit_log.acted_by: in demo mode, the real Admin who acted as changed_by.

The audit trigger reads the transaction-local setting ct.acted_by (set by the
app only when an Admin acts as a demo person) and stores it with the row.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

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
    (log_id, ticket_id, config_id, changed_by, acted_by, table_name, row_id,
     action, actor_type, changes, changed_at)
  VALUES
    (gen_random_uuid(), v_ticket, v_config, nullif(v_actor_id, '')::uuid, v_acted_by::uuid,
     TG_TABLE_NAME, v_row,
     lower(TG_OP)::ct.audit_action, v_actor_type::ct.actor_type, diff, clock_timestamp());
  RETURN NULL;
END
$fn$;
"""

OLD_FUNCTION = r"""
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


def upgrade() -> None:
    op.add_column("audit_log", sa.Column("acted_by", sa.UUID(), nullable=True), schema="ct")
    op.create_foreign_key(
        "audit_log_acted_by_fkey",
        "audit_log",
        "users",
        ["acted_by"],
        ["user_id"],
        source_schema="ct",
        referent_schema="ct",
    )
    op.execute(AUDIT_FUNCTION)


def downgrade() -> None:
    op.execute(OLD_FUNCTION)
    op.drop_constraint("audit_log_acted_by_fkey", "audit_log", schema="ct", type_="foreignkey")
    op.drop_column("audit_log", "acted_by", schema="ct")
