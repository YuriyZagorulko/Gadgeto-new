#!/bin/bash
# Fail-closed startup guard: refuse to start unless the REAL storage disk is
# mounted at /app/media (bind mount of the host directory that lives on the
# separate media disk).
#
# The marker file is created ONLY on the HOST, after verifying the actual
# mount point and filesystem UUID — see docs/PRODUCT_IMAGE_STORAGE.md
# ("Startup guard" → "Creating the marker"). This script must NEVER create
# the marker itself: an auto-created marker inside an empty directory would
# defeat the whole check (e.g. when Docker silently creates a missing bind
# source on the system disk).
#
# Enabled per container via GADGETO_MEDIA_MOUNT_GUARD=1 (production compose
# sets it only for `backend` and `celery-worker`, the two media mounters).
set -eu

MEDIA_ROOT="/app/media"
MARKER_NAME=".gadgeto_media_mounted"

guard_fail() {
    echo "[media-guard] FATAL: $*" >&2
    echo "[media-guard] refusing to start — storage disk missing or marker absent" >&2
    exit 1
}

[ -d "$MEDIA_ROOT" ] || guard_fail "$MEDIA_ROOT does not exist"

# /app/media must be an actual mount point (the bind mount of the host disk
# directory), not a plain directory of the container's ephemeral layer.
grep -q " ${MEDIA_ROOT} " /proc/self/mountinfo \
    || guard_fail "$MEDIA_ROOT is not a mount point — bind mount missing?"

MARKER="${MEDIA_ROOT}/${MARKER_NAME}"
[ -f "$MARKER" ] || guard_fail "marker ${MARKER} not found — create it on the HOST only after verifying mount point + filesystem UUID (docs/PRODUCT_IMAGE_STORAGE.md)"
[ -r "$MARKER" ] || guard_fail "marker ${MARKER} is not readable"

echo "[media-guard] OK: ${MARKER} present on mounted ${MEDIA_ROOT}"
