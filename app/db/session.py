"""Engine, sessions, and the audit actor.

Every write is audited by a database trigger that reads the transaction-local
settings ct.actor_type, ct.actor_id, ct.acted_by and ct.actor_principal.
set_actor() writes them for the current transaction; the after_begin listener
writes them again for later transactions of the same session.
"""

from collections.abc import Iterator
from uuid import UUID

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings
from app.db.enums import ActorType


class Base(DeclarativeBase):
    pass


_engine: Engine | None = None
_factory: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(get_settings().database_url, pool_pre_ping=True)
    return _engine


def session_factory() -> sessionmaker[Session]:
    global _factory
    if _factory is None:
        _factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    return _factory


_SET_ACTOR = text(
    "select set_config('ct.actor_type', :t, true), set_config('ct.actor_id', :i, true), "
    "set_config('ct.acted_by', :a, true), set_config('ct.actor_principal', :p, true)"
)


def _actor_params(actor: tuple) -> dict:
    actor_type, actor_id, acted_by, principal = actor
    return {"t": actor_type, "i": actor_id or "", "a": acted_by or "", "p": principal or ""}


def _apply_actor(session: Session) -> None:
    actor = session.info.get("actor")
    if actor:
        session.execute(_SET_ACTOR, _actor_params(actor))


def set_actor(
    session: Session,
    actor_type: ActorType,
    actor_id: UUID | None,
    acted_by: UUID | None = None,
    principal: str | None = None,
) -> None:
    """Name who is changing data in this session (required by the audit trigger).

    acted_by: demo mode only, the real Admin acting as actor_id.
    principal: the service account email of a pipeline or job.
    """
    session.info["actor"] = (
        actor_type.value,
        str(actor_id) if actor_id else None,
        str(acted_by) if acted_by else None,
        principal,
    )
    _apply_actor(session)


@event.listens_for(Session, "after_begin")
def _on_begin(session: Session, transaction, connection) -> None:
    actor = session.info.get("actor")
    if actor:
        connection.execute(_SET_ACTOR, _actor_params(actor))


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request.

    Write endpoints call db.commit() themselves before they return, so a failed
    commit becomes an error response. Anything not committed is rolled back.
    """
    session = session_factory()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
