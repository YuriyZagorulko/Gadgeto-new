"""057: Google Merchant Center channel.

Adds ``Google Merchant`` as a third export channel, alongside Rozetka (push
API) and Prom.ua (YML feed).  Google is a FEED channel: Gadgeto publishes an
RSS 2.0 document with Google's ``g:`` namespace and Merchant Center fetches it
on a schedule.

What this migration does
------------------------
1. Seeds the ``channels`` row with ``code='google'`` (DISABLED by default, the
   same posture Prom.ua shipped with).  All the generic channel tables
   (``channel_settings``, ``channel_listings``, ``channel_validation_issues``,
   ``channel_external_categories``, ``channel_category_mappings``,
   ``sync_runs``) are already scoped by ``channel_id`` and are reused as-is:
   no duplicate mapping or run table is created, and no second mapping system
   is introduced.

2. Nothing else.  There is deliberately:
   * no per-product Google pricing table (Google publishes the storefront
     price unchanged - see ``app.channels.export_settings``);
   * no Google product column, because the feed is built from the existing
     catalogue fields plus a ``products.barcode`` GTIN that is only published
     after check-digit verification;
   * no seeded category mappings - those are created by an admin through the
     normal mapping UI once the Google Product Taxonomy file is imported.

The channel starts disabled so nothing reaches a public URL until an admin
enables it in the automation settings.
"""

from alembic import op

revision: str = "057_google_merchant_channel"
down_revision: str = "056_supplier_identity_id_first"


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO channels (code, name, is_enabled, created_at, updated_at)
        VALUES ('google', 'Google Merchant', FALSE, NOW(), NOW())
        ON CONFLICT (code) DO NOTHING
        """
    )


def downgrade() -> None:
    # Remove only this channel's rows; the generic tables are shared and
    # channel-scoped, so nothing else needs to be touched.
    op.execute(
        "DELETE FROM channel_validation_issues WHERE listing_id IN"
        " (SELECT id FROM channel_listings WHERE channel_id IN"
        "  (SELECT id FROM channels WHERE code = 'google'))"
    )
    op.execute(
        "DELETE FROM channel_listings WHERE channel_id IN"
        " (SELECT id FROM channels WHERE code = 'google')"
    )
    op.execute(
        "DELETE FROM channel_category_mappings WHERE channel_id IN"
        " (SELECT id FROM channels WHERE code = 'google')"
    )
    op.execute(
        "DELETE FROM channel_external_categories WHERE channel_id IN"
        " (SELECT id FROM channels WHERE code = 'google')"
    )
    op.execute(
        "DELETE FROM channel_settings WHERE channel_id IN"
        " (SELECT id FROM channels WHERE code = 'google')"
    )
    op.execute("DELETE FROM sync_runs WHERE channel_id IN"
               " (SELECT id FROM channels WHERE code = 'google')")
    op.execute("DELETE FROM channels WHERE code = 'google'")
