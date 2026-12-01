FROM python:3.14.7-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

COPY --from=ghcr.io/astral-sh/uv:0.13.0 /uv /usr/local/bin/uv

WORKDIR /app

# Dependencies first, so this layer is cached until pyproject.toml or uv.lock change.
# --locked: install exactly the versions in uv.lock (fail if it is out of date).
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

RUN useradd --create-home appuser
USER appuser

# Extra uvicorn flags, e.g. "--reload" in docker-compose.yml for development.
ENV UVICORN_ARGS=""

EXPOSE 8000

# Apply migrations, then start the API. exec makes uvicorn PID 1 so it gets
# the stop signal from Docker directly.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 $UVICORN_ARGS"]
