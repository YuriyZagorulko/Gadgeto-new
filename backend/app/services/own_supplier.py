"""Own-catalogue supplier (admin-created products, not feed imports)."""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException

# Stable identifier — never use display name for lookups.
OWN_SUPPLIER_CODE = "me"
OWN_SUPPLIER_NAME = "Me"


def get_own_supplier_id(cur) -> int:
    """Return the database id for ``OWN_SUPPLIER_CODE``."""
    cur.execute(
        "SELECT id FROM suppliers WHERE code = %s",
        (OWN_SUPPLIER_CODE,),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(
            status_code=500,
            detail=(
                "Постачальник Me не налаштований. Застосуйте міграцію 078_me_supplier."
            ),
        )
    return int(row["id"])


def resolve_manual_create_supplier_id(cur, supplier_id: Optional[int]) -> int:
    """Supplier for a new admin-created product.

    Explicit ``supplier_id`` wins; otherwise assign the own-catalogue supplier.
    """
    if supplier_id is None:
        return get_own_supplier_id(cur)
    cur.execute("SELECT id FROM suppliers WHERE id = %s", (supplier_id,))
    if not cur.fetchone():
        raise HTTPException(status_code=400, detail="Постачальника не знайдено")
    return int(supplier_id)
