"""Idempotent Royal Toys supplier row for Alembic 075 (code-first, id=6 when free).

Migration 074 resolves the supplier by ``code = 'royaltoys'`` and stores mappings
against that numeric ``supplier_id``. On a normal 073→074 deploy that id is 6.
If ``royaltoys`` is missing but ``suppliers.id = 6`` belongs to another code,
creating Royal Toys under a new id would orphan 074 data still keyed to 6.
"""
from __future__ import annotations

import sqlalchemy as sa

SUPPLIER_CODE = "royaltoys"
SUPPLIER_NAME = "Royal Toys"
PREFERRED_ID = 6


class RoyaltoysSupplierEnsureError(RuntimeError):
    """075 cannot complete safely."""


class RoyaltoysSupplierIdConflictError(RoyaltoysSupplierEnsureError):
    """``suppliers.id = 6`` is not available for Royal Toys."""


def _bump_sequence(conn) -> None:
    conn.execute(
        sa.text(
            "SELECT setval('suppliers_id_seq', "
            "GREATEST(COALESCE((SELECT MAX(id) FROM suppliers), 1), :min_id))"
        ),
        {"min_id": PREFERRED_ID},
    )


def upgrade(conn) -> bool:
    """Ensure ``code = royaltoys`` exists. Returns True if a row was inserted."""
    existing = conn.execute(
        sa.text("SELECT id FROM suppliers WHERE code = :c"),
        {"c": SUPPLIER_CODE},
    ).fetchone()
    if existing:
        _bump_sequence(conn)
        return False

    occupant = conn.execute(
        sa.text("SELECT id, code, name FROM suppliers WHERE id = :i"),
        {"i": PREFERRED_ID},
    ).fetchone()
    if occupant is not None:
        occ_code, occ_name = occupant[1], occupant[2]
        raise RoyaltoysSupplierIdConflictError(
            "Migration 075 cannot create supplier "
            f"{SUPPLIER_CODE!r}: suppliers.id={PREFERRED_ID} is already used by "
            f"code={occ_code!r} (name={occ_name!r}). "
            "Migration 074 scopes dictionaries and inbound mappings to the "
            "supplier_id resolved at apply time (typically 6 after 073). "
            "Do not insert Royal Toys under another id. Free id=6 or restore "
            f"code={SUPPLIER_CODE!r} on that row, then re-run upgrade."
        )

    conn.execute(
        sa.text(
            "INSERT INTO suppliers (id, code, name, enabled, created_at, updated_at) "
            "VALUES (:id, :code, :name, FALSE, NOW(), NOW())"
        ),
        {"id": PREFERRED_ID, "code": SUPPLIER_CODE, "name": SUPPLIER_NAME},
    )
    _bump_sequence(conn)
    return True
