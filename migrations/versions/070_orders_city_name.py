"""070: Add city_name snapshot to orders.

Nova Poshta settlement Ref (``orders.city_ref``) is saved at checkout, but the
human-readable city name collected from the storefront was accepted in the
request and then discarded by the INSERT. Without the name, the admin order
details page can only show a raw Nova Poshta UUID as the city label.

Adds a nullable ``city_name`` column to ``orders`` and populates it at checkout
time. The column is nullable so existing/legacy orders keep working unchanged
(no backfill, no bulk data rewrite). The admin API reads the column via ``SELECT
*`` and falls back gracefully when it is NULL.

Prepared only — NOT applied to any database by this change. Execute
``alembic upgrade head`` on the target database (staging/production) after
review and approval, before deploying the code that depends on this column.
"""

from alembic import op

revision = "070_orders_city_name"
down_revision = "069_drop_product_variations"
branch_labels = None
depends_on = None


# ``ADD COLUMN IF NOT EXISTS`` keeps the migration idempotent: the development
# database already received the column through runtime DDL, and a plain
# ``ADD COLUMN`` would abort with "column already exists" there. Same pattern
# as 055_erc_category_hierarchy.
UPGRADE_SQL = """
ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS city_name VARCHAR(255);
"""

DOWNGRADE_SQL = """
ALTER TABLE orders
    DROP COLUMN IF EXISTS city_name;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
