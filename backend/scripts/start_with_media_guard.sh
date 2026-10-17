#!/bin/bash
# Container ENTRYPOINT wrapper (wired in backend/Dockerfile).
#
# Startup order:  media-disk guard  ->  original /entrypoint.sh  ->  command.
# The guard runs BEFORE the current entrypoint/command, so a container without
# the mounted disk dies before uvicorn/Celery start and before any image write.
#
# Everything below ends in `exec`, so PID 1, signal delivery (SIGTERM), grace-
# ful shutdown and the worker's own stop handling are exactly as before.
#
# The guard is opt-in: only services that mount the media disk set
# GADGETO_MEDIA_MOUNT_GUARD=1 (production compose: backend + celery-worker).
# All other services built from this image run unchanged.
set -eu

if [ "${GADGETO_MEDIA_MOUNT_GUARD:-0}" = "1" ]; then
    /app/scripts/media_mount_guard.sh
fi

exec /entrypoint.sh "$@"
