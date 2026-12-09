# Budget Robot worker. Build: docker compose build   Run: docker compose up -d
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv

# Tesseract and ocrmypdf are for scanned PDFs (Phase 3); installed now so the image doesn't change shape later.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr ocrmypdf ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 robot
WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv PATH="/app/.venv/bin:$PATH" \
    BUDGET_ROBOT_DATA_DIR=/data PYTHONUNBUFFERED=1

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev

RUN mkdir -p /data/secrets /data/state && chown -R robot:robot /data && chmod 700 /data/secrets
USER robot
VOLUME ["/data"]

HEALTHCHECK --interval=5m --timeout=10s --start-period=10m CMD ["budget-robot", "healthcheck"]
ENTRYPOINT ["budget-robot"]
CMD ["serve"]
