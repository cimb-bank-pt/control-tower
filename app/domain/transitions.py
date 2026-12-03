"""Stage transition table for the onboarding journey (design doc 3.1-3.3).

Pure functions: no database, no web. The workflow service gathers the facts,
calls resolve(), and applies the result.
"""

from dataclasses import dataclass

from app.db.enums import ConfigStatus, PersonalDataLevel, Stage, TicketStatus


class TransitionError(ValueError):
    """The action is not valid at this stage."""


@dataclass(frozen=True)
class Facts:
    personal_data_level: PersonalDataLevel | None = None
    # True when a 6a approval exists for the current B5+B7 answers.
    dpo_review_current: bool = False
    # True when an exception on this config version has no decision yet.
    has_undecided_exceptions: bool = False


@dataclass(frozen=True)
class Outcome:
    next_stage: Stage | None
    ticket_status: TicketStatus | None = None
    config_status: ConfigStatus | None = None
    supersede_staged_commit: bool = False


# Where a reviewer can send a ticket back (doc 3.1 "assumption to confirm").
RETURN_TARGETS: dict[Stage, tuple[Stage, ...]] = {
    Stage.S2: (Stage.S1,),
    Stage.S4: (Stage.S3,),
    Stage.S6A: (Stage.S6,),
    Stage.S6B: (Stage.S6,),
    Stage.S7: (Stage.S6,),
    # Addition (slice 2): the developer finds the testing setup wrong (stage 8).
    Stage.S9: (Stage.S8,),
    Stage.S10: (Stage.S9,),
    Stage.S10A: (Stage.S9, Stage.S6),
    Stage.S11: (Stage.S9, Stage.S6),
}

# Stages that can reject the whole idea.
REJECT_STAGES = frozenset({Stage.S2})

# Forward actions per stage. Stage 6 and 6a are conditional (see below).
FORWARD: dict[tuple[Stage, str], Stage | None] = {
    (Stage.S1, "submit"): Stage.S2,
    (Stage.S2, "approve"): Stage.S3,
    (Stage.S3, "submit"): Stage.S4,
    (Stage.S4, "finalise"): Stage.S5,
    (Stage.S5, "assign_developer"): Stage.S6,
    (Stage.S6, "submit"): None,  # after_build()
    (Stage.S6A, "approve"): None,  # after_dpo()
    (Stage.S6B, "approve"): Stage.S7,
    (Stage.S7, "approve"): Stage.S8,
    (Stage.S8, "complete"): Stage.S9,
    (Stage.S9, "record_commit"): Stage.S9,  # waits for the staging deploy report
    (Stage.S10, "approve"): Stage.S10A,
    (Stage.S10A, "approve"): Stage.S11,
    (Stage.S11, "approve"): Stage.S12,
    (Stage.S12, "complete"): Stage.S12,  # waits for the production deploy report
    (Stage.S12, "rerun_sanity"): Stage.S12,
}


def after_dpo(facts: Facts) -> Stage:
    return Stage.S6B if facts.has_undecided_exceptions else Stage.S7


def after_build(facts: Facts) -> Stage:
    needs_dpo = facts.personal_data_level not in (None, PersonalDataLevel.NONE)
    if needs_dpo and not facts.dpo_review_current:
        return Stage.S6A
    return after_dpo(facts)


def actions_for(stage: Stage) -> list[str]:
    actions = [action for (s, action) in FORWARD if s == stage]
    if stage in RETURN_TARGETS:
        actions.append("return")
    if stage in REJECT_STAGES:
        actions.append("reject")
    return actions


def resolve(stage: Stage, action: str, facts: Facts, return_to: Stage | None = None) -> Outcome:
    if action == "return":
        targets = RETURN_TARGETS.get(stage)
        if not targets:
            raise TransitionError(f"stage {stage} cannot return a ticket")
        target = return_to or targets[0]
        if target not in targets:
            allowed = ", ".join(t.value for t in targets)
            raise TransitionError(f"stage {stage} can return only to: {allowed}")
        config_status = None
        if target == Stage.S6:
            config_status = ConfigStatus.DRAFT
        elif target == Stage.S9:
            config_status = ConfigStatus.IN_REVIEW
        # Every return from stage 9 on drops the staged commit: a new one is needed.
        return Outcome(
            next_stage=target,
            config_status=config_status,
            supersede_staged_commit=stage in (Stage.S9, Stage.S10, Stage.S10A, Stage.S11),
        )

    if action == "reject":
        if stage not in REJECT_STAGES:
            raise TransitionError(f"stage {stage} cannot reject a ticket")
        return Outcome(
            next_stage=None,
            ticket_status=TicketStatus.REJECTED,
            config_status=ConfigStatus.REJECTED,
        )

    if (stage, action) not in FORWARD:
        raise TransitionError(f"action '{action}' is not valid at stage {stage}")

    if stage == Stage.S6:
        return Outcome(next_stage=after_build(facts), config_status=ConfigStatus.IN_REVIEW)
    if stage == Stage.S6A:
        return Outcome(next_stage=after_dpo(facts))
    if stage == Stage.S2:
        return Outcome(next_stage=Stage.S3, ticket_status=TicketStatus.IN_REVIEW)
    return Outcome(next_stage=FORWARD[(stage, action)])
