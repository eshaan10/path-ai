# Backend image: FastAPI + tree-sitter + pgvector client.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

# git is a runtime dependency: ingestion shells out to `git clone`.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git build-essential \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY backend/ ./backend/
COPY alembic.ini ./
COPY scripts/ ./scripts/

EXPOSE 8000

# Migrations run at boot so a fresh database is usable without a manual step.
CMD sh -c "alembic upgrade head && uvicorn backend.api.main:app --host 0.0.0.0 --port ${PORT:-8000}"
