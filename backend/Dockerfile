FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Create non-root system user
RUN groupadd -r -g 10001 appuser && \
    useradd -r -u 10001 -g appuser -d /app -s /bin/false appuser

COPY db/pyproject.toml ./db/pyproject.toml
COPY db/src/ ./db/src/
COPY backend/pyproject.toml ./backend/pyproject.toml
COPY backend/src/ ./backend/src/

FROM base AS test

WORKDIR /app/backend

COPY backend/tests/ ./tests/
COPY db/alembic.ini /app/db/alembic.ini
COPY db/alembic /app/db/alembic
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir /app/db ".[test]"
RUN chown -R appuser:appuser /app

USER appuser

CMD ["pytest", "-v"]

FROM base AS runtime

WORKDIR /app/backend

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir /app/db .
RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 8000
CMD ["uvicorn", "saraswati_api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-access-log"]
