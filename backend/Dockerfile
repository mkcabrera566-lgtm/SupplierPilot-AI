FROM ghcr.io/astral-sh/uv:latest AS uv
FROM python:3.12-slim AS builder
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /build
COPY pyproject.toml uv.lock ./
ARG PACKAGE_INDEX_URL=https://pypi.org/simple
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv /opt/venv \
    && uv export --quiet --locked --no-emit-project --no-dev --output-file /tmp/requirements.txt \
    && UV_INDEX_URL="$PACKAGE_INDEX_URL" UV_HTTP_RETRIES=10 UV_HTTP_TIMEOUT=120 \
    uv pip install --python /opt/venv/bin/python --require-hashes -r /tmp/requirements.txt
FROM python:3.12-slim AS runtime
ENV PATH="/opt/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid 10001 --no-create-home app && mkdir -p /var/lib/supplierpilot/storage && chown -R 10001:10001 /var/lib/supplierpilot
WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY --chown=10001:10001 app ./app
COPY --chown=10001:10001 alembic ./alembic
COPY --chown=10001:10001 alembic.ini ./alembic.ini
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
