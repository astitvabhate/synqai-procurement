FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000

WORKDIR /srv

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY migrations ./migrations
COPY scripts ./scripts
COPY fixtures ./fixtures

RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000

# Migrations are a separate step (python -m app.migrate), not run on boot,
# so a crash-looping release never retries DDL against the database.
CMD ["sh", "-c", "uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT} --no-access-log"]
