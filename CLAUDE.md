# Control Tower — notes for coding agents

- Source of truth: the design doc (see README). Table and enum names follow
  Appendix 8 exactly; do not rename them.
- Checks: `make check` (ruff, format, bandit, tsc, pytest, UI build). Tests need
  local PostgreSQL 16 with roles from `scripts/db_bootstrap.sh`.
- Business rules live in `app/domain/` as pure functions. Change the rule there
  and add a unit test; services only gather facts and apply results.
- Every write must name an actor (`set_actor`) or the audit trigger refuses it.
  Never give the app role rights on `ct.audit_log`.
- Schema changes: new Alembic revision; attach the audit trigger to every new
  table (`AUDITED_TABLES` pattern in 0001) and run `alembic check`.
- Write endpoints call `db.commit()` themselves; `get_db` only rolls back.
- Dev sign-in headers work only with `CT_DEV_AUTH=true` and `CT_ENV` local/test.
- UI follows the devx doctrine: no radius, no shadows, one accent blue, mono
  eyebrows. Theme in `frontend/src/theme.ts`.
