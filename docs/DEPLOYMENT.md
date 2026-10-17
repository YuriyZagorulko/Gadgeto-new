# Deployment — Docker & Coolify

## Container topology (implemented)

Production runs on Coolify (one host; separate Coolify projects for staging and
production). `docker-compose.production.yml` is the source of truth for the
service layout; Coolify imports this compose file directly.

```
Coolify host (192.168.1.107)
├── gadgeto-db            PostgreSQL 16   (internal, volume postgres_data)
├── gadgeto-redis         Redis           (internal, volume redis_data)
├── gadgeto-migrate       one-shot alembic (internal, restart: "no")
├── gadgeto-bootstrap     one-shot admin create (internal, restart: "no")
├── gadgeto-backend       FastAPI / uvicorn (internal, /health)
├── gadgeto-celery-worker Celery worker   (internal, depends on migrate)
├── gadgeto-celery-beat   Celery beat     (internal, depends on migrate)
├── gadgeto-frontend      Next.js storefront (public, via Caddy)
└── gadgeto-admin         Next.js admin    (public, /admin via Caddy)
```

- Frontend / Admin call the backend through **same-origin relative URLs**
  (`/api/...`). The Next.js server rewrites `/api/*` → `${BACKEND_INTERNAL_URL}/api/v1/*`
  and `/media/*` → `${BACKEND_INTERNAL_URL}/media/*`, where `BACKEND_INTERNAL_URL`
  is the Docker service name (`http://backend:8000`) and is resolved on the
  server side — so it never reaches the browser and no CORS round-trip is
  needed for the storefront.
- `NEXT_PUBLIC_API_URL` is the **public origin the browser uses** (inlined into
  the client bundle at build time). It must be a real, publicly reachable origin
  (`https://gadgeto.com.ua` / `https://admin.gadgeto.com.ua`) — **never** a
  docker-internal hostname such as `http://backend:8000`, which the browser
  cannot resolve.
- Backend + Celery share ONE image (`backend/Dockerfile`); workers use
  `celery -A app.tasks ...` (see `docker-compose.production.yml`).
- `NEXT_PUBLIC_*` vars are inlined into the Next.js client bundle at build time,
  so they are passed as **build args** in the compose file (Coolify "Build
  Args"), not env-only. Both Next.js services receive `NEXT_PUBLIC_API_URL`,
  `NEXT_PUBLIC_SITE_URL` (frontend), `NEXT_PUBLIC_GTM_ID` (frontend) and
  `NEXT_PUBLIC_STORE_URL` (admin) as build args.
- Caddy (Coolify's reverse proxy) terminates TLS for `gadgeto.com.ua` and
  `admin.gadgeto.com.ua`; app containers need no TLS logic.

## Release process (ordered, fail-fast)

```
db ──► release-gate (arm) ──► migrate ──► bootstrap ──► backend ──► frontend / admin
                              (alembic + gate)              ──► celery-worker / celery-beat
```

1. `db` must be `service_healthy` before anything else starts.
2. **`release-gate`** one-shot arms the PostgreSQL `deployment_control` row
   (`release_pending`) so **new** catalog-sync pipelines cannot start during
   the release window.
3. `migrate` runs `release-gate enter-migrate` → `alembic upgrade head` →
   `release-gate complete` (or `fail` on error). It depends on
   `release-gate: service_completed_successfully`.
4. `migrate` is the single source of truth for schema drift — API/worker
   images do NOT run alembic on boot.
5. `bootstrap` (`python -m app.cli create-admin`) depends on
   `migrate: condition: service_completed_successfully`, so an admin exists
   before the API accepts its first request.
6. `backend` / `celery-*` depend on `migrate` completing; `frontend` / `admin`
   depend on `backend`.
7. Image tags = git SHA; Coolify redeploys the groups above atomically.

### Long-running catalog sync (multi-hour pipelines)

Automatic catalog sync is a **single protected pipeline**: supplier imports
(Celery chord) → marketplace exports (chord). State is durable in PostgreSQL
(`catalog_sync_runs`, `import_jobs`); Redis is broker + lock only.

**Coolify pre-deployment command (required for multi-hour jobs):** run while the
*old* stack is still up, *before* Compose recreates containers:

```bash
docker compose -f docker-compose.production.yml run --rm release-gate \
  python -m app.cli release-gate wait-for-idle --timeout 21600
```

(or the equivalent `python -m app.cli release-gate wait-for-idle` on the host
with `DATABASE_URL` pointing at production). Exit code **0** = safe to deploy;
**2** = pipeline still active (Coolify should abort/retry the release).

In-compose `release-gate arm` alone **does not** wait for an active worker —
Docker may stop `celery-worker` before `migrate`. The pre-hook is what prevents
silent interruption.

| Control | Purpose |
|---|---|
| `deployment_control.phase` | `idle` / `release_pending` / `migrating` / `failed` |
| Partial unique index on `catalog_sync_runs` | At most one `RUNNING` pipeline |
| `GET /admin/deployment/status` | Operator visibility |
| Worker SIGTERM → `pipeline-worker-shutdown` | Marks run `INTERRUPTED` (recoverable), releases lock |
| `CELERY_VISIBILITY_TIMEOUT` (default 12h) | Redis message visibility ≥ max task length |
| Worker `stop_grace_period` 960s | Bounded drain; not a substitute for pre-hook wait |

**Migration compatibility policy:** apply backward-compatible DDL while old
images could still run; use expand-and-contract for breaking changes. Never
drop/rename columns still read by the previous release until workers are idle.
Contract migrations only after a successful idle gate + deploy.

**Staging verification:** `docs/staging/DEPLOYMENT_DURING_PIPELINE.md`.

## ⚠️ KNOWN BLOCKER — clean-database migration chain is broken

`alembic upgrade head` on an **empty** database **FAILS** (verified 2026-09-19 on a
disposable PostgreSQL 16):

```text
Running upgrade 002_categories_attributes -> 003_products
asyncpg.exceptions.UndefinedTableError: relation "brands" does not exist
```

`migrations/versions/003_products.py:104` declares
`ForeignKeyConstraint(['brand_id'], ['brands.id'])`, but the `brands` table is only
created later, in `005_orders_payments.py:24`. On a fresh database the FK is emitted
before the referenced table exists, so the chain aborts at `003`.

Consequences for deployment:

- **Upgrading an existing database works.** Verified: a restored dev/prod-equivalent
  copy (3 multi-stamped `alembic_version` rows) upgraded cleanly to
  `051_merge_heads` (exit 0, `alembic_version` → single row, 17 036 products intact).
- **Creating a brand-new database from migrations does NOT work.** Never rely on
  `alembic upgrade head` to provision an empty production database until this is fixed.
- The fix requires a **new corrective migration** (e.g. create `brands` before the
  `products.brand_id` FK / make the FK deferred) — historical migrations are immutable
  and must not be rewritten. This is **out of scope** for the deployment-hardening
  change and is tracked as a separate task.

## Migration safety

- Alembic has **one head**. `migrations/versions/051_merge_heads.py` merges the
  three previous heads (`033_channel_export`, `050_supplier_snapshot_overrides`,
  `028_product_reviews_moderation`) into a single canonical head. Verify with
  `alembic heads` — **never hard-code the head** (see
  `docs/MIGRATION_VERIFICATION.md` §1).
- A `pg_dump -Fc` backup is mandatory before every migration.
- **Docker Compose semantics (verified):** `migrate` is a one-shot
  (`restart: "no"`) and `backend`/`celery-*`/`bootstrap` declare
  `depends_on: migrate: condition: service_completed_successfully`, so a
  non-zero `migrate` exit prevents the API/workers from starting at all.
- **Coolify semantics (NOT verified from the repository):** confirm in the
  Coolify UI that a non-zero exit of the one-shot `migrate` service actually
  aborts the whole deployment. Do not assume it.
- `051` is a pure DAG merge (no DDL/data) — safe to apply or downgrade.

## Required production environment (Coolify)

Secrets are **never** committed and the compose file deliberately has **no
fallback** for them — an unset value fails the deploy fast instead of silently
starting with a public/weak value.

| Variable | Provided by | Failure mode if unset |
|---|---|---|
| `SECRET_KEY` | Coolify secret (`openssl rand -base64 36`) | `backend`/`migrate`/`bootstrap`/`celery-*` exit on startup: `ENVIRONMENT=production` + the built-in `change-me-in-production` default is rejected by `app/core/config.py`. |
| `POSTGRES_PASSWORD` | Coolify secret (`openssl rand -base64 32`) | PostgreSQL refuses to initialise (`${POSTGRES_PASSWORD}` has no default). |
| `ADMIN_PASSWORD` | Coolify secret | `bootstrap` (`app.cli create-admin`) exits non-zero → deploy fails fast. |
| `POSTGRES_USER` / `POSTGRES_DB` | Coolify (defaults `gadgeto`/`gadgeto`) | — |
| `CORS_ORIGINS` | Coolify (default `["https://gadgeto.com.ua","https://admin.gadgeto.com.ua"]`) | Comma-separated or JSON-array forms are both accepted; never `*`. |
| `NEXT_PUBLIC_API_URL` | Coolify build arg for `frontend`/`admin` | See above — must be a **public** origin. |
| `NEXT_PUBLIC_SITE_URL` | Coolify build arg (frontend) | canonical/OG/sitemap URLs. |
| `BACKEND_INTERNAL_URL` | compose default `http://backend:8000` | server-side rewrite target. |

## First deployment (temporary domain)

1. Deploy with a **Coolify-generated temporary domain** (or a staging hostname).
   Add that origin to `CORS_ORIGINS` while testing.
2. **Do not** point `gadgeto.com.ua` at the new stack yet — legacy WordPress
   must stay serving until smoke tests pass (see `docs/DEPLOYMENT.md`
   §Backups & recovery for the DNS fallback plan).
3. `NEXT_PUBLIC_API_URL` is baked in at **build time**: changing the domain
   requires a **rebuild**, not just an env change.
4. Before the first production migration, verify the existing production DB
   state (see `docs/MIGRATION_VERIFICATION.md` §1):
   `SELECT * FROM alembic_version;` — expect exactly one row at or below the
   canonical head. If there are multiple rows / an unknown revision, **STOP**
   (`alembic stamp`/`upgrade` are not the answer until the state is reconciled).

## Merchant feed

The Google Merchant Center feed is served at:

```text
https://<public site URL>/static/exports/google-merchant.xml
```

It is generated by the `google` export channel and reuses the existing static
exports mechanism (no separate `/feeds` prefix). See **`docs/CHANNELS.md`** for
the full contract: product selection, price behaviour, availability, identifier
policy, admin usage and Google Product Taxonomy import.

Deployment requirements:

1. Apply migration `057_google_merchant_channel` (seeds the channel, disabled).
2. `CATALOG_SYNC_PUBLIC_BASE_URL` (or `FRONTEND_URL`) must be the **public**
   origin. The feed refuses to publish `localhost` / container-host links.
3. Enable the channel in admin → «Автоматизація».
4. Point the Merchant Center scheduled-fetch source at the feed URL above.
   Until the feed is generated and verified, do not point a fetch source at it.

## Coolify specifics

- One Coolify **project** per environment (Staging / Production).
- Each compose service maps to a Coolify service of the same name.
- "Build Args" for Frontend/Admin must include the `NEXT_PUBLIC_*` values
  (they are inlined into the client bundle).
- Environment variables live in Coolify **"Environment Variables"** per service,
  not in the repo. Never commit real secrets (verify with `gitleaks`/pre-commit).
- Persistent volumes: `postgres_data`, `redis_data`,
  `beat_schedule_data` (Celery Beat schedule file only — not application code).
  Product images use the host bind mount
  `/media/yuri/5320da06-3690-40f7-9731-205db7e129d1/gadgeto_media` →
  `/app/media` on **backend** + **celery-worker**; the `media_data` named
  volume is declared but unused — keep it until the transition is confirmed.
- **Media-disk startup guard**: `backend` and `celery-worker` exit *before* the
  app starts (crash loop with `[media-guard] FATAL …`) unless the bind-mounted
  directory carries `.gadgeto_media_mounted`. Create it on the server only
  after verifying mount point + filesystem UUID — see
  `docs/PRODUCT_IMAGE_STORAGE.md` §Startup guard — **before** deploying this
  change (healthchecks / Pre-deployment Commands do not replace it).
- Optional: `DEPLOY_RELEASE_TOKEN`, `CELERY_WORKER_CONCURRENCY`,
  `CELERY_VISIBILITY_TIMEOUT`, `CELERY_WORKER_SHUTDOWN_TIMEOUT`,
  `DEPLOY_GATE_WAIT_TIMEOUT_SEC`.
- The production domain (`gadgeto.com.ua`) is **not** pointed at the new stack
  until cut-over is explicitly approved (keeps the legacy WordPress fallback).

## Backups & recovery

- **DB**: `pg_dump -Fc` nightly → `backups/` (rotate 14 days); also **before
  every migration**.
- **Media** (host bind mount `/media/yuri/5320da06-3690-40f7-9731-205db7e129d1/gadgeto_media`):
  rsync/tar before major changes (legacy `media_data` volume no longer mounted).
- **Recovery**: restore the latest dump into a fresh `db` container, run
  `alembic upgrade head`, smoke-test `/health` + admin login, update
  `url_aliases` if needed.
- **Legacy rollback**: WordPress stays untouched; DNS flips back in minutes.

## Environment once running

- `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, media paths (see
  `docs/ENVIRONMENT.md`).
- **First admin** is created automatically by the `bootstrap` one-shot service
  using `ADMIN_EMAIL` / `ADMIN_PASSWORD` / `ADMIN_FULL_NAME` / `ADMIN_ROLE` /
  `ADMIN_STATUS` (see `.env.example`). Rotate `ADMIN_PASSWORD` after first login.
