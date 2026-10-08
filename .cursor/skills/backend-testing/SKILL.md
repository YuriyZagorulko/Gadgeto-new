---
name: backend-testing
description: Rules for backend/tests: deterministic, meaningful tests. Read before writing or fixing backend tests.
---
# Backend Testing Skill

Rules that keep `backend/tests` green, deterministic and meaningful.

**Read this before writing, moving or "fixing" any backend test.**

---

## Core rule

> The backend test suite must stay green: **0 failed, 0 errors**.
> A feature is not complete while the backend suite is red.

```bash
cd backend
TEST_DATABASE_URL='postgresql+asyncpg://gadgeto_test:gadgeto_test@localhost:5432/gadgeto_test' \
  python3 -m pytest -q
```

`conftest.py` refuses to run against a database named `gadgeto`/`live`/`main`/
`master`/`prod`/`production`. That guard is deliberate — never bypass it.

---

## Test database

`gadgeto_test` must be a **disposable** database whose tables are owned by the
`gadgeto_test` role. A normal test run must never write to the development or
production database.

On a fresh machine the role needs ownership of the database, schema, tables and
sequences, otherwise every DB test fails with
`permission denied for table <name>`:

```sql
-- run once, as a superuser
ALTER DATABASE gadgeto_test OWNER TO gadgeto_test;
REASSIGN OWNED BY <old_owner> TO gadgeto_test;
ALTER SCHEMA public OWNER TO gadgeto_test;
GRANT ALL ON ALL TABLES    IN SCHEMA public TO gadgeto_test;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO gadgeto_test;
```

The schema is built by `conftest._ensure_test_schema()` via
`main_metadata.create_all()`, **not** by Alembic. Consequences:

- `alembic_version` does not exist in the test DB.
- Migration-only columns are absent. A test that needs one must skip with an
  explicit reason naming the migration — never hide a real failure.
- When a migration adds a column the application depends on, decide
  deliberately: either add it to the test schema, or skip with a reason. Do
  not let the two schemas drift apart silently.

---

## Determinism

A test must produce the same result on any machine, in any order, twice in a row.
It must **not** depend on:

| Forbidden dependency | Use instead |
|---|---|
| Execution order | Fixtures that create everything they need |
| Developer `.env` / `DATABASE_URL` | `TEST_DATABASE_URL` (conftest forces it) |
| Rows another test left behind | Create rows in the test, delete in teardown |
| Dev-database row ids (`brand_id == 19`) | Seed rows, assert by name/identity |
| Generated or gitignored audit artifacts | Commit the fixture, or build in-test |
| Live external APIs | Mock the client, or gate the test explicitly |
| A previous test's committed writes | Clean up in `finally` |

### The async engine pool

`app.core.database` builds a **module-level** `AsyncEngine` with a real
connection pool, while `TestClient` runs each request on a **fresh event loop**.
A pooled connection from request *N* is unusable on request *N+1*:

```text
RuntimeError: Event loop is closed   ->   spurious HTTP 500
```

This looks like an application bug and is order- *and* sequence-dependent — a
test making one request can pass while the same test making three
(`GET -> PATCH -> GET`) fails. `conftest._reset_async_engine_pool` empties the
pool between tests; a test issuing several requests needs the pool dropped
between them (see `_PoolSafeClient` in `tests/test_reviews.py`).

Use the **sync pool** dispose inside that helper — it needs no event loop:

```python
engine.sync_engine.pool.dispose()
```

`AsyncEngine.dispose()` is a coroutine and would have to run on the very loop
whose connections it is closing. Do not call it from a fixture teardown.

### The psycopg2 / async visibility gap

`db_connection` runs inside one uncommitted transaction. Endpoints that read
through `get_session` (async SQLAlchemy) or `admin_cursor()` (a separate
psycopg2 connection) **cannot see those rows**.

A test exercising such an endpoint must `commit()` its seed data and then
delete it explicitly on teardown — the database is disposable, but leftovers
break the next test's unique constraints. An autouse fixture sets up *before*
the test's own fixtures and therefore tears down *first*; make the seed
fixtures depend on it, or clean up in the seed fixture itself.

`BrandResolver` and similar helpers open their own connection. They accept a
`cur=` argument — pass the fixture's cursor, or resolution will not see seeded
rows.

---

## Fixtures must match the real schema

Before writing seed SQL, read the actual column list and enum labels:

```sql
\d products
SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid
 WHERE t.typname = 'userrole';
```

Known traps in this schema:

- `userrole` and `userstatus` labels are **UPPERCASE** (`CUSTOMER`, `ACTIVE`).
- `products.currency` and `products.stock_qty` are `NOT NULL`.
- `attributes` has **no `type` column** — use `is_filterable` / `is_global`.
- `channels` has `is_enabled`, not `is_active`.
- `users`, `sessions`, `product_reviews` require `created_at`/`updated_at`.

Count placeholders and values for every `INSERT`; a mismatch raises
`INSERT has more target columns than expressions`.

Seed with **unique** values (uuid suffix) so two modules writing the same table
cannot collide, and clean up in a `finally`. Resolve shared parents **by code**,
never by a hard-coded id — another module may already have created that row.

---

## Test correctness

- Assert the **contract**, not a variable name. Grepping a source file for
  `"brand_name.strip()"` breaks on a pure refactor; assert the behaviour.
- Never assert magic ids that belong to a particular database. Seed the row and
  assert the id the seed returned.
- JSON object keys are strings. A `dict[int, int]` field serialises as
  `{"5": 1}`, so assert `data["rating_distribution"]["5"]`.
- Patch the seam actually used at call time. A function resolved through a
  registry must be patched on the registry, not on its defining module.
- If an expectation contradicts the current architecture, read the architecture
  first and decide which side is wrong. Do not rewrite the expectation to
  whatever the code happens to return.
- Follow the registry instead of a hard-coded list when suppliers or channels
  are added (`set(SYSTEM_SUPPLIERS)`, not `{"itlink", "dclink"}`).
- Check every setting a test monkeypatches against `Settings.model_fields`;
  removed settings raise `AttributeError` at patch time.

---

## Prohibited "fixes"

```python
# BAD — hides a real failure
@pytest.mark.skip
def test_now_fails(): ...

# BAD — hides a real failure
@pytest.mark.xfail(reason="flaky")

# BAD — weaker than before
assert result == expected if result else None

# BAD — a test that can never pass
def test_brand_id(): assert resolver.resolve("HP").id == 19

# BAD — writes to a shared database
def test_apply(): subprocess.run(["python3", "-m", "tools.apply_scope"])

# BAD — stubs a module the app imports indirectly
sys.modules["app.core.database"] = types.ModuleType("app.core.database")
```

### `sys.modules` stubbing

A module-level `sys.modules[...] = stub` in one test file leaks into **every
later test in the session**, producing
`ImportError: cannot import name 'x' from 'app.core.database' (unknown
location)` in unrelated files. Before stubbing, check whether the real module
imports cleanly — it usually does. If a stub is truly needed, install and
remove it around a single test.

---

## Skips

A skip is acceptable only with a real, documented reason — a platform-specific
dependency, or a feature genuinely gated off. Every skip message must name the
cause. A skip must never substitute for fixing the test, and `xfail` must never
be used to green the suite.

---

## Regression tests

Fixing a real bug? Add a focused deterministic test that fails before the fix
and passes after. Cover the class of bug, not one instance:

- schema/fixture mismatch → assert the seed matches the real column list
- order dependence → run the file twice and in a subset
- stale settings/registry → assert against the live source of truth
- event-loop leakage → make several requests in one test

---

## Cleanup

One-off audit scripts and generated reports must not become permanent test
dependencies. A test that reads a gitignored file (`audit_reports/*.json`) or a
deleted tool will fail on every other machine; commit a small fixture or build
the data inside the test. Temporary audit utilities are deleted once their
operation has been performed and verified.

---

## Workflow

```text
1. Run the focused test.
2. Run the full backend suite.
3. Classify EVERY failure/error:
     A real application bug      -> fix production code
     B outdated test             -> verify the contract, then update the test
     C broken fixture/test data  -> fix the seed to match the schema
     D test environment/config   -> fix setup; never hide with a skip
     E test order / shared state -> fix isolation and cleanup
     F obsolete test / dead contract -> delete, and note what still covers it
     G duplicate / low value     -> consolidate, with evidence
4. Fix the root cause (never a blanket skip).
5. Add regression coverage.
6. Re-run focused, then the full suite.
7. Re-run the full suite a second time, and in a different order, to prove the
   result is stable.
8. Confirm 0 failed / 0 errors and that no test wrote outside the test DB.
```

The feature is only complete at step 8.
