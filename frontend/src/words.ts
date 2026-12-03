// Plain-language labels for the whole UI. The API keeps the doc's codes;
// people see these words.

export const ROLE_WORDS: Record<string, string> = {
  idea_owner: "Idea Owner",
  idea_approver: "Idea Approver",
  ai_governance: "AI Governance",
  developer: "Developer",
  senior_architect: "Senior Architect",
  platform_engineer: "Platform Engineer",
  quality_owner: "Quality Owner",
  security_architect: "Security Architect",
  tech_lead: "Tech Lead",
  dpo: "Privacy Officer (DPO)",
  finance: "Finance",
  admin: "Admin",
};

type StepText = { title: string; you: string; waiting: string };

// One entry per step: the short name, what the person must do, and what
// everyone else sees while they wait.
export const STEP: Record<string, StepText> = {
  "1": {
    title: "Write the idea",
    you: "Describe the agent idea, then send it for approval.",
    waiting: "The Idea Owner is writing the idea.",
  },
  "2": {
    title: "Approve the idea",
    you: "Read the idea. Approve it, send it back with a reason, or reject it.",
    waiting: "Waiting for an Idea Approver to approve the idea.",
  },
  "3": {
    title: "Answer the risk questions",
    you: "Answer 12 short questions. Control Tower calculates the risk level.",
    waiting: "The Idea Owner is answering the risk questions.",
  },
  "4": {
    title: "Confirm the risk level",
    you: "Check the calculated risk level. Confirm it, or change it and give a reason.",
    waiting: "Waiting for AI Governance to confirm the risk level.",
  },
  "5": {
    title: "Choose a developer",
    you: "Choose the developer who will build this agent.",
    waiting: "The Idea Owner is choosing a developer.",
  },
  "6": {
    title: "Describe how it is built",
    you: "Tell the reviewers how the agent works: models, tools, data, access, and the design document.",
    waiting: "The developer is describing how the agent is built.",
  },
  "6a": {
    title: "Privacy review",
    you: "Check how this agent uses personal data. Approve, or send it back with a reason.",
    waiting: "Waiting for the Privacy Officer to review personal data.",
  },
  "6b": {
    title: "Approve special permissions",
    you: "The developer asked for permissions beyond the normal rules. Decide on each one and set a review date.",
    waiting: "Waiting for AI Governance to decide on special permissions.",
  },
  "7": {
    title: "Architecture review",
    you: "Check the design. Approve it and name the code repository, or send it back.",
    waiting: "Waiting for the Senior Architect to review the design.",
  },
  "8": {
    title: "Set up testing",
    you: "Write the agent's Terraform (test account, permissions, AI key) and merge it. Then use the values terraform apply sent, and mark testing ready.",
    waiting: "Waiting for the Platform Engineer to set up the test environment.",
  },
  "9": {
    title: "Deploy to testing",
    you: "Tell Control Tower which code version to test, then push a git tag (staging-v…) on it. The build pipeline asks Control Tower first; after the Platform Engineer merges the image PR, the deploy pipeline deploys it and the quality check runs.",
    waiting: "Waiting for the developer's version to be built, deployed to testing and checked.",
  },
  "10": {
    title: "Quality check",
    you: "The agent passed the automatic quality check in testing. Review the score and test it yourself, then approve or send it back.",
    waiting: "Waiting for the Quality Owner to check the tested agent.",
  },
  "10a": {
    title: "Security review",
    you: "Review the tested agent and the tools it uses. Approve it for production, or send it back.",
    waiting: "Waiting for the Security Architect's review.",
  },
  "11": {
    title: "Approve go-live",
    you: "Approve this exact tested version for production and set the production budget.",
    waiting: "Waiting for the Tech Lead to approve go-live.",
  },
  "12": {
    title: "Set up production",
    you: "Write and merge the production Terraform, use the values it sent, and mark production ready. The developer then tags the same version for production.",
    waiting: "Waiting for the production setup, the deploy at 0% and the quality and sanity checks.",
  },
};

export const PHASES: { name: string; steps: string[] }[] = [
  { name: "Idea", steps: ["1", "2"] },
  { name: "Risk check", steps: ["3", "4"] },
  { name: "Build & reviews", steps: ["5", "6", "6a", "6b", "7"] },
  { name: "Testing", steps: ["8", "9", "10", "10a"] },
  { name: "Go live", steps: ["11", "12"] },
];

export function phaseOf(step: string | null): number {
  if (!step) return PHASES.length; // finished
  return PHASES.findIndex((p) => p.steps.includes(step));
}

export const RISK_WORDS: Record<string, string> = {
  tier_0: "Low risk",
  tier_1: "Medium risk",
  tier_2: "High risk",
};

export const STATUS_WORDS: Record<string, string> = {
  idea: "Idea",
  in_review: "In progress",
  live: "Live",
  rejected: "Rejected",
  decommissioning: "Retiring",
  decommissioned: "Retired",
};

export const CHECK_WORDS: Record<string, string> = {
  repository_registered: "The code repository is known",
  ticket_state: "The ticket is approved for this environment",
  environment_recorded: "The setup was recorded by the Platform Engineer",
  image_reported: "The build pipeline reported this build",
  image_repository: "The build came from the right repository",
  commit_matches: "It is exactly the approved code version",
  identity_matches: "It runs as the approved account",
  iam_roles_match: "It has only the approved permissions",
  key_secret_matches: "It uses the approved AI key",
};

export const GOLIVE_WORDS: Record<string, string> = {
  no_direct_model_access: "The agent cannot call the AI model directly",
  traces: "Activity is being recorded (traces)",
  guardrails: "Model Armor screens prompts and answers",
  vpcsc_perimeter: "It is inside the bank's network fence",
  cmek: "Its data uses the bank's own encryption key",
  psc_routing: "Its traffic stays on private routes",
  gateway_routing: "All AI calls go through the gateway",
  residency: "Its AI models run in allowed regions",
};

export const EVENT_WORDS: Record<string, string> = {
  stage_assigned: "Your turn",
  ticket_returned: "Sent back",
  ticket_approved: "Approved",
  ticket_rejected: "Rejected",
  sanity_check_failed: "Sanity check failed",
  deploy_blocked: "Deploy blocked",
  eval_failed: "Quality check failed",
  eval_error: "Quality check could not run",
  exception_review_due: "Review due",
  decommission_requested: "Retirement requested",
  alert: "Alert",
};

export const PERSONAL_DATA_WORDS: Record<string, string> = {
  none: "No personal data",
  general: "General personal data",
  sensitive: "Sensitive personal data",
};

export const TABLE_WORDS: Record<string, string> = {
  tickets: "Ticket",
  agent_configs: "Agent version",
  approvals: "Decision",
  assignments: "People",
  risk_assessments: "Risk result",
  risk_answers: "Risk answer",
  config_models: "AI model choice",
  config_tools: "Tool",
  config_called_agents: "Other agent",
  config_data_sources: "Data source",
  exceptions: "Special permission",
  config_environments: "Setup record",
  staged_commits: "Code version",
  gate_requests: "Deploy check",
  commit_checks: "Build check",
  releases: "Release",
  eval_runs: "Quality check",
  eval_scores: "Test case result",
  environment_record_proposals: "Terraform values",
  sanity_checks: "Sanity check",
  notifications: "Message",
};
