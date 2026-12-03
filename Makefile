# Control Tower — local workflow. Needs: uv, pnpm, PostgreSQL 16 (brew install postgresql@16).
export PATH := /opt/homebrew/opt/postgresql@16/bin:$(PATH)

.PHONY: setup db-bootstrap migrate seed seed-demo demo dev run test lint build check reset-db

setup:            ## install Python and frontend dependencies
	uv sync --group dev
	pnpm -C frontend install

db-bootstrap:     ## create local roles ct_owner / ct_app and database control_tower
	bash scripts/db_bootstrap.sh

migrate:          ## apply migrations as ct_owner
	uv run alembic upgrade head

seed:             ## roles, questionnaire, reference data, bootstrap admins
	uv run python -m app.seed

seed-demo:        ## seed + local demo users and dev settings
	uv run python -m app.seed --demo

demo:             ## create demo tickets through the API (server must be running)
	uv run python scripts/seed_demo.py

dev:              ## FastAPI :8000 + Vite :5173
	bash scripts/dev.sh

run: build        ## serve the built app from FastAPI on :8000
	uv run uvicorn app.main:app --port 8000

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run bandit -q -r app -ll
	pnpm -C frontend typecheck

build:
	pnpm -C frontend build

check: lint test build   ## everything a CI run would do

reset-db:         ## drop and recreate the local database (local only)
	psql -d postgres -c "DROP DATABASE IF EXISTS control_tower WITH (FORCE)"
	$(MAKE) db-bootstrap migrate seed-demo
