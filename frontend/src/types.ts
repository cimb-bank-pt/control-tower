export type UserBrief = { user_id: string; display_name: string; email: string } | null;

export type Me = {
  user: { user_id: string; email: string; display_name: string };
  roles: string[];
  pending_roles: string[];
  dev_auth: boolean;
  // Demo mode: may the real Admin act as demo people, and who is really signed in.
  act_as: {
    available: boolean;
    domain: string | null;
    real_user: { user_id: string; email: string; display_name: string } | null;
  };
};

export type Reference = {
  business_units: { business_unit_id: string; name: string; is_sharia: boolean }[];
  models: { model_id: string; name: string; region: string; is_onshore: boolean }[];
  roles: { code: string; label: string }[];
  stages: { stage: string; label: string; role: string }[];
  registry_catalog: { kind: string; name: string; ref: string }[];
  residency: { onshore_only: boolean; allowed_regions: Record<string, string[]> };
  default_budgets: Record<string, unknown>;
};

export type TicketSummary = {
  ticket_id: string;
  ticket_number: number;
  ref: string;
  title: string;
  status: string;
  current_stage: string | null;
  current_stage_label: string | null;
  waiting_for_role: string | null;
  risk_tier: string | null;
  owner: UserBrief;
  created_at: string;
  can_act?: boolean;
};

export type AllowedAction = {
  stage: string;
  action: string;
  requires_reason: boolean;
  return_targets: string[];
};

export type GateCheck = {
  name: string;
  passed: boolean;
  expected: unknown;
  actual: unknown;
  message: string;
};

export type ExceptionRow = {
  exception_id: string;
  privilege: string;
  justification: string;
  duration: string | null;
  owner: UserBrief;
  owner_id: string;
  conditions: string | null;
  review_date: string | null;
  status: string | null;
  decided_by: UserBrief;
  decided_at: string | null;
};

export type EnvRecord = {
  runtime: string;
  gcp_project: string;
  service_account_email: string;
  iam_roles: string[];
  invoker_grants: string[];
  litellm_key_secret_name: string;
  litellm_key_alias: string;
  budget: number | null;
  credentials_secret_name: string | null;
  guardrail_names: string[];
  cmek_key_name: string | null;
  vpc_egress_setting: string | null;
  in_vpcsc_perimeter: boolean;
  config_repo_folder: string | null;
  iam_bindings: IamBinding[];
  recorded_by: UserBrief;
  recorded_at: string;
  confirmed_by: UserBrief;
  confirmed_at: string | null;
};

export type IamBinding = { resource: string; role: string; condition?: unknown };

export type TerraformProposal = {
  proposal_id: string;
  record: {
    runtime: string;
    gcp_project: string;
    service_account_email: string;
    iam_roles: string[];
    iam_bindings: IamBinding[];
    litellm_key_secret_name: string;
    litellm_key_alias: string;
    budget: number | null;
    config_repo_folder: string | null;
  };
  terraform: { run_id?: string; config_commit?: string };
  proposed_at: string;
};

export type Build = {
  purpose: string | null;
  model_ids: string[];
  models: { model_id: string; name: string; region: string }[];
  tools: {
    registry_entry: string | null;
    requested_tool_text: string | null;
    access_mode: string;
    access_reason: string | null;
  }[];
  called_ticket_ids: string[];
  data_sources: { source_name: string; access_mode: string }[];
  permissions_requested: string | null;
  personal_data_level: string | null;
  requested_budget: number | null;
  production_budget: number | null;
  solution_doc: { ref: string; filename: string; sha256: string } | null;
  residency_regions: string[];
};

export type TicketDetail = TicketSummary & {
  description: string;
  business_unit: { business_unit_id: string; name: string; is_sharia: boolean } | null;
  raised_by: UserBrief;
  source_repo: string | null;
  agent_identifier: string | null;
  agent_registry_entry: string | null;
  config: {
    config_id: string;
    version_number: number;
    status: string;
    change_type: string;
    submitted_by: UserBrief;
    submitted_at: string | null;
    approved_commit_id: string | null;
    change_reason: string | null;
  } | null;
  assignments: Record<string, UserBrief & { assigned_at: string; access_granted_at: string | null }>;
  approvals: {
    stage: string;
    stage_label: string;
    decision: string;
    reason: string | null;
    approver: UserBrief;
    decided_at: string;
  }[];
  stage_path: {
    stage: string;
    label: string;
    role: string;
    role_label: string;
    conditional: boolean;
    state: string;
  }[];
  risk: {
    assessment_id: string;
    answers: Record<string, string>;
    business_score: number | null;
    tech_score: number | null;
    triggers_fired: string[];
    computed_tier: string | null;
    final_tier: string | null;
    override_reason: string | null;
    submitted_at: string | null;
    finalised_at: string | null;
  } | null;
  build: Build | null;
  exceptions: ExceptionRow[];
  environments: Record<string, EnvRecord>;
  terraform_proposals: Record<string, TerraformProposal>;
  staged_commits: {
    commit_id: string;
    status: string;
    recorded_by: UserBrief;
    recorded_at: string;
    approved_by: UserBrief;
    approved_for_production_at: string | null;
  }[];
  gate_requests: {
    request_id: string;
    environment: string;
    decision: string;
    reason: string | null;
    checks: GateCheck[];
    image_digest: string | null;
    pipeline_name: string | null;
    requested_by_sa: string | null;
    requested_at: string;
    deploy_result: string | null;
    deploy_url: string | null;
  }[];
  pipeline: PipelineView | null;
  eval_runs: EvalBrief[];
  sanity_checks: { check_name: string; passed: boolean; result: string; detail: string; run_at: string }[];
  allowed_actions: AllowedAction[];
  live_version_number: number | null;
  can_start_version: boolean;
  editable: Record<"idea" | "risk" | "build" | "staging" | "production", boolean>;
};

export type Questionnaire = {
  questionnaire_id: string;
  version_number: number;
  ai_type_question: number;
  ai_types: Record<string, string>;
  questions: {
    question_id: string;
    question_number: number;
    section: string | null;
    question_text: string;
    ai_type: string | null;
    options: {
      option_id: string;
      label: string;
      option_text: string;
      score: number;
      is_tier2_trigger: boolean;
    }[];
  }[];
};

export type RiskPreview = {
  ai_type: string;
  business_score: number;
  business_rating: string;
  tech_score: number;
  tech_rating: string;
  triggers_fired: string[];
  matrix_tier: string;
  tier0_guard_failed: boolean;
  computed_tier: string;
};

export type Notification = {
  notification_id: string;
  ticket_id: string | null;
  event: string;
  priority: string;
  message: string;
  sent_at: string;
  read_at: string | null;
};

export type AdminUser = {
  user_id: string;
  email: string;
  display_name: string;
  status: string;
  // allowed = the Admin's decision; in_iap = live IAP check (null when IAP is not managed here)
  sign_in: { allowed: boolean; in_iap: boolean | null };
  roles: { user_role_id: string; role: string; approved: boolean; assigned_by: string | null }[];
};

export type SignInOverview = {
  managed: boolean;
  resource: string | null;
  error: string | null;
  outside_members: string[];
};

export type AuditRow = {
  log_id: string;
  table_name: string;
  row_id: string | null;
  action: string;
  actor_type: string;
  changed_by: UserBrief;
  acted_by: UserBrief;
  changes: Record<string, [unknown, unknown]>;
  changed_at: string;
};

export type EvalBrief = {
  eval_run_id: string;
  phase: "staging" | "production";
  status: string; // running | completed | error
  decision: "passed" | "failed" | "error" | null;
  pass_rate: number | null;
  threshold: number | null;
  passed: number | null;
  failed: number | null;
  errors: number | null;
  total: number | null;
  reason: string | null;
  finished_at: string | null;
  not_passed: { case_id: string; outcome: string; error: string | null; checks: unknown[] }[];
};

/** What the pipelines and Control Tower's jobs sent for the version being deployed. */
export type PipelineView = {
  environment: "staging" | "production";
  commit_id: string;
  checks_on: { eval: boolean; sanity: boolean };
  commit_check: { decision: string; mode: string | null; reason: string | null; image_digest: string | null } | null;
  build: { image_digest: string; image_tag: string | null; eval_cases_uri: string | null } | null;
  gate: { decision: string; reason: string | null; checks: GateCheck[]; requested_by: string | null } | null;
  release: {
    state: string;
    revision: string | null;
    candidate_url: string | null;
    traffic_percent: number | null;
    first_deploy: boolean;
    problem: string | null;
  } | null;
  eval: EvalBrief | null;
  sanity: { check: string; result: string; detail: string | null }[];
};
