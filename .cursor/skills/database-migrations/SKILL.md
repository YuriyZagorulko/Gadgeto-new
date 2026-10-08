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
