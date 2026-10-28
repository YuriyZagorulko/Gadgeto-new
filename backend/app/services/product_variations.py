"""Load product variation groups for storefront and admin APIs."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Optional

# Legacy default when ``option_attribute_id`` is NULL on the group row.
LENGTH_ATTRIBUTE_ID = 179


def effective_option_attribute_id(stored: Optional[int]) -> int:
    """Attribute used for variant switcher labels (NULL → length)."""
    return int(stored) if stored is not None else LENGTH_ATTRIBUTE_ID


def get_attribute_name(cur, attribute_id: int) -> str:
    cur.execute("SELECT name FROM attributes WHERE id = %s", (attribute_id,))
    row = cur.fetchone()
    if not row:
        return "Варіант"
    name = row["name"] if isinstance(row, dict) else row[0]
    return str(name).strip() if name else "Варіант"


def get_attribute_label(cur, product_id: int, attribute_id: int) -> Optional[str]:
    cur.execute(
        """
        SELECT COALESCE(av.value, pa.value_text) AS label
        FROM product_attributes pa
        LEFT JOIN attribute_values av ON av.id = pa.attribute_value_id
        WHERE pa.product_id = %s AND pa.attribute_id = %s
        LIMIT 1
        """,
        (product_id, attribute_id),
    )
    row = cur.fetchone()
    if not row:
        return None
    label = row["label"] if isinstance(row, dict) else row[0]
    return str(label).strip() if label else None


def _group_member_product_ids(cur, group_id: int) -> list[int]:
    cur.execute(
        "SELECT product_id FROM product_variation_group_members "
        "WHERE group_id = %s ORDER BY sort_order, product_id",
        (group_id,),
    )
    return [
        (r["product_id"] if isinstance(r, dict) else r[0]) for r in cur.fetchall()
    ]


def validate_group_option_attribute(
    cur,
    group_id: int,
    attribute_id: int,
) -> dict[str, Any]:
    """Non-blocking checks for admin warnings (does not mutate data)."""
    member_ids = _group_member_product_ids(cur, group_id)
    missing_values: list[dict[str, Any]] = []
    by_label: dict[str, list[int]] = defaultdict(list)

    for pid in member_ids:
        label = get_attribute_label(cur, pid, attribute_id)
        if not label:
            missing_values.append(
                {
                    "product_id": pid,
                    "message": "Немає значення обраної характеристики",
                }
            )
            continue
        by_label[label].append(pid)

    duplicate_labels = [
        {"label": label, "product_ids": pids}
        for label, pids in sorted(by_label.items())
        if len(pids) > 1
    ]

    return {
        "attribute_id": attribute_id,
        "missing_values": missing_values,
        "duplicate_labels": duplicate_labels,
    }


def load_variation_group_for_product(cur, product_id: int) -> Optional[dict[str, Any]]:
    """Return variation group payload for a product, or None."""
    cur.execute(
        """
        SELECT g.id, g.group_name, g.main_variant_id, g.option_attribute_id, m.sort_order
        FROM product_variation_group_members m
        JOIN product_variation_groups g ON g.id = m.group_id
        WHERE m.product_id = %s
        """,
        (product_id,),
    )
    anchor = cur.fetchone()
    if not anchor:
        return None

    group_id = anchor["id"] if isinstance(anchor, dict) else anchor[0]
    group_name = anchor["group_name"] if isinstance(anchor, dict) else anchor[1]
    main_variant_id = anchor["main_variant_id"] if isinstance(anchor, dict) else anchor[2]
    stored_attr = anchor["option_attribute_id"] if isinstance(anchor, dict) else anchor[3]
    option_attribute_id = effective_option_attribute_id(stored_attr)
    option_name = get_attribute_name(cur, option_attribute_id)

    cur.execute(
        """
        SELECT m.product_id, m.sort_order, p.slug, p.sku, p.price, p.stock_status,
               p.stock_qty, p.name
        FROM product_variation_group_members m
        JOIN products p ON p.id = m.product_id
        WHERE m.group_id = %s
        ORDER BY m.sort_order, m.product_id
        """,
        (group_id,),
    )
    members = []
    for row in cur.fetchall():
        pid = row["product_id"] if isinstance(row, dict) else row[0]
        members.append(
            {
                "product_id": pid,
                "sort_order": row["sort_order"] if isinstance(row, dict) else row[1],
                "slug": row["slug"] if isinstance(row, dict) else row[2],
                "sku": row["sku"] if isinstance(row, dict) else row[3],
                "price": row["price"] if isinstance(row, dict) else row[4],
                "stock_status": row["stock_status"] if isinstance(row, dict) else row[5],
                "stock_qty": row["stock_qty"] if isinstance(row, dict) else row[6],
                "name": row["name"] if isinstance(row, dict) else row[7],
                "label": get_attribute_label(cur, pid, option_attribute_id),
                "is_main": pid == main_variant_id,
            }
        )

    if len(members) < 2:
        return None

    return {
        "id": group_id,
        "name": group_name,
        "option_name": option_name,
        "option_attribute_id": option_attribute_id,
        "stored_option_attribute_id": stored_attr,
        "main_product_id": main_variant_id,
        "members": members,
    }
