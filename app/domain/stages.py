"""Roles and stages of the ticket journey (design doc sections 1 and 3)."""

from enum import StrEnum

from app.db.enums import Stage


class RoleCode(StrEnum):
    IDEA_OWNER = "idea_owner"
    IDEA_APPROVER = "idea_approver"
    AI_GOVERNANCE = "ai_governance"
    DEVELOPER = "developer"
    SENIOR_ARCHITECT = "senior_architect"
    PLATFORM_ENGINEER = "platform_engineer"
    QUALITY_OWNER = "quality_owner"
    TECH_LEAD = "tech_lead"
    SECURITY_ARCHITECT = "security_architect"
    DPO = "dpo"
    FINANCE = "finance"
    ADMIN = "admin"


ROLE_LABELS: dict[RoleCode, str] = {
    RoleCode.IDEA_OWNER: "Idea Owner",
    RoleCode.IDEA_APPROVER: "Idea Approver",
    RoleCode.AI_GOVERNANCE: "AI Governance (Risk Assessor)",
    RoleCode.DEVELOPER: "Developer",
    RoleCode.SENIOR_ARCHITECT: "Senior Architect",
    RoleCode.PLATFORM_ENGINEER: "Platform Engineer",
    RoleCode.QUALITY_OWNER: "Quality Owner",
    RoleCode.TECH_LEAD: "Tech Lead",
    RoleCode.SECURITY_ARCHITECT: "Security Architect",
    RoleCode.DPO: "DPO",
    RoleCode.FINANCE: "Finance",
    RoleCode.ADMIN: "Admin",
}

# Granting these needs a second sign-off (Appendix 9).
PRIVILEGED_ROLES = frozenset({RoleCode.ADMIN, RoleCode.AI_GOVERNANCE, RoleCode.TECH_LEAD})

# Roles that approve ticket stages. Admins may not hold them (Admins approve no tickets).
APPROVER_ROLES = frozenset(
    {
        RoleCode.IDEA_APPROVER,
        RoleCode.AI_GOVERNANCE,
        RoleCode.DPO,
        RoleCode.SENIOR_ARCHITECT,
        RoleCode.QUALITY_OWNER,
        RoleCode.SECURITY_ARCHITECT,
        RoleCode.TECH_LEAD,
    }
)

STAGE_ROLE: dict[Stage, RoleCode] = {
    Stage.S1: RoleCode.IDEA_OWNER,
    Stage.S2: RoleCode.IDEA_APPROVER,
    Stage.S3: RoleCode.IDEA_OWNER,
    Stage.S4: RoleCode.AI_GOVERNANCE,
    Stage.S5: RoleCode.IDEA_OWNER,
    Stage.S6: RoleCode.DEVELOPER,
    Stage.S6A: RoleCode.DPO,
    Stage.S6B: RoleCode.AI_GOVERNANCE,
    Stage.S7: RoleCode.SENIOR_ARCHITECT,
    Stage.S8: RoleCode.PLATFORM_ENGINEER,
    Stage.S9: RoleCode.DEVELOPER,
    Stage.S10: RoleCode.QUALITY_OWNER,
    Stage.S10A: RoleCode.SECURITY_ARCHITECT,
    Stage.S11: RoleCode.TECH_LEAD,
    Stage.S12: RoleCode.PLATFORM_ENGINEER,
}

STAGE_LABELS: dict[Stage, str] = {
    Stage.S1: "Idea submission",
    Stage.S2: "Idea approval",
    Stage.S3: "Risk questionnaire",
    Stage.S4: "Risk tiering",
    Stage.S5: "Developer assignment",
    Stage.S6: "Build submission",
    Stage.S6A: "DPO review",
    Stage.S6B: "Exception review",
    Stage.S7: "Architecture approval",
    Stage.S8: "Dev provisioning",
    Stage.S9: "Staging",
    Stage.S10: "Quality check",
    Stage.S10A: "Security review",
    Stage.S11: "Deployment approval",
    Stage.S12: "Production registration",
}

JOURNEY: list[Stage] = list(STAGE_LABELS)
CONDITIONAL_STAGES = frozenset({Stage.S6A, Stage.S6B})

APPROVAL_STAGES = frozenset(
    {Stage.S2, Stage.S4, Stage.S6A, Stage.S6B, Stage.S7, Stage.S10, Stage.S10A, Stage.S11}
)
OWNER_STAGES = frozenset({Stage.S1, Stage.S3, Stage.S5})
DEVELOPER_STAGES = frozenset({Stage.S6, Stage.S9})
PROVISIONING_STAGES = frozenset({Stage.S8, Stage.S12})
