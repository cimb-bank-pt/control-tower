# Control Tower: one container (FastAPI serves the built React app).
# Built with Cloud Build (no Docker on the dev machine):
#   gcloud builds submit --tag <registry>/control-tower:<tag> .
FROM node:22-slim AS ui
WORKDIR /ui
RUN corepack enable && corepack prepare pnpm@12.8.1 --activate
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv PORT=8080 CT_ENV=prod CT_FRONTEND_DIST=/app/frontend/dist
RUN pip install --no-cache-dir "uv==0.12.12"
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
COPY seed ./seed
COPY scripts ./scripts
RUN uv sync --frozen --no-dev
COPY --from=ui /ui/dist ./frontend/dist
RUN useradd --system --uid 10001 appuser && chown -R appuser /app
USER appuser
ENV PATH="/app/.venv/bin:${PATH}"
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
