"""Load seed data (idempotent).

python -m app.seed            roles, permissions, questionnaire, reference data,
                              CT_BOOTSTRAP_ADMINS
python -m app.seed --demo     also the local demo users and dev settings
"""

import argparse
from datetime import date
from decimal import Decimal
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.enums import ActorType, QuestionnaireStatus, QuestionSection, UserStatus
from app.db.session import session_factory, set_actor
from app.models import (
    BusinessUnit,
    Model,
    Permission,
    Question,
    Questionnaire,
    QuestionOption,
    Role,
    RolePermission,
    Setting,
    User,
    UserRole,
)
from app.services import roles_svc
from app.services.common import now, role_id

SEED_DIR = Path(__file__).resolve().parent.parent / "seed"
SCORES = {"A": Decimal(1), "B": Decimal(2), "C": Decimal(3)}


def _load(name: str) -> dict:
    return yaml.safe_load((SEED_DIR / name).read_text())


def seed_roles(db: Session) -> None:
    data = _load("roles.yaml")
    for name, description in data["roles"].items():
        role = db.scalar(select(Role).where(Role.name == name))
        if role is None:
            db.add(Role(name=name, description=description))
        elif role.description != description:
            role.description = description
    db.flush()
    for code, roles in data["permissions"].items():
        perm = db.scalar(select(Permission).where(Permission.code == code))
        if perm is None:
            perm = Permission(code=code, description=code.replace(".", " ").replace("_", " "))
            db.add(perm)
            db.flush()
        for name in roles:
            rid = role_id(db, name)
            if db.get(RolePermission, (rid, perm.permission_id)) is None:
                db.add(RolePermission(role_id=rid, permission_id=perm.permission_id))
    db.flush()


def seed_questionnaire(db: Session) -> None:
    data = _load("questionnaire_v1.yaml")
    if db.scalar(select(Questionnaire).where(Questionnaire.version_number == data["version"])):
        return
    q = Questionnaire(
        version_number=data["version"],
        effective_from=date.fromisoformat(str(data["effective_from"])),
        status=QuestionnaireStatus.ACTIVE,
    )
    db.add(q)
    db.flush()
    for item in data["questions"]:
        section = QuestionSection(item["section"]) if item.get("section") else None
        question = Question(
            questionnaire_id=q.questionnaire_id,
            question_number=item["number"],
            section=section,
            question_text=item["text"],
            ai_type=item.get("ai_type"),
        )
        db.add(question)
        db.flush()
        triggers = set(item.get("triggers", []))
        for label, text in item["options"].items():
            db.add(
                QuestionOption(
                    question_id=question.question_id,
                    label=label,
                    option_text=text,
                    score=Decimal(0) if item["number"] == 0 else SCORES[label],
                    is_tier2_trigger=label in triggers,
                )
            )
    db.flush()


def seed_reference(db: Session) -> None:
    data = _load("reference.yaml")
    for bu in data["business_units"]:
        if db.scalar(select(BusinessUnit).where(BusinessUnit.name == bu["name"])) is None:
            db.add(BusinessUnit(**bu))
    for m in data["models"]:
        if db.scalar(select(Model).where(Model.name == m["name"])) is None:
            db.add(Model(**m))
    db.flush()


def seed_bootstrap_admins(db: Session) -> None:
    for email in get_settings().bootstrap_admins:
        roles_svc.bootstrap_admin(db, email)


def seed_demo(db: Session) -> None:
    data = _load("demo.yaml")
    for item in data["users"]:
        user = db.scalar(select(User).where(User.email == item["email"]))
        if user is None:
            user = User(email=item["email"], display_name=item["name"], status=UserStatus.ACTIVE)
            db.add(user)
            db.flush()
        for name in item["roles"]:
            rid = role_id(db, name)
            exists = db.scalar(
                select(UserRole).where(
                    UserRole.user_id == user.user_id,
                    UserRole.role_id == rid,
                    UserRole.revoked_at.is_(None),
                )
            )
            if exists is None:
                db.add(UserRole(user_id=user.user_id, role_id=rid, approved_at=now()))
    for key, value in data["settings"].items():
        row = db.get(Setting, key)
        if row is None:
            db.add(Setting(setting_key=key, setting_value=value))
    db.flush()


def run(db: Session, demo: bool = False) -> None:
    set_actor(db, ActorType.SCHEDULED_JOB, None)
    seed_roles(db)
    seed_questionnaire(db)
    seed_reference(db)
    if demo:
        seed_demo(db)  # before bootstrap admins, so demo names win
    seed_bootstrap_admins(db)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--demo", action="store_true", help="also load local demo users")
    args = parser.parse_args()
    if args.demo and get_settings().env not in {"local", "test", "demo"}:
        raise SystemExit("demo data is for CT_ENV=local, test or demo only")
    db = session_factory()()
    try:
        run(db, demo=args.demo)
        db.commit()
    finally:
        db.close()
    print("seed done" + (" (with demo users)" if args.demo else ""))


if __name__ == "__main__":
    main()
