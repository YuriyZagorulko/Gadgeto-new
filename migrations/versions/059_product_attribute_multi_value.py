"""059: allow several values for one product/attribute.

Problem
-------
``product_attributes`` carries ``UNIQUE (product_id, attribute_id)``, so a
product can hold exactly ONE value per internal attribute.  That is too strict
for the real catalog: a single product legitimately maps several DISTINCT
supplier parameters onto the SAME internal attribute.

Verified live case (YUGCONTRACT, Samsung Galaxy S25 SM-S931B, product 128342):

    yug 43005 "Роздільна здатність" = "200 Мп + 10 Мп + 50 Мп"  (main+ultra+telephoto)
    yug 43008 "Роздільна здатність" = "10 Мп"                   (auxiliary camera)

Both parameters map to internal attribute 714 "Роздільна здатність камери, Мп",
so the import aborted on ``uq_product_attribute``.  Collapsing to the first
value or dropping the attribute would both be lossy, and the two values are
semantically distinct, not duplicates.

Change
------
Relax the constraint to value-granular uniqueness:

    UNIQUE (product_id, attribute_id)                        -- before
    UNIQUE (product_id, attribute_id, attribute_value_id)    -- after

Identity becomes "this product has this attribute with this value", which is
the model's real meaning: several values per attribute, no duplicate of the
same value.

NULL handling
-------------
``attribute_value_id`` is nullable, and a plain UNIQUE treats NULLs as distinct,
so rows with a NULL value id would no longer be deduplicated.  Two partial
indexes are therefore used (the project's established idiom, see migration 058)
so NULL is covered too and PostgreSQL 15+ is not required:

    UNIQUE (product_id, attribute_id, attribute_value_id) WHERE attribute_value_id IS NOT NULL
    UNIQUE (product_id, attribute_id)                         WHERE attribute_value_id IS NULL

Backward compatibility
----------------------
* Every existing row keeps its identity: all 297,737 rows have a non-NULL
  ``attribute_value_id`` and are unique per (product, attribute, value).
* Single-value attributes are unaffected: they simply have one value row.
* No importer, API or reader requires a single row per attribute.  The readers
  (``channels/validation.py``, ``api/v1/catalog_new.py``,
  ``api/admin/product_editor.py``) already iterate attribute rows generically,
  and the shared ``ImportRunner._upsert_attributes`` deletes then re-inserts per
  product, so all five suppliers keep the same representation.
* No product, attribute, value, mapping or channel data is modified.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text

revision: str = "059_product_attribute_multi_value"
down_revision: str = "058_supplier_scoped_attribute_mappings"

UPGRADE_STATEMENTS = (
    # A value-id based identity is a superset of the old one only if no product
    # already stores the same value twice; refuse instead of silently deleting.
    """
    DO $$
    DECLARE bad int;
    BEGIN
        SELECT count(*) INTO bad FROM (
            SELECT product_id, attribute_id, attribute_value_id
              FROM product_attributes
             GROUP BY 1,2,3 HAVING count(*) > 1) d;
        IF bad > 0 THEN
            RAISE EXCEPTION
              '059 upgrade refused: % (product, attribute, value) triples are duplicated',
              bad;
        END IF;
    END $$;
    """,
    "ALTER TABLE product_attributes DROP CONSTRAINT IF EXISTS uq_product_attribute",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_pa_product_attr_value "
    "ON product_attributes (product_id, attribute_id, attribute_value_id) "
    "WHERE attribute_value_id IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_pa_product_attr_text "
    "ON product_attributes (product_id, attribute_id) "
    "WHERE attribute_value_id IS NULL",
)

DOWNGRADE_STATEMENTS = (
    # The old constraint cannot represent two values for one attribute, so
    # refuse rather than destroy rows.
    """
    DO $$
    DECLARE bad int;
    BEGIN
        SELECT count(*) INTO bad FROM (
            SELECT product_id, attribute_id
              FROM product_attributes
             GROUP BY 1,2 HAVING count(*) > 1) d;
        IF bad > 0 THEN
            RAISE EXCEPTION
              '059 downgrade refused: % (product, attribute) pairs hold several values and the old UNIQUE constraint cannot represent them',
              bad;
        END IF;
    END $$;
    """,
    "DROP INDEX IF EXISTS uq_pa_product_attr_value",
    "DROP INDEX IF EXISTS uq_pa_product_attr_text",
    "ALTER TABLE product_attributes ADD CONSTRAINT uq_product_attribute "
    "UNIQUE (product_id, attribute_id)",
)


def upgrade() -> None:
    """One op.execute() per statement: asyncpg refuses multi-command
    prepared statements. All of it still runs inside Alembic's single
    migration transaction, so any failure rolls the whole thing back."""
    for statement in UPGRADE_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE_STATEMENTS:
        op.execute(statement)
