"""Static configuration tests for media storage mounts and env vars.

These verify the compose-level configuration only — no Docker daemon, no
containers, no server access. Guards:

- production `backend` + `celery-worker` mount the SAME host directory at the
  same container path `/app/media` (byte-exact host path — a typo would make
  Docker create a different, empty directory at deploy time);
- the legacy named volume `media_data` is no longer mounted but stays declared;
- `PRODUCT_IMAGES_STORAGE_PATH` / `MEDIA_DIR` defaults and the removed
  `PRODUCT_IMAGES_STORAGE_MODE` (per-supplier mode in the admin cabinet);
- the media-disk startup guard: enabled for exactly `backend` + `celery-worker`,
  runs BEFORE the original entrypoint, fails closed on a missing mount point or
  marker, and never creates the marker itself (the marker is host-only).

See docs/PRODUCT_IMAGE_STORAGE.md.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PROD_COMPOSE = REPO_ROOT / "docker-compose.production.yml"
DEV_COMPOSE = REPO_ROOT / "docker-compose.yml"

# Exact host directory on the production server (task-agreed value).
PROD_MEDIA_HOST_DIR = "/media/yuri/5320da06-3690-40f7-9731-205db7e129d1/gadgeto_media"
CONTAINER_MEDIA_DIR = "/app/media"
IMAGE_SERVICES = ("backend", "celery-worker")
LEGACY_VOLUME = "media_data"


def _load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and "services" in data, f"unparsable: {path}"
    return data


def _service_volumes(compose: dict, service: str) -> list[str]:
    return [str(v) for v in (compose["services"][service].get("volumes") or [])]


def _service_env(compose: dict, service: str) -> dict[str, str]:
    raw = compose["services"][service].get("environment") or {}
    if isinstance(raw, dict):
        return {str(k): "" if v is None else str(v) for k, v in raw.items()}
    env: dict[str, str] = {}
    for item in raw:
        key, sep, value = str(item).partition("=")
        assert sep, f"malformed env entry {item!r} in {service}"
        env[key] = value
    return env


def test_prod_image_services_share_identical_bind_mount() -> None:
    compose = _load(PROD_COMPOSE)
    expected = f"{PROD_MEDIA_HOST_DIR}:{CONTAINER_MEDIA_DIR}"
    media_sets = []
    for service in IMAGE_SERVICES:
        vols = _service_volumes(compose, service)
        assert expected in vols, f"{service} must mount {expected}, got {vols}"
        media_sets.append([v for v in vols if v.endswith(f":{CONTAINER_MEDIA_DIR}")])
        # Other required volumes preserved (shared export feeds).
        assert f"exports_data:{CONTAINER_MEDIA_DIR.rsplit('/', 1)[0] + '/static'}" in vols \
            or "exports_data:/app/static" in vols, f"{service} lost exports_data"
    assert media_sets[0] == media_sets[1], "backend and worker must see the same media source"


def test_only_image_services_mount_media() -> None:
    compose = _load(PROD_COMPOSE)
    mounters = {
        name
        for name in compose["services"]
        for vol in _service_volumes(compose, name)
        if vol.rsplit(":", 1)[-1] == CONTAINER_MEDIA_DIR
    }
    assert mounters == set(IMAGE_SERVICES), f"unexpected media mounters: {mounters}"
    # No service mounts the legacy named volume anymore…
    for name in compose["services"]:
        assert not any(
            vol.split(":", 1)[0] == LEGACY_VOLUME
            for vol in _service_volumes(compose, name)
        ), f"{name} still mounts {LEGACY_VOLUME}"


def test_legacy_named_volume_still_declared() -> None:
    compose = _load(PROD_COMPOSE)
    assert LEGACY_VOLUME in (compose.get("volumes") or {}), (
        "media_data declaration must be kept until the transition is confirmed"
    )


def test_prod_storage_env_vars() -> None:
    compose = _load(PROD_COMPOSE)
    for service in IMAGE_SERVICES:
        env = _service_env(compose, service)
        assert env.get("MEDIA_DIR") == CONTAINER_MEDIA_DIR
        match = re.fullmatch(
            r"\$\{PRODUCT_IMAGES_STORAGE_PATH:-([^}]+)\}",
            env.get("PRODUCT_IMAGES_STORAGE_PATH", ""),
        )
        assert match, f"{service}: unexpected PRODUCT_IMAGES_STORAGE_PATH"
        assert match.group(1) == CONTAINER_MEDIA_DIR
        assert "PRODUCT_IMAGES_STORAGE_MODE" not in env
    # Removed env must not reappear anywhere (production nor development).
    for path in (PROD_COMPOSE, DEV_COMPOSE):
        assert "PRODUCT_IMAGES_STORAGE_MODE" not in path.read_text(encoding="utf-8")


def test_prod_host_path_is_exact_and_absolute() -> None:
    # Byte-exact expectation — guards against typos that would make Docker
    # create a different, empty host directory at `docker compose up`.
    assert PROD_MEDIA_HOST_DIR == "/media/yuri/5320da06-3690-40f7-9731-205db7e129d1/gadgeto_media"
    assert PROD_MEDIA_HOST_DIR.startswith("/")
    assert not PROD_MEDIA_HOST_DIR.endswith("/")
    assert "//" not in PROD_MEDIA_HOST_DIR
    raw = PROD_COMPOSE.read_text(encoding="utf-8")
    # Every mention of the directory in the file must be the exact path
    # (bare path or full "<path>:/app/media" mount spec).
    allowed = {PROD_MEDIA_HOST_DIR, f"{PROD_MEDIA_HOST_DIR}:{CONTAINER_MEDIA_DIR}"}
    for token in re.findall(r"[^\s\"',]+gadgeto_media[^\s\"',]*", raw):
        token = token.rstrip("#").rstrip(",")
        assert token in allowed, f"stale/typo host-path variant in compose: {token!r}"
    assert raw.count(f"{PROD_MEDIA_HOST_DIR}:{CONTAINER_MEDIA_DIR}") == 2


def test_dev_compose_media_bind_untouched() -> None:
    compose = _load(DEV_COMPOSE)
    for service in IMAGE_SERVICES:
        vols = _service_volumes(compose, service)
        assert f"./data/media:{CONTAINER_MEDIA_DIR}" in vols
    dev_raw = DEV_COMPOSE.read_text(encoding="utf-8")
    assert PROD_MEDIA_HOST_DIR not in dev_raw, "dev must never reference the prod host path"


# ── Media-disk startup guard ─────────────────────────────────────────────────

GUARD_FLAG = "GADGETO_MEDIA_MOUNT_GUARD"
MARKER_NAME = ".gadgeto_media_mounted"
MEDIA_DISK_UUID = "5320da06-3690-40f7-9731-205db7e129d1"
DOCKERFILE = REPO_ROOT / "backend" / "Dockerfile"
GUARD_SCRIPT = REPO_ROOT / "backend" / "scripts" / "media_mount_guard.sh"
WRAPPER_SCRIPT = REPO_ROOT / "backend" / "scripts" / "start_with_media_guard.sh"
WORKER_ENTRYPOINT = REPO_ROOT / "backend" / "scripts" / "celery_worker_entrypoint.sh"
STORAGE_DOC = REPO_ROOT / "docs" / "PRODUCT_IMAGE_STORAGE.md"
DEPLOY_DOC = REPO_ROOT / "docs" / "DEPLOYMENT.md"


def test_guard_enabled_for_exactly_the_media_mounters() -> None:
    compose = _load(PROD_COMPOSE)
    mounters = {
        name
        for name in compose["services"]
        for vol in _service_volumes(compose, name)
        if vol.rsplit(":", 1)[-1] == CONTAINER_MEDIA_DIR
    }
    flagged = {
        name
        for name in compose["services"]
        if _service_env(compose, name).get(GUARD_FLAG) == "1"
    }
    assert flagged == mounters == set(IMAGE_SERVICES), (
        f"guard flag must cover exactly the media mounters: flagged={flagged}, mounters={mounters}"
    )
    for service in IMAGE_SERVICES:
        assert _service_env(compose, service).get(GUARD_FLAG) == "1"
    # The guard must stay OFF in dev (no marker there) and must not leak into
    # .env.example where a stale copy could silently disable intent.
    dev_raw = DEV_COMPOSE.read_text(encoding="utf-8")
    assert GUARD_FLAG not in dev_raw, "dev has no marker — the guard must stay off there"
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert f"{GUARD_FLAG}=" not in env_example


def test_guard_runs_before_original_entrypoint_and_execs_through() -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    # The wrapper is the container ENTRYPOINT and runs before /entrypoint.sh.
    assert 'ENTRYPOINT ["/app/scripts/start_with_media_guard.sh"]' in dockerfile
    assert "COPY backend/scripts/ ./scripts/" in dockerfile, (
        "guard scripts must be copied into the image via backend/scripts/"
    )
    chmod_block = dockerfile[dockerfile.index("RUN chmod +x"): dockerfile.index("RUN printf")]
    assert "/app/scripts/media_mount_guard.sh" in chmod_block
    assert "/app/scripts/start_with_media_guard.sh" in chmod_block
    wrapper = WRAPPER_SCRIPT.read_text(encoding="utf-8")
    guard_pos = wrapper.index("/app/scripts/media_mount_guard.sh")
    exec_pos = wrapper.index('exec /entrypoint.sh "$@"')
    assert guard_pos < exec_pos, "guard must run BEFORE the original entrypoint"
    assert wrapper.strip().endswith('exec /entrypoint.sh "$@"'), (
        "wrapper must exec into the original entrypoint (PID 1 / signal semantics)"
    )
    # The original generated entrypoint still execs its command (plain quotes
    # in the printf format — no backslash escaping inside the single-quoted
    # shell string).
    assert 'exec "$@"' in dockerfile
    # Worker chain preserved: compose command still points to the worker
    # entrypoint (wrapper → /entrypoint.sh → worker script → exec celery).
    compose = _load(PROD_COMPOSE)
    worker_cmd = compose["services"]["celery-worker"].get("command")
    assert worker_cmd == ["/bin/sh", "/app/scripts/celery_worker_entrypoint.sh"]
    assert "exec celery" in WORKER_ENTRYPOINT.read_text(encoding="utf-8")


def test_guard_checks_marker_without_ever_creating_it() -> None:
    guard = GUARD_SCRIPT.read_text(encoding="utf-8")
    # Fixed container-side checks.
    assert f'MEDIA_ROOT="{CONTAINER_MEDIA_DIR}"' in guard
    assert f'MARKER_NAME="{MARKER_NAME}"' in guard
    # Real mount point verified via the kernel view, not just a directory check.
    assert "/proc/self/mountinfo" in guard
    assert "mount point" in guard
    # The guard must fail (never bootstrap) when the marker is missing — there
    # must be no way to create it from inside the container.
    assert not re.search(r"\btouch\b", guard), "guard must never create the marker"
    assert not re.search(r"\bmkdir\b", guard)
    assert "exit 1" in guard
    # The disk UUID stays host-side (docs only) — it must not live in the image,
    # otherwise baking it in could be used to fake a disk check.
    for path in (GUARD_SCRIPT, WRAPPER_SCRIPT, DOCKERFILE):
        assert MEDIA_DISK_UUID not in path.read_text(encoding="utf-8"), (
            f"{path} must not embed the media disk UUID"
        )


def test_marker_exists_nowhere_in_the_repo() -> None:
    # The marker may only ever be created on the production host disk.
    assert not (REPO_ROOT / MARKER_NAME).exists()
    for base in (REPO_ROOT / "backend", REPO_ROOT / "docs", REPO_ROOT / "scripts"):
        for path in base.rglob(MARKER_NAME):
            raise AssertionError(f"marker file must not be committed: {path}")


def test_docs_document_safe_marker_creation_and_guard() -> None:
    doc = STORAGE_DOC.read_text(encoding="utf-8")
    dep = DEPLOY_DOC.read_text(encoding="utf-8")
    # Marker name is consistent between guard script and documentation.
    assert MARKER_NAME in doc and MARKER_NAME in dep
    assert MEDIA_DISK_UUID in doc
    # Procedure: verify mount point + filesystem UUID BEFORE creating the marker.
    touch_pos = doc.index(f'touch "$MEDIA/{MARKER_NAME}"')
    assert doc.index("findmnt -T") < touch_pos, "mount-point check must precede touch"
    assert doc.index("findmnt -no UUID") < touch_pos, "UUID check must precede touch"
    # Explicit rules: never create from inside a container; healthcheck /
    # Pre-deployment Command are not a substitute for the guard.
    assert "docker exec" in doc
    assert GUARD_FLAG in doc
    assert "A healthcheck or a Pre-deployment Command is **not** enough" in doc
    # Deployment doc points at the same prerequisite before deploy.
    assert "§Startup guard" in dep