"""Command-line helpers for the Gadgeto backend.

Run with ``python -m app.cli <command>`` (the production image WORKDIR is
``/app``, so the ``app`` package is importable). Configuration is read from the
environment through ``app.core.config.Settings`` (loads ``DATABASE_URL`` etc.),
which means the same image serves dev and production without code changes.

Commands:
  create-admin   Create the first admin user (idempotent). Replaces the old
                 hardcoded ``scripts/seed_admin.py`` (which had a literal
                 ``host=localhost`` DSN).
  verify-head    Read-only sanity check that Alembic has a single head.
  check          Liveness probe: resolved env + DB connectivity.

Admin-boostrap env (used by create-admin / the production `bootstrap` service):
  ADMIN_EMAIL, ADMIN_PASSWORD (>= 8 chars), ADMIN_FULL_NAME, ADMIN_ROLE,
  ADMIN_STATUS  (defaults: admin@gadgeto.com.ua / System Administrator /
                 ADMIN / ACTIVE).

NOTE: these helpers are plain synchronous scripts — they run as their own
process and never touch the FastAPI event loop (no async/sync mixing).
"""

from __future__ import annotations

import argparse
import os

from app.core.config import settings
from app.core.db_connect import managed_cursor
from app.core.security import get_password_hash

# Enumerated values matching ``migrations/001_initial_schema.py``
# (userrole / userstatus enum types). They are validated before any SQL is
# sent, so an invalid ADMIN_ROLE / ADMIN_STATUS fails fast with a clear message
# instead of a cryptic PostgreSQL enum error.
SAFE_ROLES = {"ADMIN", "STAFF", "CUSTOMER"}
SAFE_STATUSES = {"ACTIVE", "INACTIVE", "PENDING", "BANNED"}


def _resolve_admin_fields() -> dict[str, str | None]:
    """Resolve first-admin fields from env, with safe defaults.

    ``ADMIN_PASSWORD`` deliberately has **no** default: a committed/well-known
    fallback would create a publicly guessable admin account. When it is unset
    the validation below fails fast (non-zero exit), so the production
    ``bootstrap`` one-shot aborts the deploy instead of shipping a weak account.
    """
    return {
        "email": os.getenv("ADMIN_EMAIL") or "admin@gadgeto.com.ua",
        "password": os.getenv("ADMIN_PASSWORD"),
        "full_name": os.getenv("ADMIN_FULL_NAME") or "System Administrator",
        "role": (os.getenv("ADMIN_ROLE") or "ADMIN").upper(),
        "status": (os.getenv("ADMIN_STATUS") or "ACTIVE").upper(),
    }


def _validate_admin_fields(fields: dict[str, str | None]) -> str | None:
    """Return an error message string, or None when the fields are valid."""
    role = fields["role"]
    if role not in SAFE_ROLES:
        return f"invalid ADMIN_ROLE={role!r} (expected one of {sorted(SAFE_ROLES)})"
    status = fields["status"]
    if status not in SAFE_STATUSES:
        return f"invalid ADMIN_STATUS={status!r} (expected one of {sorted(SAFE_STATUSES)})"
    email = fields["email"]
    if not email or "@" not in email:
        return f"invalid ADMIN_EMAIL={email!r} (must contain '@')"
    if not fields["password"]:
        return (
            "ADMIN_PASSWORD is required (set it in the environment — no default "
            "password is used)"
        )
    if len(fields["password"]) < 8:
        return "ADMIN_PASSWORD must be at least 8 characters"
    return None


def create_admin() -> int:
    """Create the first admin user (idempotent).

    Re-running is safe: an existing admin is left enabled (never demoted or
    duplicated). On any validation failure the process exits non-zero so the
    production ``bootstrap`` one-shot service fails the deploy rather than
    starting with a broken/missing admin account.
    """
    fields = _resolve_admin_fields()
    err = _validate_admin_fields(fields)
    if err:
        print(f"[create-admin] ERROR: {err}")
        return 2

    pw_hash = get_password_hash(fields["password"])

    with managed_cursor() as cur:
        cur.execute("SELECT id FROM users WHERE email = %s", (fields["email"],))
        existing = cur.fetchone()
        if existing:
            # Best-effort: make sure the existing admin is ACTIVE so the deploy
            # can proceed. `id` is the RealDictCursor row key.
            cur.execute(
                "UPDATE users SET status = 'ACTIVE' WHERE id = %s AND status <> 'ACTIVE'",
                (existing["id"],),
            )
            print(
                f"[create-admin] Admin already exists: {fields['email']} "
                f"(id={existing['id']}); ensured ACTIVE - no rows changed."
            )
            return 0

        cur.execute(
            """
            INSERT INTO users
                (email, password_hash, full_name, role, status,
                 email_verified_at, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, NOW(), NOW(), NOW())
            RETURNING id
            """,
            (
                fields["email"],
                pw_hash,
                fields["full_name"],
                fields["role"],
                fields["status"],
            ),
        )
        row = cur.fetchone()
        print(
            f"[create-admin] Created admin {fields['email']} "
            f"(id={row['id']}, role={fields['role']})."
        )
        print(
            "[create-admin] SECURITY: replace ADMIN_PASSWORD with a real, strong "
            "value in your secret manager before exposing the admin panel."
        )
        return 0


def _db_ok() -> bool:
    with managed_cursor() as cur:
        cur.execute("SELECT 1")
        return cur.fetchone() is not None


def check() -> int:
    """Liveness probe: show resolved env + attempt a DB round-trip."""
    has_url = bool(settings.DATABASE_URL)
    print(
        f"[check] ENVIRONMENT={settings.ENVIRONMENT} "
        f"DATABASE_URL configured={'yes' if has_url else 'no'}"
    )
    if not has_url:
        print("[check] ERROR: DATABASE_URL is not set")
        return 2
    try:
        ok = _db_ok()
    except Exception as exc:  # noqa: BLE001 - liveness probe needs a broad catch
        print(f"[check] DB connection FAILED: {exc}")
        return 2
    print(f"[check] DB connection: {'OK' if ok else 'FAILED'}")
    return 0 if ok else 2


def _find_alembic_ini() -> str | None:
    """Walk up from this file to locate migrations/alembic.ini (container/host)."""
    cur = os.path.dirname(os.path.abspath(__file__))
    for _ in range(5):
        candidate = os.path.join(cur, "migrations", "alembic.ini")
        if os.path.exists(candidate):
            return candidate
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def _release_token_from_env(explicit: str | None) -> str:
    if explicit:
        return explicit
    for key in ("DEPLOY_RELEASE_TOKEN", "COOLIFY_RESOURCE_UUID", "SOURCE_COMMIT"):
        val = os.getenv(key)
        if val:
            return val[:64]
    return "local-dev"


def release_gate_arm(token: str | None = None, reason: str | None = None) -> int:
    from app.deploy.coordination import arm_release, new_release_token

    tok = _release_token_from_env(token) or new_release_token()
    ok, msg = arm_release(tok, reason or "release armed")
    print(f"[release-gate] arm token={tok[:8]}… → {msg}")
    return 0 if ok else 2


def release_gate_wait_for_idle(timeout_sec: int | None = None) -> int:
    from app.core.config import settings
    from app.deploy.coordination import get_deploy_state, wait_for_protected_pipeline_idle

    timeout = int(timeout_sec or settings.DEPLOY_GATE_WAIT_TIMEOUT_SEC)
    poll = int(settings.DEPLOY_GATE_POLL_INTERVAL_SEC)
    print(f"[release-gate] waiting up to {timeout}s for idle pipeline…")
    ok, msg = wait_for_protected_pipeline_idle(timeout, poll)
    if ok:
        print("[release-gate] pipeline idle")
        return 0
    state = get_deploy_state()
    print(
        f"[release-gate] ERROR: {msg} (deployment phase={state.get('phase')})",
    )
    return 2


def release_gate_enter_migrate(token: str | None = None) -> int:
    from app.core.config import settings
    from app.deploy.coordination import enter_migrating, wait_for_protected_pipeline_idle

    tok = _release_token_from_env(token)
    timeout = int(settings.DEPLOY_GATE_WAIT_TIMEOUT_SEC)
    poll = int(settings.DEPLOY_GATE_POLL_INTERVAL_SEC)
    print(f"[release-gate] waiting up to {timeout}s before enter-migrate…")
    ok, wait_msg = wait_for_protected_pipeline_idle(timeout, poll)
    if not ok:
        print(f"[release-gate] ERROR: {wait_msg}")
        return 2
    ok, msg = enter_migrating(tok)
    print(f"[release-gate] enter-migrate → {msg}")
    return 0 if ok else 2


def release_gate_abort(reason: str) -> int:
    from app.deploy.coordination import abort_release

    abort_release(reason)
    print(f"[release-gate] aborted → idle ({reason})")
    return 0


def release_gate_complete() -> int:
    from app.deploy.coordination import complete_release

    complete_release()
    print("[release-gate] release complete → idle")
    return 0


def release_gate_fail(reason: str) -> int:
    from app.deploy.coordination import fail_release

    fail_release(reason)
    print(f"[release-gate] marked failed: {reason}")
    return 2


def release_gate_reset() -> int:
    from app.deploy.coordination import reset_failed_to_idle

    ok, msg = reset_failed_to_idle("cli reset")
    print(f"[release-gate] reset → {msg}")
    return 0 if ok else 2


def pipeline_worker_shutdown() -> int:
    from app.deploy.recovery import on_worker_shutdown

    result = on_worker_shutdown()
    print(f"[pipeline-worker-shutdown] {result}")
    return 0


def verify_head() -> int:
    """Read-only: confirm Alembic has exactly one head (no branching)."""
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory
    except ImportError:
        print("[verify-head] alembic is not installed in this image")
        return 2

    ini = _find_alembic_ini()
    if not ini:
        print("[verify-head] ERROR: migrations/alembic.ini not found")
        return 2

    cfg = Config(ini)
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    if not heads:
        print("[verify-head] no Alembic versions registered (fresh DB?) - OK if expected")
        return 0
    if len(heads) > 1:
        print(f"[verify-head] ERROR: multiple Alembic heads = {heads}")
        return 2
    print(f"[verify-head] OK: single Alembic head = {heads[0]}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="Gadgeto backend CLI helpers (admin bootstrap, migration sanity, health).",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("create-admin", help="Create the first admin user (idempotent).")
    sub.add_parser("verify-head", help="Read-only: confirm Alembic has a single head.")
    sub.add_parser("check", help="Liveness: env + database connectivity.")

    rg = sub.add_parser("release-gate", help="Deployment release gate commands.")
    rg_sub = rg.add_subparsers(dest="rg_command")
    arm_p = rg_sub.add_parser("arm", help="Arm release (block new pipelines).")
    arm_p.add_argument("--token", default=None)
    arm_p.add_argument("--reason", default=None)
    wait_p = rg_sub.add_parser(
        "wait-for-idle",
        help="Wait for protected pipeline idle (Coolify pre-deploy hook).",
    )
    wait_p.add_argument("--timeout", type=int, default=None)
    mig_p = rg_sub.add_parser("enter-migrate", help="Enter migrating phase.")
    mig_p.add_argument("--token", default=None)
    rg_sub.add_parser("complete", help="Return deployment control to idle.")
    fail_p = rg_sub.add_parser("fail", help="Mark deployment gate failed.")
    fail_p.add_argument("--reason", required=True)
    abort_p = rg_sub.add_parser(
        "abort",
        help="Return gate to idle after non-fatal deploy abort (retry-safe).",
    )
    abort_p.add_argument("--reason", required=True)
    rg_sub.add_parser("reset", help="Reset failed deployment gate to idle.")
    sub.add_parser(
        "pipeline-worker-shutdown",
        help="Mark in-flight pipeline interrupted on worker SIGTERM.",
    )
    from app.commands import migrate_product_images as mpi
    from app.commands import cleanup_orphan_media as com

    mpi.add_cli_subparser(sub)
    com.add_cli_subparser(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "create-admin":
        return create_admin()
    if args.command == "verify-head":
        return verify_head()
    if args.command == "check":
        return check()
    if args.command == "release-gate":
        rc = getattr(args, "rg_command", None)
        if rc == "arm":
            return release_gate_arm(args.token, args.reason)
        if rc == "wait-for-idle":
            return release_gate_wait_for_idle(args.timeout)
        if rc == "enter-migrate":
            return release_gate_enter_migrate(args.token)
        if rc == "complete":
            return release_gate_complete()
        if rc == "fail":
            return release_gate_fail(args.reason)
        if rc == "abort":
            return release_gate_abort(args.reason)
        if rc == "reset":
            return release_gate_reset()
        print("[release-gate] ERROR: missing subcommand (arm|wait-for-idle|…)")
        return 2
    if args.command == "pipeline-worker-shutdown":
        return pipeline_worker_shutdown()
    if args.command == "migrate-product-images":
        from app.commands import migrate_product_images as mpi

        return mpi.run_cli(args)
    if args.command == "cleanup-orphan-media":
        from app.commands import cleanup_orphan_media as com

        return com.run_cli(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
