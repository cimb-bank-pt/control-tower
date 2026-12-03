"""Audit log (design doc 6.2) and database privileges."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db.enums import ActorType
from app.db.session import set_actor
from app.models import AUDIT_PK_COLUMNS, BusinessUnit


def test_every_table_has_the_audit_trigger(db):
    rows = db.execute(
        text(
            "select c.relname from pg_trigger t join pg_class c on c.oid = t.tgrelid "
            "join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = 'ct' and t.tgname = 'audit_row'"
        )
    ).scalars()
    assert set(rows) == set(AUDIT_PK_COLUMNS)


def test_change_without_actor_is_refused(db):
    with pytest.raises(DBAPIError, match="actor_type is not set"), db.begin_nested():
        db.add(BusinessUnit(name="No actor BU", is_sharia=False))
        db.flush()


def test_insert_update_diff_and_noop_update(db):
    set_actor(db, ActorType.SCHEDULED_JOB, None)
    bu = BusinessUnit(name="Audit BU", is_sharia=False)
    db.add(bu)
    db.flush()
    bu.is_sharia = True
    db.flush()
    db.execute(text("update ct.business_units set is_sharia = true where name = 'Audit BU'"))
    rows = db.execute(
        text(
            "select action, changes from ct.audit_log where table_name = 'business_units' "
            "and row_id = :rid order by changed_at"
        ),
        {"rid": str(bu.business_unit_id)},
    ).all()
    assert [r.action for r in rows] == ["insert", "update"]  # no row for the no-op update
    assert rows[1].changes == {"is_sharia": [False, True]}
    assert rows[0].changes["name"] == [None, "Audit BU"]


@pytest.mark.parametrize(
    "sql",
    [
        "insert into ct.audit_log(table_name, action, actor_type, changes) "
        "values ('x', 'insert', 'user', '{}')",
        "update ct.audit_log set table_name = 'x'",
        "delete from ct.audit_log",
        "truncate ct.audit_log",
    ],
)
def test_app_role_cannot_write_audit_log(db, sql):
    with pytest.raises(DBAPIError, match="permission denied"), db.begin_nested():
        db.execute(text(sql))


def test_app_role_owns_nothing(db):
    owners = (
        db.execute(text("select distinct tableowner from pg_tables where schemaname = 'ct'"))
        .scalars()
        .all()
    )
    assert owners == ["ct_owner"]
    assert db.execute(text("select current_user")).scalar() == "ct_app"
