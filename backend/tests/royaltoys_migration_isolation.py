"""Transactional scrub for Royal Toys 074/076 migration integration tests.

Committed Alembic data on ``gadgeto_test`` remains visible inside a test
transaction. These helpers delete only Royal Toys inbound mapping rows (and
076 packaging attributes when unused) on the **same** connection/transaction
so ``rollback`` restores the pre-test committed state.
"""
from __future__ import annotations

import json
from pathlib import Path

import sqlalchemy as sa

_REPO = Path(__file__).resolve().parents[2]
_SUPP_076 = json.loads(
    (_REPO / "migrations" / "data" / "royaltoys" / "supplement_076.json").read_text(
        encoding="utf-8"
    )
)
PACKAGING_ATTR_SLUGS: tuple[str, ...] = tuple(
    row["slug"] for row in _SUPP_076["new_attributes"]
)
_RT_LEAF_SLUGS: tuple[str, ...] = tuple(
    row["slug"]
    for row in json.loads(
        (_REPO / "migrations" / "data" / "royaltoys" / "new_categories.json").read_text(
            encoding="utf-8"
        )
    )
) + ("utsinka",)


def _royaltoys_supplier_id(conn) -> int | None:
    return conn.execute(
        sa.text("SELECT id FROM suppliers WHERE code = 'royaltoys'")
    ).scalar()


def scrub_royaltoys_inbound_mappings(conn) -> None:
    """Remove RT category/attribute/value mappings (supplier-scoped only)."""
    sid = _royaltoys_supplier_id(conn)
    if sid is None:
        return
    conn.execute(
        sa.text(
            "DELETE FROM attribute_value_mappings m "
            "USING supplier_attribute_values v, supplier_attributes sa "
            "WHERE m.supplier_attribute_value_id = v.id "
            "AND v.supplier_attribute_id = sa.id AND sa.supplier_id = :sid"
        ),
        {"sid": sid},
    )
    conn.execute(
        sa.text(
            "DELETE FROM supplier_attribute_values v "
            "USING supplier_attributes sa "
            "WHERE v.supplier_attribute_id = sa.id AND sa.supplier_id = :sid"
        ),
        {"sid": sid},
    )
    conn.execute(
        sa.text(
            "DELETE FROM attribute_mappings m "
            "USING supplier_attributes sa "
            "WHERE m.supplier_attribute_id = sa.id AND sa.supplier_id = :sid"
        ),
        {"sid": sid},
    )
    conn.execute(
        sa.text(
            "DELETE FROM category_mappings m "
            "USING supplier_categories sc "
            "WHERE m.supplier_category_id = sc.id AND sc.supplier_id = :sid"
        ),
        {"sid": sid},
    )


def scrub_royaltoys_076_packaging_attributes(conn) -> None:
    """Drop 076 packaging attrs when no product_attributes reference them."""
    for slug in PACKAGING_ATTR_SLUGS:
        aid = conn.execute(
            sa.text(
                "SELECT a.id FROM attributes a "
                "WHERE a.slug = :slug "
                "AND NOT EXISTS ("
                "  SELECT 1 FROM product_attributes pa WHERE pa.attribute_id = a.id"
                ")"
            ),
            {"slug": slug},
        ).scalar()
        if aid is None:
            continue
        conn.execute(
            sa.text("DELETE FROM attribute_values WHERE attribute_id = :aid"),
            {"aid": aid},
        )
        conn.execute(sa.text("DELETE FROM attributes WHERE id = :aid"), {"aid": aid})


def scrub_royaltoys_079_channel_mappings(conn) -> None:
    """Remove outbound category rows from migration 079 (committed on gadgeto_test)."""
    conn.execute(
        sa.text(
            "DELETE FROM channel_category_mappings WHERE source IN "
            "('rt079_cat', 'rt081_cat', 'rt083_cat', 'rt083_fix', 'rt085_cat')"
        )
    )


def scrub_royaltoys_074_leaf_channel_mappings(conn) -> None:
    """Drop marketplace category mappings on RT leaf slugs so 074 downgrade can delete them."""
    conn.execute(
        sa.text(
            "DELETE FROM channel_category_mappings ccm "
            "USING categories c "
            "WHERE c.id = ccm.internal_category_id AND c.slug = ANY(:slugs)"
        ),
        {"slugs": list(_RT_LEAF_SLUGS)},
    )


def scrub_royaltoys_080_channel_mappings(conn) -> None:
    conn.execute(sa.text("DELETE FROM channel_value_mappings WHERE source = 'rt080_val'"))
    conn.execute(sa.text("DELETE FROM channel_attribute_mappings WHERE source = 'rt080_attr'"))


def prepare_royaltoys_migration_test_state(conn) -> None:
    """Baseline for APPLY_074/076 tests: empty inbound mappings, no 076 packaging attrs."""
    scrub_royaltoys_080_channel_mappings(conn)
    scrub_royaltoys_079_channel_mappings(conn)
    scrub_royaltoys_074_leaf_channel_mappings(conn)
    scrub_royaltoys_inbound_mappings(conn)
    scrub_royaltoys_076_packaging_attributes(conn)
