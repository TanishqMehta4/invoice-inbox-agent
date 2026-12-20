FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install dependencies first so code changes don't bust the cache.
COPY pyproject.toml ./
RUN mkdir app evals && touch app/__init__.py evals/__init__.py \
    && pip install . \
    && rm -rf app evals

COPY . .
RUN pip install --no-deps . \
    && useradd --create-home --uid 10001 appuser \
    && mkdir -p /app/.secrets /app/evals/results \
    && chown appuser /app/.secrets /app/evals/results
USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
