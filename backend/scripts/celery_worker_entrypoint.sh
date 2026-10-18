#!/bin/sh
# Celery worker with bounded graceful shutdown for long catalog-sync tasks.
set -eu

cd /app

shutdown_hook() {
  echo "[celery-worker] shutdown signal — notifying pipeline recovery…"
  python -m app.cli pipeline-worker-shutdown || true
}

trap shutdown_hook TERM INT

CONCURRENCY="${CELERY_WORKER_CONCURRENCY:-1}"

echo "[celery-worker] starting (concurrency=${CONCURRENCY})"
exec celery -A app.tasks worker \
  --loglevel=info \
  --concurrency="${CONCURRENCY}" \
  --max-tasks-per-child=1 \
  --without-heartbeat \
  --without-gossip \
  --without-mingle
