"""Backfill default artwork for 21 root catalog categories.

Revision ID: 077_category_images
Revises: 076_royaltoys_mapping_supplement
Create Date: 2026-10-21 00:00:00.000000

The ``categories.image`` column already exists (revision 002). This revision
only assigns default static URLs for named root categories. It does not create
tables, duplicate categories, or rewrite product-category links.

Default files live in the storefront as ``/images/categories/<slug>.webp`` so
a fresh deploy is reproducible without copying blobs into the database.
Custom admin uploads (typically ``/media/...``) are never overwritten.

Concurrency: catalog sync and supplier imports may insert categories, but they
do not rewrite ``categories.image``. The UPDATE is row-scoped by slug and
idempotent.
"""

from collections.abc import Sequence
from typing import Union

from alembic import op
from sqlalchemy import text

# revision identifiers, used by Alembic.
revision: str = "077_category_images"
down_revision: Union[str, None] = "076_royaltoys_mapping_supplement"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Real root slugs in the live catalogue (parent_id IS NULL). Names are
# documentation only — the UPDATE keys off slug.
CATEGORY_IMAGE_SLUGS: tuple[str, ...] = (
    "avtotovary",
    "audio-foto-video",
    "dzherela-zhyvlennya",
    "dim-dacha-ta-sad",
    "dozvillya-navchannya-rozvitok",
    "instrumenty-y-avtotovari",
    "inshe",
    "kompyutery",
    "krasa-ta-zdorovya",
    "merezheve-obladnannya",
    "ofisna-tekhnika",
    "sistema-bezpeki",
    "smart-gadzhety-ta-elektrotransport",
    "sport-turizm-aktivniy-vidpochinok",
    "tb-audio-ta-video",
    "televizory-ta-multimedia",
    "telefoniya",
    "teknika-dlya-domu",
    "teknika-dlya-kuchni",
    "tovari-dlya-ditey",
    "utsinka",
)

DEFAULT_IMAGE_PREFIX = "/images/categories/"
DEFAULT_IMAGE_EXT = "webp"

ASSIGN_SQL = """
UPDATE categories
SET image = :image
WHERE slug = :slug
  AND parent_id IS NULL
  AND (
    image IS NULL
    OR image LIKE :static_prefix
  )
"""

CLEAR_SQL = """
UPDATE categories
SET image = NULL
WHERE slug = :slug
  AND parent_id IS NULL
  AND image LIKE :static_prefix
"""

STATIC_PREFIX = f"{DEFAULT_IMAGE_PREFIX}%"


def default_image_url(slug: str) -> str:
    return f"{DEFAULT_IMAGE_PREFIX}{slug}.{DEFAULT_IMAGE_EXT}"


def upgrade() -> None:
    conn = op.get_bind()
    row = conn.execute(
        text("SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'categories'")
    ).fetchone()
    if row is None or row[0] == 0:
        return

    for slug in CATEGORY_IMAGE_SLUGS:
        conn.execute(
            text(ASSIGN_SQL),
            {
                "image": default_image_url(slug),
                "slug": slug,
                "static_prefix": STATIC_PREFIX,
            },
        )


def downgrade() -> None:
    conn = op.get_bind()
    row = conn.execute(
        text("SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'categories'")
    ).fetchone()
    if row is None or row[0] == 0:
        return

    for slug in CATEGORY_IMAGE_SLUGS:
        conn.execute(
            text(CLEAR_SQL),
            {"slug": slug, "static_prefix": STATIC_PREFIX},
        )
