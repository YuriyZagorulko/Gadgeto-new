# Deployment safety — implementation plan (internal)

## Problem

Coolify redeploys stop containers (~10s grace), run `migrate`, then start new workers. Long catalog-sync pipelines (supplier chord → export chord) can run 4–8+ hours on a single Celery worker (`--concurrency=1` in production compose; chord fans out one task per supplier/channel).

## Invariants

1. **At most one** full catalog-sync pipeline in `RUNNING` (DB partial unique index + Redis lock + deploy phase gate).
2. **Deploy phases** (`deployment_control`) coordinate releases; pipeline starts only when phase is `idle`.
3. **Marketplace export** starts only via `after_supplier_imports` after all supplier tasks succeed (unchanged).
4. **Durable progress** lives in PostgreSQL (`catalog_sync_runs`, `import_jobs`); Redis is broker/lock only.
5. **Interrupted ≠ successful**; recovery is explicit (`INTERRUPTED` / operator resume), not silent Celery redelivery.
6. **Migrations** remain one-shot before new app containers; deploy phase blocks new pipelines during migrate.

## Lifecycle

### Normal operation

Beat → `catalog_sync_scheduled` → `_start_catalog_sync` (checks deploy phase + DB claim + Redis lock) → chord imports → `after_supplier_imports` → chord exports → `after_channel_exports`.

### Release (two-step; both required for multi-hour jobs)

1. **Coolify pre-deployment command** (host, old stack still running):  
   `python -m app.cli release-gate wait-for-idle --timeout …`  
   Blocks until no protected `RUNNING` pipeline (and related import jobs quiescent).

2. **Compose `release-gate` one-shot** (arms gate before migrate):  
   `release-gate arm` → sets `release_pending`, rejects new pipelines.

3. **`migrate`**: `release-gate enter-migrate` → alembic → `release-gate complete`.

4. **Worker SIGTERM**: entrypoint trap → `pipeline-worker-shutdown` marks in-flight work `INTERRUPTED` if not finished (bounded grace; not sole protection).

### Coolify limit

In-compose `wait-for-idle` **cannot** run while the old worker is already stopped. Pre-deploy hook is **mandatory** for multi-hour pipelines; compose-only arming prevents the race of *new* pipelines starting during migrate.

## Celery / Redis

- `visibility_timeout` ≥ max expected task duration (configurable, default 12h).
- `task_reject_on_worker_lost=True` + idempotent job claims → no silent duplicate full imports.
- Beat schedule file on dedicated volume path (not `/app`).
