"""Model residency check at build submission (Appendix 7, conditions CP1/CP2).

Doc rule: every agent is onshore-only while the onshore-only configuration
applies, and a Tier 2 agent is never offshore. Allowed regions per tier are a
setting, so the Bank can decide (for example) whether asia-southeast1 counts.
"""

from dataclasses import dataclass

from app.db.enums import RiskTier

DEFAULT_POLICY: dict = {
    "onshore_only": True,
    "allowed_regions": {
        "tier_0": ["asia-southeast2"],
        "tier_1": ["asia-southeast2"],
        "tier_2": ["asia-southeast2"],
    },
}


@dataclass(frozen=True)
class ModelChoice:
    name: str
    region: str


def check_models(tier: RiskTier, models: list[ModelChoice], policy: dict) -> list[str]:
    """Return one error per model that the policy does not allow (empty = pass)."""
    restricted = bool(policy.get("onshore_only", True)) or tier == RiskTier.TIER_2
    if not restricted:
        return []
    allowed = set(policy.get("allowed_regions", {}).get(tier.value, []))
    who = "High-risk agents" if tier == RiskTier.TIER_2 else "Agents under the onshore-only rule"
    return [
        f"{m.name} runs in {m.region}. {who} may only use models in: "
        f"{', '.join(sorted(allowed)) or 'no region yet'}."
        for m in models
        if m.region not in allowed
    ]


def regions_of(models: list[ModelChoice]) -> list[str]:
    return sorted({m.region for m in models})
