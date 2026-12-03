"""Automatic risk tier detection (design doc Appendix 2).

Step 1: section scores. Answers score A=1, B=2, C=3; each section is scaled to 100.
Step 2: hard triggers. Any answer flagged as a Tier 2 trigger sends the ticket to Tier 2.
Step 3: tier matrix. Business rating x technical rating gives the tier; Tier 0 also
        needs the Tier 0 guard (by default Q7 = A and Q5 = A).

The rules (bands, matrix, guard) are data, so AI Governance can change the proposal
without a code change. Pure: no database.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from app.db.enums import QuestionSection, RiskTier

DEFAULT_RULES: dict = {
    "bands": [
        {"rating": "low", "min": 0, "max": 55},
        {"rating": "medium", "min": 56, "max": 77},
        {"rating": "high", "min": 78, "max": 100},
    ],
    # matrix[business][technical]
    "matrix": {
        "low": {"low": "tier_0", "medium": "tier_1", "high": "tier_1"},
        "medium": {"low": "tier_1", "medium": "tier_1", "high": "tier_2"},
        "high": {"low": "tier_2", "medium": "tier_2", "high": "tier_2"},
    },
    # Tier 0 needs every one of these answers; otherwise the ticket is Tier 1.
    "tier0_guard": {"7": "A", "5": "A"},
    # Question 0 picks the AI type; option label -> ai_type value on questions.
    "ai_type_question": 0,
    "ai_types": {"A": "ml_dl", "B": "gen_ai", "C": "off_the_shelf"},
}


class RiskInputError(ValueError):
    pass


@dataclass(frozen=True)
class OptionSpec:
    label: str
    score: Decimal
    is_tier2_trigger: bool = False
    text: str = ""


@dataclass(frozen=True)
class QuestionSpec:
    number: int
    section: QuestionSection | None
    ai_type: str | None
    options: Mapping[str, OptionSpec]
    text: str = ""
    weight: Decimal = Decimal(1)


@dataclass(frozen=True)
class QuestionnaireSpec:
    questions: list[QuestionSpec]
    rules: dict = field(default_factory=lambda: DEFAULT_RULES)


@dataclass(frozen=True)
class RiskResult:
    ai_type: str
    business_score: Decimal
    business_rating: str
    tech_score: Decimal
    tech_rating: str
    triggers_fired: list[str]
    matrix_tier: RiskTier
    tier0_guard_failed: bool
    computed_tier: RiskTier


def applicable_questions(spec: QuestionnaireSpec, ai_type: str) -> list[QuestionSpec]:
    return [q for q in spec.questions if q.ai_type in (None, ai_type)]


def _round(value: Fraction) -> Decimal:
    return (Decimal(value.numerator) / Decimal(value.denominator)).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )


def _rating(score: Decimal, bands: list[dict]) -> str:
    for band in bands:
        if band["min"] <= score <= band["max"]:
            return band["rating"]
    raise RiskInputError(f"score {score} is outside every band")


def _section_score(questions: list[QuestionSpec], answers: Mapping[int, str]) -> Decimal:
    total = Fraction(0)
    maximum = Fraction(0)
    for q in questions:
        option = q.options[answers[q.number]]
        top = max(o.score for o in q.options.values())
        total += Fraction(option.score) * Fraction(q.weight)
        maximum += Fraction(top) * Fraction(q.weight)
    if maximum == 0:
        raise RiskInputError("a section has no scored questions")
    return _round(total / maximum * 100)


def compute_tier(spec: QuestionnaireSpec, answers: Mapping[int, str]) -> RiskResult:
    """answers: question number -> option label (A/B/C)."""
    rules = spec.rules
    type_q = rules["ai_type_question"]
    if type_q not in answers:
        raise RiskInputError(f"question {type_q} (AI type) is not answered")
    ai_type = rules["ai_types"].get(answers[type_q])
    if ai_type is None:
        raise RiskInputError(f"unknown AI type answer '{answers[type_q]}'")

    questions = applicable_questions(spec, ai_type)
    numbers = {q.number for q in questions}
    extra = set(answers) - numbers
    if extra:
        raise RiskInputError(f"answers for questions that do not apply: {sorted(extra)}")
    missing = numbers - set(answers)
    if missing:
        raise RiskInputError(f"questions not answered: {sorted(missing)}")
    for q in questions:
        if answers[q.number] not in q.options:
            raise RiskInputError(f"question {q.number}: unknown option '{answers[q.number]}'")

    business = [q for q in questions if q.section == QuestionSection.BUSINESS]
    technical = [q for q in questions if q.section == QuestionSection.TECHNICAL]
    business_score = _section_score(business, answers)
    tech_score = _section_score(technical, answers)
    business_rating = _rating(business_score, rules["bands"])
    tech_rating = _rating(tech_score, rules["bands"])

    triggers = [
        f"Q{q.number}={answers[q.number]}"
        for q in questions
        if q.options[answers[q.number]].is_tier2_trigger
    ]
    matrix_tier = RiskTier(rules["matrix"][business_rating][tech_rating])

    guard_failed = False
    if triggers:
        computed = RiskTier.TIER_2
    else:
        computed = matrix_tier
        if computed == RiskTier.TIER_0:
            guard = rules.get("tier0_guard", {})
            if any(answers.get(int(n)) != label for n, label in guard.items()):
                computed = RiskTier.TIER_1
                guard_failed = True

    return RiskResult(
        ai_type=ai_type,
        business_score=business_score,
        business_rating=business_rating,
        tech_score=tech_score,
        tech_rating=tech_rating,
        triggers_fired=triggers,
        matrix_tier=matrix_tier,
        tier0_guard_failed=guard_failed,
        computed_tier=computed,
    )
