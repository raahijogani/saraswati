FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Create non-root system user
RUN groupadd -r -g 10001 appuser && \
    useradd -r -u 10001 -g appuser -d /app -s /bin/false appuser

COPY pyproject.toml ./
COPY src/ ./src/

FROM base AS test

COPY tests/ ./tests/
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir ".[test]"
RUN chown -R appuser:appuser /app

USER appuser

CMD ["pytest", "-v"]

FROM base AS runtime

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir "."
RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 8000
CMD ["uvicorn", "saraswati_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
