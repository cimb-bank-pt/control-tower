#!/usr/bin/env bash
# Run FastAPI (:8000, auto-reload) and Vite (:5173, proxies /api) together.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="/opt/homebrew/opt/postgresql@16/bin:$PATH"
trap 'kill 0' EXIT
uv run uvicorn app.main:app --reload --port 8000 &
pnpm -C frontend dev &
wait
