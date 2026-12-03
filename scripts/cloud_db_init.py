"""Database setup for a cloud deployment (Cloud Run job, Cloud SQL Postgres).

Idempotent. Does what scripts/db_bootstrap.sh + `make migrate seed` do locally:
  1. As the instance admin (`postgres`): create the login roles ct_owner
     (owns the schema, runs migrations) and ct_app (the app; owns nothing),
     both plain roles, NOT members of cloudsqlsuperuser; create the database
     owned by ct_owner; revoke CREATE on schema public.
  2. As ct_owner: `alembic upgrade head` (tables, audit trigger, grants).
  3. As ct_app: seed roles, questionnaire, reference data, bootstrap admins.

Environment (from Secret Manager in the job):
  CT_ADMIN_DATABASE_URL      postgres user, database `postgres`
  CT_OWNER_PASSWORD          password for ct_owner
  CT_APP_PASSWORD            password for ct_app
  CT_MIGRATION_DATABASE_URL  ct_owner URL (used by alembic)
  CT_DATABASE_URL            ct_app URL (used by the seed and the app)
  CT_DB_NAME                 default control_tower
  CT_SEED_DEMO=1             also seed the demo people (CT_ENV=demo only)
  CT_READER_PASSWORD         optional: read-only role ct_reader (SELECT on schema
                             ct) for the BigQuery warehouse copy (EXTERNAL_QUERY)
"""

import os
import subprocess
import sys
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql


def _conninfo(url: str) -> str:
    """SQLAlchemy URL (postgresql+psycopg://...) -> libpq URI."""
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def admin_setup() -> None:
    db_name = os.environ.get("CT_DB_NAME", "control_tower")
    passwords = {
        "ct_owner": os.environ["CT_OWNER_PASSWORD"],
        "ct_app": os.environ["CT_APP_PASSWORD"],
    }
    if os.environ.get("CT_READER_PASSWORD"):
        passwords["ct_reader"] = os.environ["CT_READER_PASSWORD"]
    options = {
        "ct_owner": "LOGIN CREATEDB",
        "ct_app": "LOGIN NOCREATEDB NOCREATEROLE",
        "ct_reader": "LOGIN NOCREATEDB NOCREATEROLE",
    }
    admin_url = _conninfo(os.environ["CT_ADMIN_DATABASE_URL"])
    with psycopg.connect(admin_url, autocommit=True) as c:
        for role, pw in passwords.items():
            exists = c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            verb = "ALTER" if exists else "CREATE"
            c.execute(
                sql.SQL("{} ROLE {} WITH {} PASSWORD {}").format(
                    sql.SQL(verb), sql.Identifier(role), sql.SQL(options[role]), sql.Literal(pw)
                )
            )
            print(f"role {role}: {'created' if verb == 'CREATE' else 'updated'}")
        # Cloud SQL's postgres is not a real superuser: it must be able to SET ROLE
        # ct_owner to create a database owned by it.
        c.execute("GRANT ct_owner TO CURRENT_USER")
        if c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,)).fetchone():
            print(f"database {db_name}: exists")
        else:
            c.execute(sql.SQL("CREATE DATABASE {} OWNER ct_owner").format(sql.Identifier(db_name)))
            print(f"database {db_name}: created")
    db_url = urlunsplit(urlsplit(admin_url)._replace(path=f"/{db_name}"))
    with psycopg.connect(db_url, autocommit=True) as c:
        c.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")


def main() -> None:
    admin_setup()
    for step, cmd in (
        ("migrate", [sys.executable, "-m", "alembic", "upgrade", "head"]),
        (
            "seed",
            [sys.executable, "-m", "app.seed"]
            + (["--demo"] if os.environ.get("CT_SEED_DEMO") == "1" else []),
        ),
    ):
        print(f"--- {step}", flush=True)
        subprocess.run(cmd, check=True)
    if os.environ.get("CT_READER_PASSWORD"):
        # As the table owner: read-only access for the warehouse copy.
        with psycopg.connect(
            _conninfo(os.environ["CT_MIGRATION_DATABASE_URL"]), autocommit=True
        ) as c:
            c.execute("GRANT USAGE ON SCHEMA ct TO ct_reader")
            c.execute("GRANT SELECT ON ALL TABLES IN SCHEMA ct TO ct_reader")
        print("role ct_reader: SELECT on schema ct")
    print("database ready")


if __name__ == "__main__":
    main()
