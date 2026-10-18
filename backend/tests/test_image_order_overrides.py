"""Supplier image ordering / suppression tests (no DB).

Covers the image layer of the supplier/product split:

* ``is_supplier_image`` — where an image comes from (immutable source),
* ``is_suppressed``      — show it or not (admin decision, survives import),
* ``sort_order``         — display order (admin decision, survives import).

A stateful fake cursor emulates the ``product_images`` table so the real
``ImportRunner._upsert_images`` and the real
``PUT /products/{id}/images/order`` handler run end-to-end offline.
"""
from pathlib import Path

from fastapi import HTTPException

from app.imports.import_runner import ImportRunner
from app.api.admin import product_editor as pe

ROOT = Path(__file__).resolve().parents[2]
PAGE_TSX = ROOT / "admin/src/app/products/[id]/page.tsx"
IMAGE_MANAGER_TSX = ROOT / "admin/src/components/editor/ImageManager.tsx"
CATALOG_PY = ROOT / "backend/app/api/v1/catalog_new.py"


def _img(row_id, url, sort_order, supplier=True, suppressed=False,
         primary=False, media_id=None, supplier_sort_order=None):
    return {"id": row_id, "product_id": 1, "url": url, "media_id": media_id,
            "sort_order": sort_order, "is_primary": primary,
            "is_supplier_image": supplier, "is_suppressed": suppressed,
            "supplier_sort_order": supplier_sort_order}


class FakeImageCursor:
    """Minimal stateful product_images table."""

    def __init__(self, rows):
        self.rows = [dict(r) for r in rows]
        self._next_id = max([r["id"] for r in self.rows], default=0) + 1
        self._pending = []
        self.deleted = []

    def visible(self):
        return [r["url"] for r in self._sorted() if not r["is_suppressed"]]

    def _sorted(self):
        return sorted(self.rows, key=lambda r: (r["sort_order"], r["id"]))

    def row(self, url):
        return next((r for r in self.rows if r["url"] == url), None)

    def execute(self, sql, params=None):
        s = " ".join(str(sql).split())
        u = s.upper()
        if "INFORMATION_SCHEMA" in u:
            self._pending = [{"column_name": "media_id"}]
        elif "FROM PRODUCT_IMAGES" in u and "SELECT" in u and "PATH" in u:
            self._pending = [dict(r) for r in self._sorted()]
        elif u.startswith("SELECT ID, URL"):
            self._pending = [dict(r) for r in self._sorted()]
        elif u.startswith("SELECT ID FROM PRODUCT_IMAGES WHERE PRODUCT_ID=%S ORDER BY"):
            self._pending = [{"id": r["id"]} for r in self._sorted()]
        elif u.startswith("DELETE FROM PRODUCT_IMAGES WHERE ID = ANY"):
            ids = set(params[0])
            self.deleted.extend(sorted(ids))
            self.rows = [r for r in self.rows if r["id"] not in ids]
            self._pending = []
        elif u.startswith("UPDATE PRODUCT_IMAGES SET URL="):
            if len(params) == 4:
                url, media_id, path, row_id = params
            else:
                url, media_id, row_id = params
                path = None
            for r in self.rows:
                if r["id"] == row_id:
                    r["url"] = url
                    r["media_id"] = media_id
                    if path is not None:
                        r["path"] = path
        elif u.startswith("UPDATE PRODUCT_IMAGES SET SORT_ORDER="):
            for r in self.rows:
                if r["id"] == params[1]:
                    r["sort_order"] = params[0]
        elif u.startswith("UPDATE PRODUCT_IMAGES SET SUPPLIER_SORT_ORDER"):
            for r in self.rows:
                if r["id"] == params[1]:
                    r["supplier_sort_order"] = params[0]
        elif u.startswith("INSERT INTO PRODUCT_IMAGES (PRODUCT_ID, URL, PATH, MEDIA_ID"):
            product_id, url, path, media_id, sort_order, supplier_sort_order = params
            self.rows.append(_img(self._next_id, url, sort_order,
                                  media_id=media_id, supplier=True))
            self.rows[-1]["path"] = path
            self.rows[-1]["supplier_sort_order"] = supplier_sort_order
            self.rows[-1]["product_id"] = product_id
            self._next_id += 1
            self._pending = []
        elif u.startswith("INSERT INTO PRODUCT_IMAGES (PRODUCT_ID, URL, MEDIA_ID"):
            product_id, url, media_id, sort_order, supplier_sort_order = params
            self.rows.append(_img(self._next_id, url, sort_order,
                                  media_id=media_id, supplier=True))
            self.rows[-1]["supplier_sort_order"] = supplier_sort_order
            self.rows[-1]["product_id"] = product_id
            self._next_id += 1
            self._pending = []
        elif u.startswith("SELECT COUNT(*) AS CNT"):
            self._pending = [{"cnt": len(
                [r for r in self.rows if r["is_primary"]
                 and not r["is_suppressed"]])}]
        elif u.startswith("UPDATE PRODUCT_IMAGES SET IS_PRIMARY=FALSE"):
            for r in self.rows:
                r["is_primary"] = False
        elif u.startswith("UPDATE PRODUCT_IMAGES SET IS_PRIMARY=TRUE WHERE ID"):
            visible = [r for r in self._sorted() if not r["is_suppressed"]]
            if visible:
                visible[0]["is_primary"] = True
        # ── legacy PUT /products/{id}/images (upload / delete / suppress) ─
        elif u.startswith("SELECT ID, URL, IS_SUPPLIER_IMAGE, IS_SUPPRESSED"):
            self._pending = [{"id": r["id"], "url": r["url"],
                              "is_supplier_image": r["is_supplier_image"],
                              "is_suppressed": r["is_suppressed"]}
                             for r in self._sorted()]
        elif u.startswith("UPDATE PRODUCT_IMAGES SET IS_SUPPRESSED=FALSE WHERE ID=%S"):
            for r in self.rows:
                if r["id"] == params[0]:
                    r["is_suppressed"] = False
        elif u.startswith("UPDATE PRODUCT_IMAGES SET IS_SUPPRESSED=TRUE WHERE ID = ANY"):
            for r in self.rows:
                if r["id"] in set(params[0]):
                    r["is_suppressed"] = True
        elif u.startswith("UPDATE PRODUCT_IMAGES SET IS_SUPPRESSED=TRUE WHERE ID=%S"):
            for r in self.rows:
                if r["id"] == params[0]:
                    r["is_suppressed"] = True
        elif u.startswith("INSERT INTO PRODUCT_IMAGES (PRODUCT_ID, URL, SORT_ORDER"):
            product_id, url, sort_order = params
            self.rows.append(_img(self._next_id, url, sort_order, supplier=False))
            self.rows[-1]["product_id"] = product_id
            self._next_id += 1
            self._pending = []
        elif u.startswith("UPDATE PRODUCT_IMAGES SET IS_PRIMARY=FALSE WHERE PRODUCT_ID=%S AND URL=%S"):
            pass
        elif u.startswith("UPDATE PRODUCT_IMAGES SET IS_PRIMARY=TRUE WHERE PRODUCT_ID=%S AND URL=%S"):
            product_id, url = params
            for r in self.rows:
                if r["product_id"] == product_id and r["url"] == url:
                    r["is_primary"] = True
        elif u.startswith("SELECT ID FROM PRODUCT_IMAGES WHERE PRODUCT_ID=%S AND IS_SUPPRESSED=FALSE"):
            visible = [r for r in self._sorted() if not r["is_suppressed"]]
            self._pending = [{"id": visible[0]["id"]}] if visible else []
        else:  # pragma: no cover
            raise AssertionError(f"unexpected SQL: {s}")

    def fetchone(self):
        return self._pending[0] if self._pending else None

    def fetchall(self):
        out = list(self._pending)
        self._pending = []
        return out

    def close(self):
        """The real endpoints close their cursor in a finally block."""
        pass


class FakeConn:
    """Stand-in for the editor's own autocommit psycopg2 connection."""

    def __init__(self, cur):
        self._cur = cur
        self.autocommit = True
        self.committed = False

    def cursor(self, *args, **kwargs):
        return self._cur

    def commit(self):
        self.committed = True

    def rollback(self):
        pass

    def close(self):
        pass


def _import(cur, urls, mode="supplier_url"):
    ImportRunner(supplier_id=1, supplier_code="dclink", job_id=9,
                 image_storage_mode=mode)._upsert_images(cur, 1, urls)
    return cur


def _reorder(cur, product_id, ids):
    """Call the real reorder endpoint against the fake table."""
    orig = pe._ed_conn
    pe._ed_conn = lambda: FakeConn(cur)
    try:
        return pe.ed_images_order(product_id=product_id,
                                  payload={"image_ids": ids})
    finally:
        pe._ed_conn = orig

A, B, C = "A", "B", "C"
MY = "MY"
D = "D"


def _abc():
    return FakeImageCursor([
        _img(1, A, 0, primary=True), _img(2, B, 1), _img(3, C, 2),
    ])


# ── import: identity, manual images, new/removed supplier images ──────────

def test_import_creates_supplier_images():
    cur = _import(FakeImageCursor([]), [A, B, C])
    assert cur.visible() == [A, B, C]
    assert all(r["is_supplier_image"] for r in cur.rows)
    assert [r["sort_order"] for r in cur._sorted()] == [0, 1, 2]
    assert any(r["is_primary"] for r in cur.rows)


def test_reimport_keeps_image_identity():
    cur = _import(_abc(), [A, B, C])
    ids = {r["url"]: r["id"] for r in cur.rows}
    assert ids == {A: 1, B: 2, C: 3}
    assert cur.deleted == []
    assert len(cur.rows) == 3


def test_manual_images_survive_import():
    cur = _abc()
    cur.rows.append(_img(50, MY, 3, supplier=False))
    _import(cur, [A, B, C, D])
    assert cur.row(MY) is not None
    assert cur.row(MY)["is_supplier_image"] is False
    assert MY in cur.visible()


def test_new_supplier_image_appended():
    cur = _abc()
    cur.rows.append(_img(50, MY, 3, supplier=False))
    _import(cur, [A, B, C, D])
    assert cur.row(D)["sort_order"] == 4
    assert cur.visible() == [A, B, C, MY, D]


def test_removed_supplier_image_removes_only_it():
    cur = _import(_abc(), [A, C])
    assert cur.row(B) is None
    assert cur.deleted == [2]
    assert cur.row(A)["sort_order"] == 0
    assert cur.row(C)["sort_order"] == 2


def test_empty_feed_leaves_images_untouched():
    cur = _abc()
    cur.rows.append(_img(50, MY, 3, supplier=False))
    _import(cur, [])
    assert len(cur.rows) == 4
    assert cur.deleted == []


# ── ordering ─────────────────────────────────────────────────────────────

def test_manual_order_survives_import():
    cur = _abc()
    _reorder(cur, 1, [3, 1, 2])                 # C, A, B
    assert cur.visible() == [C, A, B]
    _import(cur, [A, B, C])
    assert cur.visible() == [C, A, B]


def test_full_scenario_abc_to_c_my_a_b_plus_d():
    """A/B/C -> C/MY/A/B -> supplier import(A,B,C,D) -> C/MY/A/B/D."""
    cur = _abc()
    _reorder(cur, 1, [3, 1, 2])                 # C, A, B
    cur.rows.append(_img(50, MY, 3, supplier=False))
    _reorder(cur, 1, [3, 50, 1, 2])             # C, MY, A, B
    assert cur.visible() == [C, MY, A, B]

    _import(cur, [A, B, C, D])

    assert cur.visible() == [C, MY, A, B, D]
    assert cur.row(C)["id"] == 3 and cur.row(C)["sort_order"] == 0
    assert cur.row(MY)["id"] == 50 and cur.row(MY)["sort_order"] == 1
    assert cur.row(A)["id"] == 1 and cur.row(A)["sort_order"] == 2
    assert cur.row(B)["id"] == 2 and cur.row(B)["sort_order"] == 3
    assert cur.row(D)["sort_order"] == 4


def test_scenario_supplier_removes_b():
    cur = _abc()
    _reorder(cur, 1, [3, 1, 2])
    cur.rows.append(_img(50, MY, 3, supplier=False))
    _reorder(cur, 1, [3, 50, 1, 2])
    _import(cur, [A, B, C, D])
    _import(cur, [A, C, D])
    assert cur.row(B) is None
    assert cur.visible() == [C, MY, A, D]


def test_suppressed_supplier_image_stays_suppressed():
    cur = _abc()
    cur.row(C)["is_suppressed"] = True
    _reorder(cur, 1, [3, 1, 2])
    assert cur.visible() == [A, B]
    _import(cur, [A, B, C, D])
    assert cur.row(C)["is_suppressed"] is True
    assert cur.row(C)["id"] == 3
    assert cur.visible() == [A, B, D]


def test_reorder_primary_choice_not_reset_by_import():
    cur = _abc()
    cur.row(B)["is_primary"] = True
    cur.row(A)["is_primary"] = False
    _import(cur, [A, B, C, D])
    assert cur.row(B)["is_primary"] is True


def _legacy_images(cur, product_id, rows):
    """Call the real legacy PUT /products/{id}/images handler."""
    orig = pe._ed_conn
    pe._ed_conn = lambda: FakeConn(cur)
    try:
        return pe.ed_images(product_id=product_id, payload={"images": rows})
    finally:
        pe._ed_conn = orig


# ── reorder API validation ──────────────────────────────────────────────

def test_reorder_rejects_empty_and_duplicates():
    cur = _abc()
    for bad in ([], [1, 1], ["x"]):
        try:
            _reorder(cur, 1, bad)
        except HTTPException as e:
            assert e.status_code == 400
        else:  # pragma: no cover
            raise AssertionError(f"{bad!r} must be rejected")


def test_reorder_rejects_foreign_image_ids():
    cur = _abc()
    try:
        _reorder(cur, 1, [1, 999])
    except HTTPException as e:
        assert e.status_code == 400
    else:  # pragma: no cover
        raise AssertionError("foreign image id must be rejected")


def test_reorder_places_unlisted_images_after():
    cur = _abc()
    res = _reorder(cur, 1, [3])
    assert res["order"] == [3, 1, 2]
    assert cur.visible() == [C, A, B]
    assert len({r["sort_order"] for r in cur.rows}) == 3


def test_reorder_uses_one_transaction():
    cur = _abc()
    orig = pe._ed_conn
    created = []

    def make():
        c = FakeConn(cur)
        created.append(c)
        return c
    pe._ed_conn = make
    try:
        res = pe.ed_images_order(product_id=1, payload={"image_ids": [3, 2, 1]})
    finally:
        pe._ed_conn = orig
    assert created, "the endpoint must open its own connection"
    assert all(c.committed for c in created), "order must be committed"
    assert res["order"] == [3, 2, 1]
    assert cur.visible() == [C, B, A]


# ── legacy upload / delete / suppress behaviour is preserved ────────────

def test_legacy_images_still_adds_manual_and_suppresses_supplier():
    cur = _abc()
    _legacy_images(cur, 1, [
        {"url": C, "is_primary": True},
        {"url": MY},
    ])
    assert cur.row(MY)["is_supplier_image"] is False
    assert cur.row(A)["is_suppressed"] is True
    assert cur.row(B)["is_suppressed"] is True
    assert cur.row(C)["is_primary"] is True


def test_legacy_images_deletes_manual_image():
    cur = _abc()
    cur.rows.append(_img(50, MY, 3, supplier=False))
    _legacy_images(cur, 1, [{"url": A}, {"url": B}, {"url": C}])
    assert cur.row(MY) is None
    assert sorted(cur.deleted) == [50]


# ── storefront / export read the effective order ────────────────────────

def test_storefront_orders_images_by_sort_order():
    src = CATALOG_PY.read_text()
    assert "is_suppressed = FALSE" in src
    assert "publicly_visible_image_sql" in src
    assert "ORDER BY pi.sort_order" in src


def test_supplier_images_are_marked_and_not_deleted_on_import():
    src = (ROOT / "backend/app/imports/import_runner.py").read_text()
    body = src.split("def _upsert_images")[1]
    assert "DELETE FROM product_images WHERE product_id = %s AND is_supplier_image = TRUE" not in body, \
        "import must not wipe the whole supplier image set"
    assert "is_suppressed" in body and "sort_order" in body


# ── admin UI ────────────────────────────────────────────────────────────

def test_my_product_tab_shows_source_and_order():
    src = IMAGE_MANAGER_TSX.read_text()
    assert "Постачальник" in src and "Моє" in src
    assert "#{i + 1}" in src.replace(" ", "") or "#{i+1}" in src.replace(" ", "")
    assert "sort_order" in src or "persistOrder" in src


def test_my_product_tab_persists_drag_and_drop_order():
    src = IMAGE_MANAGER_TSX.read_text()
    assert "onDragStart" in src and "onDrop" in src
    assert "/images/order" in src


def test_supplier_tab_is_readonly():
    src = PAGE_TSX.read_text()
    tab = src.split("Зображення постачальника")[1].split("</Card>")[0]
    assert "draggable" not in tab
    assert "<input" not in tab
    assert "onClick" not in tab


def test_import_keeps_all_suppressed_images_suppressed():
    """If every image is hidden, import must not force a hidden one visible."""
    cur = FakeImageCursor([_img(1, A, 0, suppressed=True)])
    _import(cur, [A])
    assert cur.row(A)["is_suppressed"] is True
    assert cur.visible() == []
