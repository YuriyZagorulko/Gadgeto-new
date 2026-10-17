FROM python:3.11-slim

WORKDIR /app

# Install system dependencies including Chromium for Playwright
RUN apt-get update && apt-get install -y \
    gcc \
    postgresql-client \
    curl \
    chromium \
    chromium-driver \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && \
    python -m playwright install chromium 2>/dev/null; exit 0

# Copy application code
COPY backend/app/ ./app/
COPY backend/scripts/ ./scripts/
COPY migrations/ ./migrations/
COPY backend/pyproject.toml .
RUN chmod +x /app/scripts/celery_worker_entrypoint.sh \
    /app/scripts/media_mount_guard.sh \
    /app/scripts/start_with_media_guard.sh

# Entrypoint: exec the container command (e.g. `celery -A app.tasks worker -B`
# in docker-compose) or fall back to the FastAPI (uvicorn) API server.
# Migrations are NOT run here — in production they run as a dedicated one-shot
# `migrate` service (see docker-compose.production.yml) that depends on a
# healthy PostgreSQL.
RUN printf '#!/bin/bash\ncd /app\nif [ "$#" -gt 0 ]; then\n  echo "Starting: $*"\n  exec "$@"\nfi\necho "Starting Gadgeto backend..."\nuvicorn app.main:app --host 0.0.0.0 --port 8000\n' > /entrypoint.sh && chmod +x /entrypoint.sh

# Startup wrapper: when a service sets GADGETO_MEDIA_MOUNT_GUARD=1 (production
# `backend` + `celery-worker`), it verifies the media disk bind mount + the
# host-created marker BEFORE /entrypoint.sh — and fails closed otherwise.
# The wrapper `exec`s into /entrypoint.sh, so PID 1 / signals are unchanged.
ENTRYPOINT ["/app/scripts/start_with_media_guard.sh"]
EXPOSE 8000
