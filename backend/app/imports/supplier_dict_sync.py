"""Idempotent supplier dictionary synchronisation with external-ID support.

Ensures that supplier_categories / supplier_attributes / supplier_attribute_values
rows exist with the correct external_id before the import pipeline creates
mappings against them.

This module:
  - NEVER creates or modifies mappings.
  - NEVER modifies Gadgeto catalog data.
  - Uses per-run caches to avoid redundant DB round-trips.
  - Is idempotent: re-running on the same data is a no-op.

Identity rule (applies to EVERY supplier entity, not a single integration)
-------------------------------------------------------------------------
When the supplier API exposes a stable external identifier, the row identity is
``(supplier_id, external_id)`` and the name is NEVER an identity.  The name is
used only as a fallback for rows that have no external ID yet (legacy feeds and
admin-created rows), and even then the fallback may only match a row whose
``external_id IS NULL``.

That restriction is what prevents a silent merge: without it, syncing a new
external ID whose name matches an existing *different* entity would return that
entity's row and permanently alias both IDs onto one dictionary row.  A supplier
may legitimately publish two categories with the same name and different IDs;
they must stay two independent entities with independent mappings.
"""

from typing import Optional

import psycopg2
import psycopg2.extras

from app.core.db_connect import DB


class SupplierDictSync:
    """Idempotent upsert of supplier dictionary rows with external IDs.

    One instance per import run: caches lookups so repeated calls for the same
    (supplier_id, external_id) pair are resolved in memory.
    """

    def __init__(self, supplier_code: str):
        self.supplier_code = supplier_code
        self._supplier_id: Optional[int] = None
        # Category cache: external_id -> sc_id
        self._cat_cache: dict[str, int] = {}
        # Attribute cache: external_id -> sa_id
        self._attr_cache: dict[str, int] = {}
        # Value cache: (sa_id, external_id) -> sav_id
        self._val_cache: dict[tuple, int] = {}
        # Name-based fallback caches
        self._cat_by_name: dict[str, int] = {}
        self._attr_by_name: dict[str, int] = {}
        self._val_by_key: dict[tuple, int] = {}  # (sa_id, name) -> sav_id

    def _get_supplier_id(self, conn, cur) -> int:
        if self._supplier_id is None:
            cur.execute("SELECT id FROM suppliers WHERE code = %s", (self.supplier_code,))
            row = cur.fetchone()
            if not row:
                raise ValueError(f"Supplier {self.supplier_code} not found")
            self._supplier_id = row["id"]
        return self._supplier_id

    # ------------------------------------------------------------------ category
    def sync_category(
        self,
        external_id: Optional[str],
        name: str,
        parent_external_id: Optional[str] = None,
        allow_name_backfill: bool = True,
    ) -> Optional[int]:
        """Upsert a supplier_categories row.

        ``parent_external_id`` is optional so existing supplier callers retain
        their exact behaviour. When supplied, it is refreshed only for the
        same supplier-scoped external ID. ID-capable suppliers can disable
        the legacy name-backfill branch when duplicate source names are valid.
        """
        # ID-first lookup
        if external_id is not None and str(external_id).strip():
            eid = str(external_id).strip()
            if eid in self._cat_cache:
                return self._cat_cache[eid]
            conn = psycopg2.connect(DB)
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            try:
                sid = self._get_supplier_id(conn, cur)
                # Try by (supplier_id, external_id)
                cur.execute(
                    "SELECT id, supplier_name FROM supplier_categories WHERE supplier_id=%s AND external_id=%s",
                    (sid, eid),
                )
                row = cur.fetchone()
                if row:
                    sc_id = row["id"]
                    sets = ["supplier_name=%s"]
                    params = [name]
                    if parent_external_id is not None:
                        sets.append("parent_external_id=%s")
                        params.append(parent_external_id)
                    if row["supplier_name"] != name or parent_external_id is not None:
                        cur.execute(
                            f"UPDATE supplier_categories SET {', '.join(sets)}, "
                            "updated_at=NOW() WHERE id=%s",
                            (*params, sc_id),
                        )
                        conn.commit()
                    self._cat_cache[eid] = sc_id
                    return sc_id
                # Name fallback may only adopt a row that has NO external ID
                # yet.  Matching a row that already carries a different
                # external_id would merge two distinct source entities.
                if allow_name_backfill:
                    cur.execute(
                        "SELECT id, external_id FROM supplier_categories "
                        "WHERE supplier_id=%s AND supplier_name=%s "
                        "AND external_id IS NULL",
                        (sid, name),
                    )
                    row = cur.fetchone()
                else:
                    row = None
                if row:
                    sc_id = row["id"]
                    if row["external_id"] is None:
                        cur.execute(
                            "UPDATE supplier_categories SET external_id=%s, updated_at=NOW() WHERE id=%s",
                            (eid, sc_id),
                        )
                        conn.commit()
                    self._cat_cache[eid] = sc_id
                    return sc_id
                # Insert new
                columns = ["supplier_id", "external_id", "supplier_name"]
                values = [sid, eid, name]
                if allow_name_backfill is False:
                    columns.append("parent_external_id")
                    values.append(parent_external_id)
                columns.extend(["is_removed", "created_at", "updated_at"])
                placeholders = ", ".join(["%s"] * 3)
                if allow_name_backfill is False:
                    placeholders += ", %s"
                cur.execute(
                    f"INSERT INTO supplier_categories ({', '.join(columns)}) "
                    f"VALUES ({placeholders}, FALSE, NOW(), NOW()) "
                    "RETURNING id",
                    values,
                )
                sc_id = cur.fetchone()["id"]
                conn.commit()
                self._cat_cache[eid] = sc_id
                return sc_id
            finally:
                conn.close()

        # Name-based fallback (IT-Link category)
        key = name.strip()
        if key in self._cat_by_name:
            return self._cat_by_name[key]
        conn = psycopg2.connect(DB)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            sid = self._get_supplier_id(conn, cur)
            cur.execute(
                "SELECT id FROM supplier_categories WHERE supplier_id=%s AND supplier_name=%s",
                (sid, key),
            )
            row = cur.fetchone()
            if row:
                self._cat_by_name[key] = row["id"]
                return row["id"]
            cur.execute(
                """INSERT INTO supplier_categories
                   (supplier_id, external_id, supplier_name, is_removed, created_at, updated_at)
                   VALUES (%s, NULL, %s, FALSE, NOW(), NOW())
                   RETURNING id""",
                (sid, key),
            )
            sc_id = cur.fetchone()["id"]
            conn.commit()
            self._cat_by_name[key] = sc_id
            return sc_id
        finally:
            conn.close()

    # ------------------------------------------------------------------ attribute
    def sync_attribute(self, external_id: Optional[str], name: str) -> Optional[int]:
        """Upsert a supplier_attributes row.

        Returns the supplier_attributes.id.
        """
        # Cache FIRST, connect second.  Opening a psycopg2 connection costs a
        # fork/exec + auth + parameter negotiation (~10-15 ms of CPU locally),
        # so checking the cache only AFTER connecting made every repeat lookup
        # pay full connection cost for nothing.  The ERC content pass calls this
        # for every characteristic of every ware on every page, which opened
        # ~8,000 throwaway connections per page (~27/s) and pinned the backend
        # at 60-100 % CPU.  The cache holds exactly what the SELECT below
        # would return, so returning it before connecting is equivalent.
        if external_id is not None and str(external_id).strip():
            cached = self._attr_cache.get(str(external_id).strip())
            if cached is not None:
                return cached

        conn = psycopg2.connect(DB)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            sid = self._get_supplier_id(conn, cur)

            if external_id is not None and str(external_id).strip():
                eid = str(external_id).strip()
                if eid in self._attr_cache:
                    return self._attr_cache[eid]
                # Try by (supplier_id, external_id)
                cur.execute(
                    "SELECT id, supplier_name FROM supplier_attributes WHERE supplier_id=%s AND external_id=%s",
                    (sid, eid),
                )
                row = cur.fetchone()
                if row:
                    sa_id = row["id"]
                    # Update name if it changed (source name change tracking)
                    if row["supplier_name"] != name:
                        cur.execute(
                            "UPDATE supplier_attributes SET supplier_name=%s, updated_at=NOW() WHERE id=%s",
                            (name, sa_id),
                        )
                        conn.commit()
                    self._attr_cache[eid] = sa_id
                    return sa_id
                # Name fallback may only adopt a row that has NO external ID
                # yet (identity rule) — never merge two distinct IDs.
                cur.execute(
                    "SELECT id, external_id FROM supplier_attributes "
                    "WHERE supplier_id=%s AND supplier_name=%s "
                    "AND external_id IS NULL",
                    (sid, name),
                )
                row = cur.fetchone()
                if row:
                    sa_id = row["id"]
                    if row["external_id"] is None:
                        cur.execute(
                            "UPDATE supplier_attributes SET external_id=%s, updated_at=NOW() WHERE id=%s",
                            (eid, sa_id),
                        )
                        conn.commit()
                    self._attr_cache[eid] = sa_id
                    return sa_id
                # Insert new
                cur.execute(
                    """INSERT INTO supplier_attributes
                       (supplier_id, external_id, supplier_name, is_removed, created_at, updated_at)
                       VALUES (%s, %s, %s, FALSE, NOW(), NOW())
                       RETURNING id""",
                    (sid, eid, name),
                )
                sa_id = cur.fetchone()["id"]
                conn.commit()
                self._attr_cache[eid] = sa_id
                return sa_id

            # Name-based fallback (IT-Link)
            key = name.strip()
            if key in self._attr_by_name:
                return self._attr_by_name[key]
            cur.execute(
                "SELECT id FROM supplier_attributes WHERE supplier_id=%s AND supplier_name=%s",
                (sid, key),
            )
            row = cur.fetchone()
            if row:
                self._attr_by_name[key] = row["id"]
                return row["id"]
            cur.execute(
                """INSERT INTO supplier_attributes
                   (supplier_id, external_id, supplier_name, is_removed, created_at, updated_at)
                   VALUES (%s, NULL, %s, FALSE, NOW(), NOW())
                   RETURNING id""",
                (sid, key),
            )
            sa_id = cur.fetchone()["id"]
            conn.commit()
            self._attr_by_name[key] = sa_id
            return sa_id
        finally:
            conn.close()

    # ------------------------------------------------------------------ value
    def sync_value(self, supplier_attribute_id: int, external_id: Optional[str],
                   value: str) -> Optional[int]:
        """Upsert a supplier_attribute_values row.

        Args:
            supplier_attribute_id: The supplier_attributes.id (parent).
            external_id: Stable value ID from the supplier.
            value: The display value text.
        """
        # Cache FIRST, connect second - see sync_attribute() for the rationale.
        # This is the hotter of the two: the ERC content pass calls it for every
        # value of every characteristic on every page.
        if external_id is not None and str(external_id).strip():
            cached = self._val_cache.get((supplier_attribute_id,
                                          str(external_id).strip()))
            if cached is not None:
                return cached
        else:
            # Values WITHOUT a stable external id (ERC scalar characteristics:
            # TYPE_FLOAT / TYPE_STRING / TYPE_BOOLEAN) are keyed by
            # (sa_id, text) in _val_by_key, and that lookup sat at the BOTTOM of
            # this method - behind the connection.  So a pure cache hit still
            # paid a full psycopg2 connect (fork/exec + auth + parameter
            # negotiation): measured on job #170 at ~1 800 wasted connections per
            # content page, ~1 128/min, correlated with the CPU bursts.
            # Same key expression and same membership test as below; only the
            # order changes, so a miss still falls through to the identical DB
            # lookup.
            name_key = (supplier_attribute_id, value.strip())
            if name_key in self._val_by_key:
                return self._val_by_key[name_key]

        conn = psycopg2.connect(DB)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            if external_id is not None and str(external_id).strip():
                eid = str(external_id).strip()
                vk = (supplier_attribute_id, eid)
                if vk in self._val_cache:
                    return self._val_cache[vk]
                # Try by (supplier_attribute_id, external_id)
                cur.execute(
                    "SELECT id, supplier_value FROM supplier_attribute_values WHERE supplier_attribute_id=%s AND external_id=%s",
                    (supplier_attribute_id, eid),
                )
                row = cur.fetchone()
                if row:
                    sav_id = row["id"]
                    # Update value if it changed (source name change tracking)
                    if row["supplier_value"] != value:
                        cur.execute(
                            "UPDATE supplier_attribute_values SET supplier_value=%s, updated_at=NOW() WHERE id=%s",
                            (value, sav_id),
                        )
                        conn.commit()
                    self._val_cache[vk] = sav_id
                    return sav_id
                # Name fallback may only adopt a value row that has NO external
                # ID yet (identity rule) — never merge two distinct IDs.
                cur.execute(
                    "SELECT id, external_id FROM supplier_attribute_values "
                    "WHERE supplier_attribute_id=%s AND supplier_value=%s "
                    "AND external_id IS NULL",
                    (supplier_attribute_id, value),
                )
                row = cur.fetchone()
                if row:
                    sav_id = row["id"]
                    if row["external_id"] is None:
                        cur.execute(
                            "UPDATE supplier_attribute_values SET external_id=%s, updated_at=NOW() WHERE id=%s",
                            (eid, sav_id),
                        )
                        conn.commit()
                    self._val_cache[vk] = sav_id
                    return sav_id
                # Insert new
                cur.execute(
                    """INSERT INTO supplier_attribute_values
                       (supplier_attribute_id, external_id, supplier_value, is_removed, created_at, updated_at)
                       VALUES (%s, %s, %s, FALSE, NOW(), NOW())
                       RETURNING id""",
                    (supplier_attribute_id, eid, value),
                )
                sav_id = cur.fetchone()["id"]
                conn.commit()
                self._val_cache[vk] = sav_id
                return sav_id

            # Name-based fallback
            key = (supplier_attribute_id, value.strip())
            if key in self._val_by_key:
                return self._val_by_key[key]
            cur.execute(
                "SELECT id FROM supplier_attribute_values WHERE supplier_attribute_id=%s AND supplier_value=%s",
                (supplier_attribute_id, value.strip()),
            )
            row = cur.fetchone()
            if row:
                self._val_by_key[key] = row["id"]
                return row["id"]
            cur.execute(
                """INSERT INTO supplier_attribute_values
                   (supplier_attribute_id, external_id, supplier_value, is_removed, created_at, updated_at)
                   VALUES (%s, NULL, %s, FALSE, NOW(), NOW())
                   RETURNING id""",
                (supplier_attribute_id, value.strip()),
            )
            sav_id = cur.fetchone()["id"]
            conn.commit()
            self._val_by_key[key] = sav_id
            return sav_id
        finally:
            conn.close()
