"""Risk questionnaire (stage 3) and tier finalisation (stage 4)."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.enums import QuestionnaireStatus, RiskTier
from app.domain.risk import (
    OptionSpec,
    QuestionnaireSpec,
    QuestionSpec,
    RiskInputError,
    RiskResult,
    compute_tier,
)
from app.models import (
    AgentConfig,
    Question,
    Questionnaire,
    QuestionOption,
    RiskAnswer,
    RiskAssessment,
)
from app.services.common import ServiceError, get_setting, now


def active_questionnaire(db: Session) -> Questionnaire:
    q = db.scalar(select(Questionnaire).where(Questionnaire.status == QuestionnaireStatus.ACTIVE))
    if q is None:
        raise ServiceError(500, "no_questionnaire", "no active risk questionnaire is seeded")
    return q


def questionnaire_payload(db: Session, questionnaire: Questionnaire) -> dict:
    questions = db.scalars(
        select(Question)
        .where(Question.questionnaire_id == questionnaire.questionnaire_id)
        .order_by(Question.question_number, Question.ai_type)
    ).all()
    options = db.scalars(
        select(QuestionOption).where(
            QuestionOption.question_id.in_([q.question_id for q in questions])
        )
    ).all()
    by_q: dict[uuid.UUID, list[QuestionOption]] = {}
    for o in options:
        by_q.setdefault(o.question_id, []).append(o)
    rules = get_setting(db, "risk_rules")
    return {
        "questionnaire_id": questionnaire.questionnaire_id,
        "version_number": questionnaire.version_number,
        "ai_type_question": rules["ai_type_question"],
        "ai_types": rules["ai_types"],
        "questions": [
            {
                "question_id": q.question_id,
                "question_number": q.question_number,
                "section": q.section.value if q.section else None,
                "question_text": q.question_text,
                "ai_type": q.ai_type,
                "options": [
                    {
                        "option_id": o.option_id,
                        "label": o.label,
                        "option_text": o.option_text,
                        "score": o.score,
                        "is_tier2_trigger": o.is_tier2_trigger,
                    }
                    for o in sorted(by_q.get(q.question_id, []), key=lambda o: o.label)
                ],
            }
            for q in questions
        ],
    }


def spec_for(db: Session, questionnaire_id: uuid.UUID) -> tuple[QuestionnaireSpec, dict]:
    """Return the pure spec and a map option_id -> (question_number, ai_type, label)."""
    questions = db.scalars(
        select(Question).where(Question.questionnaire_id == questionnaire_id)
    ).all()
    options = db.scalars(
        select(QuestionOption).where(
            QuestionOption.question_id.in_([q.question_id for q in questions])
        )
    ).all()
    by_q: dict[uuid.UUID, dict[str, OptionSpec]] = {}
    option_index: dict[uuid.UUID, tuple[int, str | None, str]] = {}
    q_by_id = {q.question_id: q for q in questions}
    for o in options:
        by_q.setdefault(o.question_id, {})[o.label] = OptionSpec(
            o.label, o.score, o.is_tier2_trigger, o.option_text
        )
        q = q_by_id[o.question_id]
        option_index[o.option_id] = (q.question_number, q.ai_type, o.label)
    spec = QuestionnaireSpec(
        [
            QuestionSpec(
                q.question_number,
                q.section,
                q.ai_type,
                by_q.get(q.question_id, {}),
                q.question_text,
            )
            for q in questions
        ],
        get_setting(db, "risk_rules"),
    )
    return spec, option_index


def current_assessment(db: Session, config: AgentConfig) -> RiskAssessment | None:
    return db.scalar(
        select(RiskAssessment)
        .where(RiskAssessment.config_id == config.config_id)
        .order_by(RiskAssessment.submitted_at.desc().nulls_first())
        .limit(1)
    )


def answers_by_number(db: Session, assessment: RiskAssessment) -> dict[int, str]:
    _, option_index = spec_for(db, assessment.questionnaire_id)
    rows = db.scalars(
        select(RiskAnswer).where(RiskAnswer.assessment_id == assessment.assessment_id)
    ).all()
    result: dict[int, str] = {}
    for row in rows:
        number, _ai_type, label = option_index[row.option_id]
        result[number] = label
    return result


def save_answers(db: Session, config: AgentConfig, option_ids: list[uuid.UUID]) -> RiskAssessment:
    """Replace the draft answers of the config's open assessment."""
    assessment = current_assessment(db, config)
    if assessment is None or assessment.finalised_at is not None:
        assessment = RiskAssessment(
            config_id=config.config_id,
            questionnaire_id=active_questionnaire(db).questionnaire_id,
        )
        db.add(assessment)
        db.flush()
    elif assessment.submitted_at is not None:
        # Returned from stage 4: reopen the same assessment for editing.
        assessment.submitted_at = None
        assessment.computed_tier = None
    options = db.scalars(select(QuestionOption).where(QuestionOption.option_id.in_(option_ids)))
    chosen = {o.question_id: o.option_id for o in options}
    if len(chosen) != len(set(option_ids)):
        raise ServiceError(422, "validation", "each question takes exactly one known option")
    existing = {
        a.question_id: a
        for a in db.scalars(
            select(RiskAnswer).where(RiskAnswer.assessment_id == assessment.assessment_id)
        )
    }
    for qid, row in existing.items():
        if qid not in chosen:
            db.delete(row)
        elif row.option_id != chosen[qid]:
            row.option_id = chosen[qid]
    for qid, oid in chosen.items():
        if qid not in existing:
            db.add(
                RiskAnswer(assessment_id=assessment.assessment_id, question_id=qid, option_id=oid)
            )
    db.flush()
    return assessment


def evaluate(db: Session, assessment: RiskAssessment) -> RiskResult:
    spec, _ = spec_for(db, assessment.questionnaire_id)
    try:
        return compute_tier(spec, answers_by_number(db, assessment))
    except RiskInputError as exc:
        raise ServiceError(422, "risk_incomplete", "Answer every risk question first.") from exc


def submit(db: Session, assessment: RiskAssessment, user_id: uuid.UUID) -> RiskResult:
    result = evaluate(db, assessment)
    assessment.business_score = result.business_score
    assessment.tech_score = result.tech_score
    assessment.triggers_fired = result.triggers_fired
    assessment.computed_tier = result.computed_tier
    assessment.submitted_by = user_id
    assessment.submitted_at = now()
    return result


def finalise(
    db: Session,
    assessment: RiskAssessment,
    user_id: uuid.UUID,
    final_tier: RiskTier,
    override_reason: str | None,
) -> None:
    if assessment.computed_tier is None:
        raise ServiceError(409, "risk_not_submitted", "the questionnaire is not submitted")
    if final_tier != assessment.computed_tier and not (override_reason or "").strip():
        raise ServiceError(
            422,
            "validation",
            "Give a reason for changing the calculated risk level.",
            [{"field": "override_reason", "message": "required for an override"}],
        )
    assessment.final_tier = final_tier
    assessment.override_reason = override_reason if final_tier != assessment.computed_tier else None
    assessment.finalised_by = user_id
    assessment.finalised_at = now()


def preview(db: Session, answers: dict[int, str]) -> RiskResult:
    q = active_questionnaire(db)
    spec, _ = spec_for(db, q.questionnaire_id)
    try:
        return compute_tier(spec, answers)
    except RiskInputError as exc:
        raise ServiceError(422, "risk_incomplete", str(exc)) from exc
