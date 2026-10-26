---
name: database-migrations
description: Alembic migration workflow and schema change conventions for this project.
---
# Database Migrations Skill

## Overview

Database schema changes are managed through Alembic. Migrations are located in
`migrations/versions/`. The Alembic configuration (the `alembic` CLI must always
be pointed at it) is `migrations/alembic.ini`.

> Correction to the previously written overview: the config is
> `migrations/alembic.ini` (not `backend/Alembic.ini`). The migrate service in
> `docker-compose.production.yml` invokes
> `alembic -c migrations/alembic.ini upgrade head`.

**Safety constraint**: Creating a migration file and executing it are separate
operations. Executing migrations always requires explicit approval (see
`01-safety.md`). The migration-graph checks below are inspection/validation
steps only — they do **not** themselves authorize production migration
execution.

## Migration Files

- Location: `migrations/versions/`
- Naming convention: `NNN_descriptive_name.py`
- Alembic config / CLI entry point: `migrations/alembic.ini`

**Never hard-code the current Alembic head in this skill.** The canonical
current head is discovered dynamically with:

```bash
alembic heads
```

Expected in a healthy repository: **exactly ONE head**.

## Historical Migrations — Immutable

Once a migration exists, treat it as immutable. Do not modify:

- SQL in `upgrade()` / `downgrade()`;
- revision identifiers;
- dependencies;
- behavior.

Prefer a **new migration** for new schema changes.

**Exception (explicit user approval only):** A data migration that **failed
before applying** on production (DB still at `down_revision`) may receive a
**targeted precondition fix** when the intended DML is unchanged and the fix
replaces brittle audit snapshots with correct invariant checks. This includes
**helper modules** imported by a revision (e.g. `migrations/prom/apply_*.py`)
when the revision file itself is unchanged but runtime SQL referenced schema
objects not yet created at that point in the graph. Never edit a revision
already stamped on production without a documented recovery plan.

### Project-specific historical notes

- **Migrations 007–011**: Preserve them; do not modify unless explicitly instructed.
- **Migration 018** (`018_category_mapping_fixes`): Already applied. Known offline
  SQL-generation limitation caused by `op.execute(...).scalar()`. Do not modify
  unless explicitly instructed.
- Do **not** hard-code the database revision (it is runtime state). Determine it
  with `alembic current`.

### Never delete or rewrite migration history

The agent MUST NOT resolve multiple heads by any of the following:

- deleting migration files;
- changing `down_revision` arbitrarily;
- changing revision IDs;
- rewriting migrations that may already be applied;
- changing `alembic_version` manually;
- stamping migrations merely to bypass errors;
- removing one branch without understanding its schema changes.

The preferred solution is always a **new migration** or an explicit **merge
migration** (see §Merge Migrations).

## Migration Graph / Multiple Heads Safety

Alembic migrations form a **directed revision graph**, not merely a sequential
list. Multiple branches can coexist, and each branch tip is a "head" until the
branches are joined.

The normal production state MUST be:

```text
one migration graph
        ↓
one canonical head
```

**Multiple Alembic heads are a production/deployment blocker** unless they are
being deliberately resolved. `alembic upgrade head` refuses to run when `head`
is ambiguous, so a repository with multiple heads is **not** deployment-ready.

Before creating a new migration, always inspect the graph with these mandatory
commands:

```bash
alembic heads
alembic branches
alembic history --verbose
```

> Before creating a new migration, verify that the repository has exactly one
> Alembic head. If `alembic heads` returns more than one head, **STOP** — do not
> create another migration on top of an arbitrarily selected head. First
> understand and resolve the existing topology (see §Merge Migrations).

### Reporting requirement when multiple heads are present

The agent MUST NOT claim the migration system is production-ready when more than
one head exists. It must report, for **every** head:

- the revision ID;
- the migration filename;
- where the branch originates (`down_revision` / branchpoint);
- the schema changes that branch contains;
- whether the branch is already applied to the current database
  (`alembic current`);
- whether the branches can be safely merged (no overlapping/duplicate schema
  changes across branches).

## Workflow Before Creating a Migration

Inspect, in order:

1. `alembic current` — the current Alembic revision of the target database.
2. `alembic heads` — the canonical head(s) of the repository. **Expected:
   exactly ONE head**. If more than one head exists, STOP (see
   §Migration Graph / Multiple Heads Safety). Do not create a new migration
   until the topology is resolved.
3. `alembic branches` — confirm there are no open diverging branches.
4. `alembic history --verbose` — the full revision graph, including branchpoints
   and merge bases.
5. `alembic_version` in the database — the revision actually stamped on the
   target DB.
6. The actual database schema (compare with the models).
7. Relevant SQLAlchemy models in `backend/app/models/`.
8. Existing migrations affecting the same tables.

Never assume Alembic history and the actual schema are identical. Never assume
the latest migration filename is the correct `down_revision` — inspect the
actual graph first. Concurrent AI-agent development can easily produce
`A → B → C` with a sibling `D` branching from `B` without the author realizing
that `C` and `D` are separate heads.

## Creating a New Migration

```bash
cd backend
alembic revision --autogenerate -m "description"
```

**Always review autogenerated migrations before executing them.**

When reviewing autogenerate output:

- inspect the entire migration;
- verify all `CREATE/ALTER/DROP` statements;
- remove unrelated changes;
- verify indexes, constraints, foreign keys, nullable/default behavior, and
  enum changes.

New migrations must be chained from the **single canonical head** (verified via
`alembic heads` above), never from an arbitrary branch tip.

## Merge Migrations

A merge migration may be created **only** when multiple legitimate, concurrent
migration branches exist and each is understood. Join them with:

```bash
alembic merge <head1> <head2> <head3> -m "merge migration heads"
```

The resulting revision may intentionally be a no-op if its only purpose is to
join migration topology:

```python
def upgrade():
    pass


def downgrade():
    pass
```

**Never create a merge migration merely to hide an unknown migration problem.**
Before creating a merge migration, verify that:

- every referenced head is legitimate;
- all migration files exist;
- no migration is missing;
- schema changes are not duplicated across branches;
- all branches are understood;
- existing databases are accounted for;
- a clean database can traverse the entire graph;
- the resulting graph has exactly one head.

After creating the merge migration, verify:

```bash
alembic heads
```

returns exactly one head.

## Schema Consistency Checks

- All migrations should be idempotent.
- `alembic upgrade head` from an empty DB must work cleanly. This MUST be
  re-verified after any graph change (see §Clean Database Verification).

### If an old migration appears to require modification

STOP and ask. Report:

1. migration involved;
2. why it appears necessary;
3. whether it is already applied;
4. whether its schema changes already exist in the database;
5. safer alternatives (e.g., a new migration).

## Clean Database Verification

After creating or changing migrations — especially any graph or merge change —
verify that a brand-new database can traverse the entire graph:

```bash
alembic heads
alembic upgrade head
alembic current
```

Expected:

- exactly one head;
- `upgrade head` succeeds;
- `current` == the canonical head.

This is mandatory after: merge migrations; resolving multiple heads;
rebasing/merging branches containing migrations; major migration changes; and
before any production deploy.

## Existing Database Verification

A clean (empty) database is necessary but not sufficient. For an existing
database, verify **both** history and schema:

```bash
alembic current
alembic heads
```

Then compare the database's stamped revision against the repository graph.

- Do **not** assume that a database having the correct schema means its Alembic
  history is correct.
- Do **not** assume that Alembic history being correct means the actual schema
  is correct.
- Both must be verified.

## Schema order, helpers, and cross-revision dependencies

Alembic `down_revision` order alone does **not** prove a migration is safe.
A revision can be graph-correct while its SQL (or imported helpers) references
tables, columns, indexes, constraints, enums, or views that appear only in
**later** revisions.

**Reference incident:** `086_prom_category_remediation` called
`migrations/prom/apply_086.py`, whose `_external_exists()` filtered on
`taxonomy_kind` before `087_prom_external_category_kind` added that column —
production upgrade failed with `UndefinedColumnError`.

### G. Order and dependency verification (mandatory before create/change)

Before creating or modifying any migration, the agent MUST:

1. Read adjacent revisions and their `revision` / `down_revision` chain.
2. Run graph inspection: `alembic heads`, `alembic branches`,
   `alembic history --verbose` — confirm a single head, no cycles, no
   unintended branchpoints.
3. Build a **schema timeline**: for every object touched, record the **first**
   revision that creates or alters it (DDL in `upgrade()`, raw SQL, or helpers).
4. Audit **all** code paths: `upgrade()` / `downgrade()`, `op.*`, raw SQL,
   SQLAlchemy `sa.text()`, ORM usage, and **imported helpers** under
   `migrations/` (not only `migrations/versions/*.py`).
5. Confirm each object exists **before** the first read/write that depends on
   it at runtime when traversing the graph from base to that revision.
6. Confirm the migration does **not** depend on schema state introduced only
   in its descendants (child revisions).
7. Account for `COALESCE`, defaults, nullable columns, conditional branches,
   and databases that may already have manual or partial schema drift.

Searching `down_revision` is necessary but **insufficient** — always trace
actual operations and execution order.

When copying helper logic between waves (e.g. `apply_086` → `apply_090`),
re-validate schema assumptions for the **target** revision’s position in the
graph; do not copy SQL filters for columns that do not exist yet.

### H. Compatibility with existing databases

For schema-affecting or data migrations, analyze **all** supported paths:

1. **Clean DB:** `alembic upgrade head` from empty / baseline through head.
2. **Incremental:** upgrade from the relevant `down_revision` (e.g. production
   stuck one revision behind after a failed deploy).
3. **Idempotent reuse:** if an object might already exist (manual fix, partial
   deploy, restored snapshot), ensure DDL/DML does not fail or duplicate
   constraints without a documented guard.
4. **History vs schema:** local DB revision, production revision, and actual
   `information_schema` may disagree — determine why before changing migrations.

Never mask migration failures by:

- manual `alembic_version` updates;
- stamping without verified schema;
- creating columns/tables outside Alembic to “unblock” deploy;
- skipping revisions.

### I. Completion checklist (before declaring migration work done)

The agent MUST complete or explicitly disclaim each item:

1. Verified `revision` / `down_revision` and full Alembic graph.
2. Verified exactly one canonical head (unless actively merging branches).
3. Clean-path upgrade on an **isolated** test database (not production).
4. Upgrade from the previous relevant revision(s), especially when fixing a
   failed production revision.
5. Confirmed every referenced schema object exists at the moment of use.
6. Inspected resulting schema and data impact (no unintended loss or duplicate
   mappings).
7. Ran regression tests tied to the change; reported pass/fail counts honestly.
8. Ran `downgrade` when the project provides it and it is safe for this change.
9. Listed checks that could **not** be run (permissions, missing disposable DB,
   no production snapshot) and remaining risks.

If any mandatory check fails, do **not** call the migration production-ready.

Use project tools when present (e.g. migration topology scripts in CI). Extend
them minimally if they would have caught the defect (grep helpers for column
names vs DDL timeline).

### J. Change discipline

- Prefer **minimal** diffs; fix helpers in place when the revision failed before
  apply and DML intent is unchanged.
- Do not rewrite published revision IDs or `down_revision` without install-base
  analysis; do not add a new revision when a targeted helper fix suffices.
- Do not remove safeguards or weaken tests only to pass CI.
- No production `alembic upgrade`, deploy, commit, or push without explicit user
  approval.

## Execution Safety

Before executing an approved migration, report:

- filename;
- revision;
- down revision;
- exact schema changes;
- expected database impact.

After execution, verify:

- Alembic revision matches expected;
- affected schema matches expected;
- application starts and responds;
- relevant tests pass.

## Distinction Between Creating and Executing Migrations

| Operation | Description |
|-----------|-------------|
| A. Editing an existing migration | Modifying a historical migration file |
| B. Creating a new migration | Writing a new revision file |
| C. Executing a migration | Running `alembic upgrade` |
| D. Stamping Alembic history | Setting revision without running migrations |
| E. Manually modifying the database | Direct SQL changes outside Alembic |

Never execute an autogenerated migration without reviewing it.

## Production data, preconditions, and concurrency (mandatory)

These rules apply to **every** new or modified migration, especially data
migrations (DML, embedded IDs, remediation scripts).

### A. Production data differs from local data

- Never assume production row counts, IDs, or membership match a dev database.
- Catalog data changes continuously: **supplier imports** and **marketplace
  synchronization** can modify categories, products, mappings, and attributes
  while a deploy or migration is prepared.
- A count or snapshot taken at authoring time is **not** a permanent invariant
  unless the business logic truly requires that exact total.

### B. Preconditions must validate real invariants

- Do **not** use exact `COUNT(*)` on categories/products as a hard gate unless
  the migration must touch **every** row in that set.
- Prefer checks on:
  - specific records the migration moves or updates (by primary key);
  - required **mappings** (`external_category_id`, channel_id, etc.);
  - **uniqueness** and **relationships** (single `product_categories` link for
    listed moves);
  - absence of **target slugs/categories** before `INSERT`;
  - scope of `UPDATE` / `DELETE` (row counts affected, samples on failure).
- Do not remove safeguards without replacing them with checks that match the
  actual DML.
- **Reference:** production incident on `063_marketplace_mapping_remediation`
  (exact category product count vs live catalog sync).

### C. Concurrent processes during deploy

- Identify writers: Celery catalog sync, supplier imports, admin imports,
  marketplace exports.
- If concurrent writes can invalidate assumptions between `SELECT` and `UPDATE`:
  - use a **deployment gate** / maintenance window (see `docs/DEPLOYMENT.md`);
  - or design idempotent, row-key-scoped DML;
  - or use appropriate transaction isolation — do not assume a long-running
    migration holds locks over unrelated catalog activity unless explicitly
    designed to.
- Document in the migration docstring when a deploy **must** wait for idle
  pipelines.

### D. Transactions and recovery

- Alembic runs each revision in a transaction; failure rolls back that
  revision’s statements — but **external side effects** (files, APIs) do not.
- Understand partial failure: a failed deploy may leave DB at `down_revision`
  while app containers are down — **never `alembic stamp`** without verified
  schema state.
- Downgrade guards that refuse data loss (e.g. overlong `VARCHAR`) are
  **intentional** — keep them.
- Before retry: `alembic current`, compare to expected, review logs.

### E. Testing data migrations

Before requesting production execution:

1. Test against a disposable DB at **`down_revision`** (snapshot or test DB).
2. Include variations:
   - extra unrelated products/attributes (must not fail if DML unaffected);
   - missing required rows (must fail safely);
   - duplicate mappings / ambiguous targets (must fail);
   - re-run / idempotency where applicable.
3. Prefer **full `upgrade` (and downgrade when relevant)** on fixtures — unit
   tests of helper functions alone are not sufficient proof.
4. Never use production as a test database.
5. List unverified assumptions and required **staging** checks in the task report.

### F. Required agent workflow (create or modify migrations)

1. Inspect: `git status`, migration graph (`alembic heads`, `history`), adjacent
   revisions, models, domain skills, concurrent writers.
2. Complete **§G** (order/helpers) and **§H** (compatibility paths) for the
   affected revision range.
3. Identify exact rows and invariants the migration changes.
4. Search for brittle exact counts and environment-specific assumptions.
5. Assess concurrency, transaction boundaries, failure/retry safety.
6. Add regression tests for realistic data variation (including helper-module
   invariants when schema order matters).
7. Complete **§I** completion checklist; run tests; report results honestly.
8. Document staging/deploy prerequisites (gates, backups, idle workers).
9. **Explicit user approval** before: production `alembic upgrade`, production
   data changes, deploy, commit, or push.

## Deployment / CI Migration Gate

Before declaring the repository ready for Coolify/production deployment, the
migration checks MUST include:

```bash
alembic heads
alembic branches
alembic history --verbose
```

The deployment is **NOT** ready if:

- `alembic heads` reports more than one head; or
- `alembic upgrade head` fails on a clean, production-equivalent database.

### Recommended CI guard

Add an automated migration-topology check to CI, e.g.
`scripts/check_migrations.py` (if such infrastructure does not yet exist,
document this as a recommended guard rather than a hard requirement). It should
fail when:

- Alembic cannot load the migration graph; **or**
- multiple heads exist unexpectedly; **or**
- migration history is invalid.

This check does **not** execute migrations against production data — it only
validates that creating and executing migrations (which still require explicit
approval) would be safe to attempt.
