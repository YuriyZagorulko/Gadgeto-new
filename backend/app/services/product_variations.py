"""Load product variation groups for storefront and admin APIs."""

from __future__ import annotations

from typing import Any, Optional

LENGTH_ATTRIBUTE_ID = 179


def _length_label(cur, product_id: int) -> Optional[str]:
    cur.execute(
        """
        SELECT COALESCE(av.value, pa.value_text) AS label
        FROM product_attributes pa
        LEFT JOIN attribute_values av ON av.id = pa.attribute_value_id
        WHERE pa.product_id = %s AND pa.attribute_id = %s
        LIMIT 1
        """,
        (product_id, LENGTH_ATTRIBUTE_ID),
    )
    row = cur.fetchone()
    if not row:
        return None
    label = row["label"] if isinstance(row, dict) else row[0]
    return str(label).strip() if label else None


def load_variation_group_for_product(cur, product_id: int) -> Optional[dict[str, Any]]:
    """Return variation group payload for a product, or None."""
    cur.execute(
        """
        SELECT g.id, g.group_name, g.main_variant_id, m.sort_order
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
                "label": _length_label(cur, pid),
                "is_main": pid == main_variant_id,
            }
        )

    if len(members) < 2:
        return None

    return {
        "id": group_id,
        "name": group_name,
        "option_name": "Довжина",
        "main_product_id": main_variant_id,
        "members": members,
    }
