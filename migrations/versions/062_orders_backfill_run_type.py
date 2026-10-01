"""062: ORDERS_BACKFILL sync-run type.

Adds one value to the existing ``syncruntype`` enum::

    ORDERS_BACKFILL

WHY THIS IS THE MINIMUM CHANGE
------------------------------
A historical backfill is the SAME operation as the normal order sync (fetch
marketplace pages, normalise, upsert idempotently) with one extra parameter: a
creator-date window.  Re-implementing it as a second progress table would mean a
second busy-guard, a second stale-run reconciler, a second status vocabulary and
a second admin status endpoint.

Reusing ``sync_runs`` means the backfill shows up in the SAME busy guard, the
SAME ``get_order_sync_status`` reader, the SAME stale-run reconciliation and the
SAME admin UI, distinguished only by ``run_type``.

The type is what makes them mutually exclusive per channel: a channel is busy
when it has ANY non-terminal order run of either type.

``ALTER TYPE ... ADD VALUE`` follows the exact precedent of migration 033 and
061 (which added 'ORDERS'), with the same no-op downgrade -- PostgreSQL cannot
cheaply remove an enum value.  A brand-new enum type would be the larger change.

No data is modified, and no existing run is touched.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "062_orders_backfill_run_type"
down_revision: str = "061_orders_marketplace_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A historical order import, tracked exactly like a normal order sync.
    # NOT scheduled by Celery Beat: it is a manually triggered admin operation
    # with an explicit date range (see .cline/skills/automation-pipeline).
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE syncruntype ADD VALUE IF NOT EXISTS 'ORDERS_BACKFILL'")


def downgrade() -> None:
    # No-op by design: PostgreSQL cannot remove an enum value without rewriting
    # the type, and the value is referenced by historical sync_runs rows.
    pass
