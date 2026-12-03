# Control Tower eval runner (Cloud Run job ct-eval-runner).
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv

RUN pip install --no-cache-dir "uv==0.12.12"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY eval_runner ./eval_runner

RUN useradd --system --uid 10001 job && chown -R job /app
USER job

ENV PATH="/app/.venv/bin:${PATH}"
CMD ["python", "-m", "eval_runner"]
