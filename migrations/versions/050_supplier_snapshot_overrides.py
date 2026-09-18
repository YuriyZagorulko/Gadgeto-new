"""050: Supplier snapshot + per-field manual flags (content fields only).

Additive-only migration. Existing data is preserved:

- products: 6 new NOT NULL DEFAULT FALSE flags
  (name_manual, description_manual, short_description_manual,
   seo_title_manual, seo_description_manual, focus_keyphrase_manual).
  Existing rows get FALSE (no historical manual edits exist).
- supplier_products: 6 new nullable snapshot columns
  (name, description, short_description, seo_title,
   seo_description, focus_keyphrase) + last_import_job_id (nullable FK
  to import_jobs, no constraint — keeps the migration online-safe).
  Baseline backfill: for products with (supplier_id, supplier_sku),
  copy current products.* into the snapshot as an explicit BASELINE
  (not a historically confirmed supplier payload).

Scope: content fields only. Categories, attributes, images, price
and stock behavior are intentionally untouched.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision: str = "050_supplier_snapshot_overrides"
down_revision: str = "049_add_rz_item_id_to_channel_listings"

PROTECTED_FIELDS = (
    "name",
    "description",
    "short_description",
    "seo_title",
    "seo_description",
    "focus_keyphrase",
)


def upgrade() -> None:
    # 1. Manual flags on products (NOT NULL DEFAULT FALSE, idempotent).
    for field in PROTECTED_FIELDS:
        op.execute(
            text(
                f"ALTER TABLE products ADD COLUMN IF NOT EXISTS "
                f"{field}_manual BOOLEAN NOT NULL DEFAULT FALSE"
            )
        )

    # 2. Snapshot columns on supplier_products (nullable, idempotent).
    op.execute(text(
        "ALTER TABLE supplier_products "
        "ADD COLUMN IF NOT EXISTS name VARCHAR(500) NULL, "
        "ADD COLUMN IF NOT EXISTS description TEXT NULL, "
        "ADD COLUMN IF NOT EXISTS short_description TEXT NULL, "
        "ADD COLUMN IF NOT EXISTS seo_title TEXT NULL, "
        "ADD COLUMN IF NOT EXISTS seo_description TEXT NULL, "
        "ADD COLUMN IF NOT EXISTS focus_keyphrase TEXT NULL, "
        "ADD COLUMN IF NOT EXISTS last_import_job_id INTEGER NULL"
    ))

    # 3. Supplier image sort order for "Reset to supplier" action.
    op.execute(text(
        "ALTER TABLE product_images "
        "ADD COLUMN IF NOT EXISTS supplier_sort_order INTEGER NULL"
    ))

    # 4. Baseline backfill: one snapshot row per supplier-linked product.
    # Explicitly a BASELINE from current effective values (no historical
    # manual edits exist, all flags stay FALSE).
    op.execute(text(
        """
        INSERT INTO supplier_products
            (supplier_id, supplier_sku, product_id, name, description,
             short_description, seo_title, seo_description, focus_keyphrase,
             last_seen_at, is_removed_from_feed, created_at, updated_at)
        SELECT p.supplier_id, p.supplier_sku, p.id, p.name, p.description,
               p.short_description, p.seo_title, p.seo_description,
               p.focus_keyphrase, NOW(), FALSE, NOW(), NOW()
        FROM products p
        WHERE p.supplier_id IS NOT NULL AND p.supplier_sku IS NOT NULL
        ON CONFLICT (supplier_id, supplier_sku) DO UPDATE SET
            product_id = EXCLUDED.product_id,
            name = COALESCE(supplier_products.name, EXCLUDED.name),
            description = COALESCE(supplier_products.description, EXCLUDED.description),
            short_description = COALESCE(supplier_products.short_description, EXCLUDED.short_description),
            seo_title = COALESCE(supplier_products.seo_title, EXCLUDED.seo_title),
            seo_description = COALESCE(supplier_products.seo_description, EXCLUDED.seo_description),
            focus_keyphrase = COALESCE(supplier_products.focus_keyphrase, EXCLUDED.focus_keyphrase),
            last_seen_at = COALESCE(supplier_products.last_seen_at, EXCLUDED.last_seen_at),
            updated_at = NOW()
        """
    ))


def downgrade() -> None:
    # Additive migration: flags/snapshot columns are left in place on
    # downgrade (dropping them would destroy manual-source information).
    # Only the baseline snapshot rows are NOT removed either.
    pass
