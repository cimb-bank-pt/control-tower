"""Test setup: a real PostgreSQL database `ct_test`, migrated and seeded once.

Each test runs inside an outer transaction that is rolled back at the end, so
tests do not see each other's data. The API's sessions join that transaction
through savepoints.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DB = "ct_test"
DEPLOYERS = ["deploy-staging@ci.iam.gserviceaccount.com", "deploy-prod@ci.iam.gserviceaccount.com"]
os.environ.update(
    {
        "CT_ENV": "test",
        "CT_DEV_AUTH": "true",
        "CT_TRAFFIC_VERIFY": "trust",  # tests do not call Cloud Run
        "CT_DATABASE_URL": f"postgresql+psycopg://ct_app:ct_app_local@localhost:5432/{DB}",
        "CT_MIGRATION_DATABASE_URL": (
            f"postgresql+psycopg://ct_owner:ct_owner_local@localhost:5432/{DB}"
        ),
        "CT_BOOTSTRAP_ADMINS": '["admin@demo.local"]',
        "CT_UPLOAD_DIR": str(ROOT / ".pytest_cache" / "uploads"),
        "CT_FRONTEND_DIST": str(ROOT / "no-frontend-in-tests"),
        "CT_MACHINE_ALLOWLIST": json.dumps(
            {
                "commit-checks": ["build@ci.iam.gserviceaccount.com"],
                "builds": ["build@ci.iam.gserviceaccount.com"],
                "gate:staging": ["deploy-staging@ci.iam.gserviceaccount.com"],
                "gate:production": ["deploy-prod@ci.iam.gserviceaccount.com"],
                "deployments": DEPLOYERS,
                "releases": DEPLOYERS,
                "traffic": ["deploy-prod@ci.iam.gserviceaccount.com"],
                "evals": ["ct-eval@ci.iam.gserviceaccount.com"],
                "sanity": ["ct-sanity@ci.iam.gserviceaccount.com"],
                "terraform": ["ct-iac@ci.iam.gserviceaccount.com"],
            }
        ),
    }
)

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

ADMIN_URL = os.environ.get("CT_TEST_ADMIN_URL", "postgresql+psycopg://localhost:5432/postgres")


def _recreate_database() -> None:
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)"))
        c.execute(text(f"CREATE DATABASE {DB} OWNER ct_owner"))
    admin.dispose()


@pytest.fixture(scope="session")
def migrated_db():
    _recreate_database()
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    from app.db.session import session_factory
    from app.seed import run

    db = session_factory()()
    run(db, demo=True)
    db.commit()
    db.close()
    return True


@pytest.fixture
def connection(migrated_db):
    from app.db.session import get_engine

    conn = get_engine().connect()
    outer = conn.begin()
    yield conn
    outer.rollback()
    conn.close()


@pytest.fixture
def db(connection):
    session = Session(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    )
    yield session
    session.close()


@pytest.fixture
def client(connection):
    from fastapi.testclient import TestClient

    from app.db.session import get_db
    from app.main import app

    def _get_db():
        session = Session(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
