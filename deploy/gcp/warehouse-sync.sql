-- Copy Control Tower records from Cloud SQL into the BigQuery warehouse
-- (design 6.1, 6.2). Run every 15 minutes by a BigQuery scheduled query.
-- Cloud SQL stays the system of record; this copy is for cross-agent queries,
-- the regulator evidence pack and the panes. Read-only role: ct_reader.
-- @DATASET@ and @CONNECTION@ are filled in by deploy-control-tower.sh.

-- Audit log: append only, so copy the new rows since the last run.
CREATE TABLE IF NOT EXISTS `@DATASET@.audit_log` (
  log_id STRING, ticket_id STRING, config_id STRING, changed_by STRING, acted_by STRING,
  table_name STRING, row_id STRING, action STRING, actor_type STRING,
  changes JSON, changed_at TIMESTAMP, copied_at TIMESTAMP
)
PARTITION BY DATE(changed_at);

INSERT INTO `@DATASET@.audit_log`
SELECT log_id, ticket_id, config_id, changed_by, acted_by, table_name, row_id, action, actor_type,
       PARSE_JSON(changes), changed_at, CURRENT_TIMESTAMP()
FROM EXTERNAL_QUERY('@CONNECTION@', '''
  SELECT log_id::text, ticket_id::text, config_id::text, changed_by::text, acted_by::text,
         table_name, row_id,
         action::text, actor_type::text, changes::text, changed_at
  FROM ct.audit_log ORDER BY changed_at
''')
WHERE changed_at > COALESCE(
  (SELECT MAX(changed_at) FROM `@DATASET@.audit_log`), TIMESTAMP '1970-01-01');

-- Current-state tables the evidence pack reads: small, so replace them.
CREATE OR REPLACE TABLE `@DATASET@.tickets` AS
SELECT * FROM EXTERNAL_QUERY('@CONNECTION@', '''
  SELECT ticket_id::text, ticket_number, title, status::text, current_stage::text,
         risk_tier::text, owner_id::text, business_unit_id::text, source_repo,
         agent_identifier, created_at
  FROM ct.tickets''');

CREATE OR REPLACE TABLE `@DATASET@.approvals` AS
SELECT * FROM EXTERNAL_QUERY('@CONNECTION@', '''
  SELECT approval_id::text, config_id::text, stage::text, decision::text, reason,
         approver_id::text, decided_at
  FROM ct.approvals''');

CREATE OR REPLACE TABLE `@DATASET@.gate_requests` AS
SELECT * FROM EXTERNAL_QUERY('@CONNECTION@', '''
  SELECT request_id::text, config_id::text, environment::text, decision::text, reason,
         image_digest, requested_by_sa, requested_at, deploy_result::text, deploy_url
  FROM ct.gate_requests''');
