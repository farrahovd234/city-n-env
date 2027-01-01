# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:0.12.14 AS uv
FROM python:3.12-slim-bookworm AS runtime

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

FROM runtime AS dependencies

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

FROM dependencies AS gigachat-dependencies

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --extra gigachat

FROM runtime AS gigachat

COPY --from=gigachat-dependencies /opt/venv /opt/venv
USER 10001:10001
EXPOSE 8090
CMD ["gpt2giga"]

FROM runtime AS game

WORKDIR /app/backend
COPY --from=dependencies /opt/venv /opt/venv
COPY backend/consequences_model ./consequences_model
COPY backend/economy ./economy
COPY backend/scenarios ./scenarios
COPY backend/negotiation_game ./negotiation_game
COPY backend/web_backend ./web_backend
COPY backend/assets ./assets

COPY frontend /app/frontend

USER 10001:10001
RUN test -r /app/backend/web_backend/migrations/001_accounts_and_games.sql \
    && test -r /app/frontend/auth.html \
    && test -r /app/frontend/auth.js \
    && test -r /app/frontend/auth.css
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "web_backend.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
