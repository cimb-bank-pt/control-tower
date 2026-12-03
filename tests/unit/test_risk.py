from decimal import Decimal

import pytest

from app.db.enums import QuestionSection, RiskTier
from app.domain.risk import (
    DEFAULT_RULES,
    OptionSpec,
    QuestionnaireSpec,
    QuestionSpec,
    RiskInputError,
    compute_tier,
)

B, T = QuestionSection.BUSINESS, QuestionSection.TECHNICAL
TRIGGERS = {(1, None), (2, None), (5, None), (7, None), (11, "off_the_shelf")}


def _q(number, section, ai_type=None):
    trigger_c = (number, ai_type) in TRIGGERS
    options = {
        "A": OptionSpec("A", Decimal(1)),
        "B": OptionSpec("B", Decimal(2)),
        "C": OptionSpec("C", Decimal(3), is_tier2_trigger=trigger_c),
    }
    return QuestionSpec(number, section, ai_type, options)


def spec() -> QuestionnaireSpec:
    q0 = QuestionSpec(
        0,
        None,
        None,
        {k: OptionSpec(k, Decimal(0)) for k in "ABC"},
    )
    questions = [q0] + [_q(n, B) for n in range(1, 6)] + [_q(n, T) for n in (6, 7, 8)]
    for ai_type in ("ml_dl", "gen_ai", "off_the_shelf"):
        questions += [_q(n, T, ai_type) for n in (9, 10, 11)]
    return QuestionnaireSpec(questions, DEFAULT_RULES)


def answers(ai="B", **overrides):
    base = {0: ai, **{n: "A" for n in range(1, 12)}}
    base.update({int(k[1:]): v for k, v in overrides.items()})
    return base


def test_all_a_is_tier0():
    r = compute_tier(spec(), answers())
    assert r.computed_tier == RiskTier.TIER_0
    assert (r.business_score, r.tech_score) == (Decimal(33), Decimal(33))
    assert r.triggers_fired == []


@pytest.mark.parametrize("q", ["q5", "q7"])
def test_tier0_guard(q):
    r = compute_tier(spec(), answers(**{q: "B"}))
    assert r.matrix_tier == RiskTier.TIER_0
    assert r.computed_tier == RiskTier.TIER_1
    assert r.tier0_guard_failed


@pytest.mark.parametrize("q", ["q1", "q2", "q5", "q7"])
def test_single_hard_trigger(q):
    r = compute_tier(spec(), answers(**{q: "C"}))
    assert r.computed_tier == RiskTier.TIER_2
    assert r.triggers_fired == [f"Q{q[1:]}=C"]


def test_off_the_shelf_q11_is_trigger_but_gen_ai_is_not():
    assert compute_tier(spec(), answers(ai="C", q11="C")).computed_tier == RiskTier.TIER_2
    r = compute_tier(spec(), answers(ai="B", q11="C"))
    assert r.triggers_fired == []
    assert r.tech_score == Decimal(44)  # 8/18: only the score rises
    assert r.computed_tier == RiskTier.TIER_0


def test_several_triggers_listed():
    r = compute_tier(spec(), answers(q1="C", q7="C"))
    assert r.triggers_fired == ["Q1=C", "Q7=C"]


def test_business_high_without_trigger():
    # Q1=B Q2=B Q3=C Q4=C Q5=B -> 12/15 = 80 -> high; tech all A -> low -> Tier 2
    r = compute_tier(spec(), answers(q1="B", q2="B", q3="C", q4="C", q5="B"))
    assert r.business_rating == "high"
    assert r.triggers_fired == []
    assert r.computed_tier == RiskTier.TIER_2


def test_band_edges_round_half_up():
    # tech raw 10/18 = 55.6 -> 56 -> medium; 14/18 = 77.8 -> 78 -> high
    r = compute_tier(spec(), answers(q6="B", q8="B", q9="B", q10="B"))
    assert r.tech_score == Decimal(56) and r.tech_rating == "medium"
    r = compute_tier(spec(), answers(q6="C", q8="C", q9="B", q10="B", q11="C"))
    assert r.tech_score == Decimal(78) and r.tech_rating == "high"


@pytest.mark.parametrize(
    ("business", "tech", "tier"),
    [
        ("low", "low", "tier_0"),
        ("low", "medium", "tier_1"),
        ("low", "high", "tier_1"),
        ("medium", "low", "tier_1"),
        ("medium", "medium", "tier_1"),
        ("medium", "high", "tier_2"),
        ("high", "low", "tier_2"),
        ("high", "medium", "tier_2"),
        ("high", "high", "tier_2"),
    ],
)
def test_matrix(business, tech, tier):
    assert DEFAULT_RULES["matrix"][business][tech] == tier


def test_missing_and_extra_answers():
    a = answers()
    del a[4]
    with pytest.raises(RiskInputError, match="not answered"):
        compute_tier(spec(), a)
    a = answers()
    a[12] = "A"
    with pytest.raises(RiskInputError, match="do not apply"):
        compute_tier(spec(), a)
    with pytest.raises(RiskInputError, match="AI type"):
        compute_tier(spec(), {n: "A" for n in range(1, 12)})


def test_ofin_is_tier2_via_q5_and_q7():
    r = compute_tier(spec(), answers(q1="B", q2="B", q3="B", q4="C", q5="C", q7="C", q8="B"))
    assert r.computed_tier == RiskTier.TIER_2
    assert r.triggers_fired == ["Q5=C", "Q7=C"]
