"""YUGCONTRACT image quality filter: the 200x200 ``photo`` preview must never
be imported when the feed also carries the full-size ``photo_b`` rendition.

Discovered format (measured on the live price feed and by downloading the
files — see ``app.imports.yugcontract._collect_images``):

    photo   -> .../fileslibrary/products/1806746/3385671.JPG
               200x200, 10 KB     <- low-quality preview, always listed first
    photo_b -> .../fileslibrary/products/1806746/3385668.JPG
               1000x1022, 150 KB <- same photo, full size ("_b" = "big")

Both URLs sit in the SAME ``/products/<dir>/`` folder and their numeric file
IDs differ by only 2-3.  Across the whole catalog every product has exactly
one preview and one full-size URL, i.e. the two fields are parallel lists of
the same photos.

Cases covered: A (preview + full-size), B (several photos, each paired), C
(only genuinely different full-size photos), D (single full-size), E (no
image), F (duplicate URLs), G (ordering / primary image), plus the end-to-end
``_upsert_images`` behaviour on a real stored preview row.

No network and no database: pure unit tests over the parsing function plus one
offline run of the real ``ImportRunner._upsert_images`` against a fake cursor.
"""

from app.imports.import_runner import ImportRunner
from app.imports.yugcontract import _collect_images, _split_image_field
from app.imports.yugcontract_content_import import (
    _write_product_images,
    collect_pictures,
)

# Real URLs from the reported product (id 134180) and its family.
PREVIEW = "https://b2b.yugcontract.ua/fileslibrary/products/1806746/3385671.JPG"
FULLSIZE = "https://b2b.yugcontract.ua/fileslibrary/products/1806746/3385668.JPG"

PREVIEW_B = "https://b2b.yugcontract.ua/fileslibrary/products/1813009/3571365.JPG"
FULLSIZE_B = "https://b2b.yugcontract.ua/fileslibrary/products/1813009/3571362.JPG"

PREVIEW_C = "https://b2b.yugcontract.ua/fileslibrary/products/994337/1396195.jpg"
FULLSIZE_C = "https://b2b.yugcontract.ua/fileslibrary/products/994337/1396193.jpg"

# Genuinely different photos (different product folders).
OTHER_1 = "https://b2b.yugcontract.ua/fileslibrary/products/111111/100001.jpg"
OTHER_2 = "https://b2b.yugcontract.ua/fileslibrary/products/111111/100002.jpg"
OTHER_3 = "https://b2b.yugcontract.ua/fileslibrary/products/111111/100003.jpg"


# --------------------------------------------------------------------- Case A
class TestCaseAPreviewPlusFullSize:
    """A preview + its full-size rendition -> keep ONLY the full-size URL."""

    def test_preview_is_dropped(self):
        assert _collect_images({"photo": PREVIEW, "photo_b": FULLSIZE}) == [FULLSIZE]

    def test_result_has_no_preview_at_all(self):
        result = _collect_images({"photo": PREVIEW, "photo_b": FULLSIZE})
        assert PREVIEW not in result
        assert len(result) == 1

    def test_order_independent_parsing(self):
        """Dict key order must not decide which rendition wins."""
        assert _collect_images({"photo_b": FULLSIZE, "photo": PREVIEW}) == [FULLSIZE]

    def test_realistic_example_product(self):
        """The reported product: 3571365.JPG (preview) + 3571362.JPG (full)."""
        result = _collect_images({"photo": PREVIEW_B, "photo_b": FULLSIZE_B})
        assert result == [FULLSIZE_B]
        assert PREVIEW_B not in result


# --------------------------------------------------------------------- Case B
class TestCaseBMultiplePhotosEachPaired:
    """Several photos, each with a preview + a full-size -> all full-size kept."""

    def test_all_previews_dropped_all_fullsize_kept(self):
        item = {
            "photo": f"{PREVIEW},{PREVIEW_B},{PREVIEW_C}",
            "photo_b": f"{FULLSIZE},{FULLSIZE_B},{FULLSIZE_C}",
        }
        assert _collect_images(item) == [FULLSIZE, FULLSIZE_B, FULLSIZE_C]

    def test_list_shape_is_supported(self):
        item = {"photo": [PREVIEW, PREVIEW_B], "photo_b": [FULLSIZE, FULLSIZE_B]}
        assert _collect_images(item) == [FULLSIZE, FULLSIZE_B]

    def test_mixed_fullsize_and_paired(self):
        """A preview with no full-size partner is KEPT, not dropped."""
        item = {"photo": f"{PREVIEW},{PREVIEW_B}", "photo_b": FULLSIZE}
        result = _collect_images(item)
        assert result == [FULLSIZE, PREVIEW_B]
        assert PREVIEW not in result


# --------------------------------------------------------------------- Case C
class TestCaseCDifferentPhotosAllRemain:
    """Genuinely different photos must all survive — not one image per product."""

    def test_three_distinct_fullsize_photos_remain(self):
        item = {"photo": "", "photo_b": f"{OTHER_1},{OTHER_2},{OTHER_3}"}
        assert _collect_images(item) == [OTHER_1, OTHER_2, OTHER_3]

    def test_three_distinct_photos_with_previews_keep_all_fullsize(self):
        item = {
            "photo": f"{PREVIEW},{PREVIEW_B},{PREVIEW_C}",
            "photo_b": f"{OTHER_1},{OTHER_2},{OTHER_3}",
        }
        result = _collect_images(item)
        assert result == [OTHER_1, OTHER_2, OTHER_3]
        assert len(result) == 3

    def test_more_than_two_images_are_not_collapsed(self):
        item = {"photo": PREVIEW, "photo_b": f"{OTHER_1},{OTHER_2},{OTHER_3}"}
        assert _collect_images(item) == [OTHER_1, OTHER_2, OTHER_3]


# --------------------------------------------------------------------- Case D
class TestCaseDSingleFullSize:
    """A lone valid full-size image is returned unchanged."""

    def test_single_fullsize_only(self):
        assert _collect_images({"photo_b": FULLSIZE}) == [FULLSIZE]

    def test_single_preview_only_is_kept_not_lost(self):
        """No full-size counterpart -> keep the preview (never an imageless product)."""
        assert _collect_images({"photo": PREVIEW}) == [PREVIEW]

    def test_list_shape_single(self):
        assert _collect_images({"photo_b": [FULLSIZE]}) == [FULLSIZE]


# --------------------------------------------------------------------- Case E
class TestCaseENoImage:
    """No-image behaviour is unchanged."""

    def test_empty_item(self):
        assert _collect_images({}) == []

    def test_empty_strings(self):
        assert _collect_images({"photo": "", "photo_b": ""}) == []

    def test_none_values(self):
        assert _collect_images({"photo": None, "photo_b": None}) == []

    def test_non_url_values_are_ignored(self):
        item = {"photo": "not-a-url", "photo_b": "also-not-a-url"}
        assert _collect_images(item) == []


# --------------------------------------------------------------------- Case F
class TestCaseFDuplicates:
    """Existing deduplication still works."""

    def test_repeated_url_in_one_field(self):
        assert _collect_images({"photo": f"{PREVIEW},{PREVIEW}"}) == [PREVIEW]

    def test_repeated_fullsize_url(self):
        item = {"photo_b": f"{FULLSIZE},{FULLSIZE},{FULLSIZE}"}
        assert _collect_images(item) == [FULLSIZE]

    def test_duplicate_preview_does_not_defeat_filtering(self):
        item = {"photo": f"{PREVIEW},{PREVIEW}", "photo_b": FULLSIZE}
        assert _collect_images(item) == [FULLSIZE]

    def test_whitespace_is_stripped_before_dedup(self):
        item = {"photo_b": f" {FULLSIZE} , {FULLSIZE} "}
        assert _collect_images(item) == [FULLSIZE]


# --------------------------------------------------------------------- Case G
class TestCaseGOrdering:
    """Filtering must not promote the wrong image to the primary position."""

    def test_fullsize_takes_the_photos_original_position(self):
        """First photo -> first stored image, so the primary is the good one."""
        item = {
            "photo": f"{PREVIEW},{PREVIEW_B}",
            "photo_b": f"{FULLSIZE},{FULLSIZE_B}",
        }
        assert _collect_images(item)[0] == FULLSIZE

    def test_feed_order_of_fullsize_preserved(self):
        item = {"photo_b": f"{OTHER_3},{OTHER_1},{OTHER_2}"}
        assert _collect_images(item) == [OTHER_3, OTHER_1, OTHER_2]

    def test_supplier_order_matches_the_fullsize_list_exactly(self):
        """The runner's supplier_sort_order must equal the photo_b feed order."""
        item = {"photo": f"{PREVIEW},{PREVIEW_B}", "photo_b": f"{OTHER_1},{OTHER_2}"}
        assert _collect_images(item) == list(item["photo_b"].split(","))


# ---------------------------------------------------------- helper / edge cases
class TestSplitImageField:
    def test_splits_comma_separated(self):
        assert _split_image_field(f"{OTHER_1},{OTHER_2}") == [OTHER_1, OTHER_2]

    def test_keeps_tuple_and_list(self):
        assert _split_image_field((OTHER_1,)) == [OTHER_1]
        assert _split_image_field([OTHER_1, OTHER_2]) == [OTHER_1, OTHER_2]

    def test_rejects_non_http(self):
        assert _split_image_field("/local/path.jpg") == []
        assert _split_image_field("ftp://host/a.jpg") == []

    def test_empty_entries_dropped(self):
        assert _split_image_field(f",{OTHER_1},,") == [OTHER_1]


# ------------------------------------------------------- end-to-end persistence
class _FakeCursor:
    """Enough of product_images for the real ImportRunner._upsert_images."""

    def __init__(self, rows):
        self.rows = [dict(r) for r in rows]
        self._next = max([r["id"] for r in self.rows], default=0) + 1
        self._pending = []

    def fetchall(self):
        out, self._pending = self._pending, []
        return out

    def fetchone(self):
        out, self._pending = self._pending, []
        return out[0] if out else None

    def execute(self, sql, params=None):
        s = " ".join(str(sql).split())
        u = s.upper()
        if "FROM PRODUCT_IMAGES" in u and "SELECT" in u and "PATH" in u:
            self._pending = [dict(r) for r in self._sorted()]
        elif u.startswith("SELECT ID, URL, MEDIA_ID"):
            self._pending = [dict(r) for r in self._sorted()]
        elif u.startswith("DELETE FROM PRODUCT_IMAGES WHERE ID = ANY"):
            ids = set(params[0])
            self.rows = [r for r in self.rows if r["id"] not in ids]
            self._pending = []
        elif u.startswith("INSERT INTO PRODUCT_IMAGES (PRODUCT_ID, URL, PATH, MEDIA_ID"):
            product_id, url, path, media_id, sort_order, supplier_sort_order = params
            self.rows.append({
                "id": self._next, "product_id": product_id, "url": url, "path": path,
                "media_id": media_id, "sort_order": sort_order,
                "is_primary": False, "is_supplier_image": True,
                "is_suppressed": False, "supplier_sort_order": supplier_sort_order,
            })
            self._next += 1
            self._pending = []
        elif u.startswith("INSERT INTO PRODUCT_IMAGES (PRODUCT_ID, URL, MEDIA_ID"):
            product_id, url, media_id, sort_order, supplier_sort_order = params
            self.rows.append({
                "id": self._next, "product_id": product_id, "url": url,
                "media_id": media_id, "sort_order": sort_order,
                "is_primary": False, "is_supplier_image": True,
                "is_suppressed": False, "supplier_sort_order": supplier_sort_order,
            })
            self._next += 1
            self._pending = []
        elif u.startswith("SELECT COUNT(*) AS CNT"):
            self._pending = [{"cnt": len(
                [r for r in self.rows if r["is_primary"] and not r["is_suppressed"]])}]
        elif u.startswith("UPDATE PRODUCT_IMAGES SET IS_PRIMARY=FALSE"):
            for r in self.rows:
                r["is_primary"] = False
        elif u.startswith("UPDATE PRODUCT_IMAGES SET IS_PRIMARY=TRUE WHERE ID"):
            for r in self._sorted():
                if not r["is_suppressed"]:
                    r["is_primary"] = True
                    break
        else:  # url/media_id and supplier_sort_order updates: not asserted here
            self._pending = []

    def _sorted(self):
        return sorted(self.rows, key=lambda r: (r["sort_order"], r["id"]))

    def urls(self):
        return [r["url"] for r in self._sorted()]


def _runner():
    runner = ImportRunner(supplier_id=5, supplier_code="yugcontract", job_id=1)
    runner.image_storage_mode = "supplier_url"
    return runner


def _row(row_id, url, sort_order, supplier=True, primary=False):
    return {"id": row_id, "product_id": 134180, "url": url, "media_id": None,
            "sort_order": sort_order, "is_primary": primary,
            "is_supplier_image": supplier, "is_suppressed": False,
            "supplier_sort_order": sort_order}


class TestFreshImportReplacesStoredPreview:
    """A fresh import drops the already-stored preview row (no cleanup job)."""

    def test_stored_preview_removed_and_fullsize_kept(self):
        """Reproduces the real product 134180 state: preview primary + fullsize."""
        cur = _FakeCursor([
            _row(1492732, PREVIEW_B, 0, primary=True),
            _row(1492733, FULLSIZE_B, 1),
        ])
        _runner()._upsert_images(
            cur, 134180,
            _collect_images({"photo": PREVIEW_B, "photo_b": FULLSIZE_B}))

        assert cur.urls() == [FULLSIZE_B]
        assert PREVIEW_B not in cur.urls()
        # The surviving full-size image is the primary one.
        assert [r for r in cur.rows if r["is_primary"]][0]["url"] == FULLSIZE_B

    def test_preview_only_product_becomes_single_fullsize(self):
        cur = _FakeCursor([_row(1, PREVIEW_B, 0, primary=True)])
        _runner()._upsert_images(
            cur, 134180,
            _collect_images({"photo": PREVIEW_B, "photo_b": FULLSIZE_B}))

        assert cur.urls() == [FULLSIZE_B]
        assert [r for r in cur.rows if r["is_primary"]][0]["url"] == FULLSIZE_B

    def test_manual_image_is_never_removed(self):
        """Admin-uploaded rows are not supplier images and must survive."""
        cur = _FakeCursor([
            _row(1, OTHER_1, 0, supplier=False, primary=True),
            _row(2, PREVIEW_B, 1),
            _row(3, FULLSIZE_B, 2),
        ])
        _runner()._upsert_images(cur, 134180, [FULLSIZE_B])

        assert OTHER_1 in cur.urls()        # manual row kept
        assert PREVIEW_B not in cur.urls()  # stale preview removed
        assert FULLSIZE_B in cur.urls()

    def test_two_different_fullsize_photos_are_both_kept(self):
        cur = _FakeCursor([_row(1, PREVIEW_B, 0, primary=True)])
        _runner()._upsert_images(cur, 134180, [OTHER_1, OTHER_2])

        assert OTHER_1 in cur.urls()
        assert OTHER_2 in cur.urls()
        assert PREVIEW_B not in cur.urls()

    def test_no_image_in_feed_leaves_existing_rows_untouched(self):
        """Case E end-to-end: the runner must not wipe images on an empty feed."""
        cur = _FakeCursor([_row(1, PREVIEW_B, 0, primary=True)])
        _runner()._upsert_images(cur, 134180, _collect_images({}))

        assert cur.urls() == [PREVIEW_B]



class TestSupplierScope:
    """The rule is YUGCONTRACT-only; other suppliers and the runner are untouched."""

    def test_other_suppliers_untouched(self):
        """ERC keeps its own image collector; no shared helper leaked into it."""
        import inspect

        from app.imports import erc

        src = inspect.getsource(erc)
        assert "_split_image_field" not in src
        assert "photo_b" not in src

    def test_shared_import_runner_has_no_supplier_specific_image_rule(self):
        """The dedup/ordering logic in the runner stays supplier-agnostic."""
        from pathlib import Path

        text = (Path(__file__).resolve().parents[1]
                / "app/imports/import_runner.py").read_text()
        assert "photo_b" not in text
        assert "yugcontract" not in text.lower()
        assert "_split_image_field" not in text
        # Sanity: the runner is still the shared entry point for every supplier.
        assert "def _upsert_images" in text
        assert ImportRunner is not None


# =============================================================================
# REGRESSION: the "only one image" defect
# =============================================================================
#
# Symptom: YUGCONTRACT products showed a single image even though the supplier
# publishes several.
#
# Root cause (measured live, not inferred): the PRICE feed publishes exactly ONE
# image per product — ``photo`` (200x200 preview) and ``photo_b`` (the same
# picture at full size).  Across 4,590 sampled products, 0 publish more than one
# photo, so the price feed can only ever yield a single stored image.  The real
# gallery lives in the CONTENT feed's ``goods[].pictures[]`` (4 URLs for the
# reported TP-Link Archer AX53, up to 22 elsewhere), and the content import read
# only ``params[]`` — ``pictures[]`` was never consumed, so 3 of 4 legitimate
# images never reached the database.
#
# The fix writes ``pictures[]`` through the SHARED ``_upsert_images``, so the
# earlier preview/full-size fix above stays in force and the other suppliers are
# untouched.  These tests pin the behaviour through the real runner.
#
# Real URLs from the reported product, products.id = 129966, supplier id 6799368.
AX53_DIR = "https://b2b.yugcontract.ua/fileslibrary/products/1796679/"
AX53_MAIN = AX53_DIR + "3095722.jpg"     # 907x598   — pictures[0] == photo_b
AX53_2 = AX53_DIR + "3095727.jpg"        # 910x722
AX53_3 = AX53_DIR + "3095737.jpg"        # 1000x1000
AX53_4 = AX53_DIR + "3095732.jpg"        # 934x623
AX53_PREVIEW = AX53_DIR + "3095725.jpg"  # 200x200, 6 KB — the low-quality dup

#: The exact supplier payload for product 6799368, verbatim.
AX53_PICTURES = [AX53_MAIN, AX53_2, AX53_3, AX53_4]


class _ConfigCursor(_FakeCursor):
    """A _FakeCursor that also answers the suppliers.config_json lookup."""

    def execute(self, sql, params=None):
        s = " ".join(str(sql).split())
        if s.upper().startswith("SELECT CONFIG_JSON FROM SUPPLIERS"):
            self._pending = [{"config_json": None}]
            return
        super().execute(sql, params)

class TestReportedProductKeepsAllFourImages:
    """Requirement 1 — 4 legitimate images -> all 4 are retained."""

    def test_four_legitimate_images_are_all_kept(self):
        cur = _ConfigCursor([])
        _write_product_images(cur, 129966, collect_pictures(
            {"pictures": AX53_PICTURES}))

        assert cur.urls() == AX53_PICTURES
        assert len(cur.urls()) == 4

    def test_gallery_is_never_collapsed_to_one_image(self):
        """The defect itself: N in the feed must become N stored rows."""
        for count in (2, 3, 4, 5, 6):
            pictures = [AX53_MAIN, AX53_2, AX53_3, AX53_4,
                        OTHER_1, OTHER_2][:count]
            cur = _ConfigCursor([])
            _write_product_images(cur, 1, collect_pictures({"pictures": pictures}))
            assert len(cur.urls()) == count, count

    def test_supplier_feed_order_is_preserved(self):
        cur = _ConfigCursor([])
        _write_product_images(cur, 129966, collect_pictures(
            {"pictures": AX53_PICTURES}))
        assert cur.urls()[0] == AX53_MAIN

    def test_first_image_becomes_primary(self):
        cur = _ConfigCursor([])
        _write_product_images(cur, 129966, collect_pictures(
            {"pictures": AX53_PICTURES}))
        primary = [r for r in cur.rows if r["is_primary"]]
        assert len(primary) == 1
        assert primary[0]["url"] == AX53_MAIN


class TestLowQualityDuplicateStaysRemoved:
    """Requirement 6 — the previous low-quality-image fix must not regress."""

    def test_content_gallery_alone_never_contains_the_preview(self):
        """The real supplier ``pictures[]`` carries only full-size renditions.

        Measured on the live feed: the 200x200 ``photo`` preview appears in
        ``pictures[]`` 0 times in 4,582 products, so consuming the content
        gallery cannot reintroduce the low-quality duplicate that the price
        pass drops.  This pins that contract instead of assuming a filter the
        collector does not (and must not) implement.
        """
        pictures = collect_pictures({"pictures": AX53_PICTURES})
        assert AX53_PREVIEW not in pictures
        assert pictures == AX53_PICTURES

    def test_stored_row_is_reused_and_missing_images_are_added(self):
        """The real DB state of 129966: one stored full-size row, then 4 arrive.

        The stored full-size image keeps its identity and the three missing
        legitimate images are added; the preview never comes back.
        """
        cur = _ConfigCursor([_row(1484567, AX53_MAIN, 1, primary=True)])
        _write_product_images(cur, 129966, collect_pictures(
            {"pictures": AX53_PICTURES}))

        assert cur.urls() == AX53_PICTURES
        assert AX53_PREVIEW not in cur.urls()
        # The pre-existing row was reused, not duplicated.
        assert [r for r in cur.rows if r["url"] == AX53_MAIN][0]["id"] == 1484567

    def test_price_feed_preview_is_still_filtered_before_storage(self):
        """End-to-end: price photo + photo_b + content pictures -> 4 images."""
        merged = _collect_images({"photo": AX53_PREVIEW, "photo_b": AX53_MAIN})
        merged += [u for u in collect_pictures({"pictures": AX53_PICTURES})
                   if u not in merged]

        assert merged == AX53_PICTURES
        assert AX53_PREVIEW not in merged


class TestIdempotentReimport:
    """Requirement 4 — re-import must be idempotent."""

    def test_second_import_adds_no_duplicate_rows(self):
        cur = _ConfigCursor([])
        pictures = collect_pictures({"pictures": AX53_PICTURES})

        _write_product_images(cur, 129966, pictures)
        first = list(cur.urls())
        _write_product_images(cur, 129966, pictures)
        second = list(cur.urls())

        assert first == second == AX53_PICTURES
        assert len(cur.rows) == 4

    def test_gallery_shrinking_retires_only_vanished_rows(self):
        cur = _ConfigCursor([])
        _write_product_images(cur, 129966,
                              collect_pictures({"pictures": AX53_PICTURES}))
        _write_product_images(cur, 129966,
                              collect_pictures({"pictures": [AX53_MAIN, AX53_2]}))

        assert cur.urls() == [AX53_MAIN, AX53_2]

    def test_admin_suppression_survives_a_reimport(self):
        cur = _ConfigCursor([])
        _write_product_images(cur, 1, collect_pictures(
            {"pictures": [AX53_MAIN, AX53_2, AX53_3]}))
        for row in cur.rows:
            if row["url"] == AX53_3:
                row["is_suppressed"] = True
        before = [(r["url"], r["is_suppressed"]) for r in cur._sorted()]

        _write_product_images(cur, 1, collect_pictures(
            {"pictures": [AX53_MAIN, AX53_2, AX53_3]}))

        assert [(r["url"], r["is_suppressed"]) for r in cur._sorted()] == before

    def test_manual_admin_image_is_never_removed(self):
        cur = _ConfigCursor([_row(1, OTHER_1, 0, supplier=False, primary=True)])
        _write_product_images(cur, 1, collect_pictures(
            {"pictures": AX53_PICTURES}))

        assert OTHER_1 in cur.urls()
        assert len(cur.urls()) == 5


class TestCollectPicturesShapes:
    """``pictures[]`` shape tolerance and URL hygiene."""

    def test_absent_or_empty_values_yield_no_images(self):
        assert collect_pictures({}) == []
        assert collect_pictures({"pictures": None}) == []
        assert collect_pictures({"pictures": []}) == []
        assert collect_pictures({"pictures": ""}) == []
        assert collect_pictures(None) == []

    def test_single_string_and_comma_separated_are_accepted(self):
        assert collect_pictures({"pictures": AX53_MAIN}) == [AX53_MAIN]
        assert collect_pictures(
            {"pictures": f"{AX53_MAIN},{AX53_2}"}) == [AX53_MAIN, AX53_2]

    def test_duplicates_are_collapsed_preserving_first_position(self):
        assert collect_pictures(
            {"pictures": [AX53_2, AX53_MAIN, AX53_2]}) == [AX53_2, AX53_MAIN]

    def test_non_http_entries_are_ignored(self):
        assert collect_pictures(
            {"pictures": ["/local/a.jpg", "ftp://h/b.jpg", AX53_MAIN]}) == [AX53_MAIN]

    def test_whitespace_is_stripped(self):
        assert collect_pictures(
            {"pictures": f"  {AX53_MAIN}  "}) == [AX53_MAIN]


class TestOtherSuppliersUnaffected:
    """Requirement 5 — the change is YUGCONTRACT-only."""

    def test_no_other_supplier_file_was_touched(self):
        """The change is confined to the YUGCONTRACT content import.

        ``erc.py`` legitimately reads its own ``pictures`` key and did so long
        before this change, so the invariant is not "no file mentions pictures"
        but "no other supplier's behaviour was modified".
        """
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        imports = root / "app" / "imports"
        for name in ("erc.py", "dclink.py", "itlink.py", "brain.py",
                     "erc_content_import.py", "import_runner.py",
                     "importer_service.py", "yugcontract.py"):
            text = (imports / name).read_text()
            # No other importer may adopt the YUGCONTRACT content gallery.
            assert "collect_pictures" not in text, name
            assert "_write_product_images" not in text, name

    def test_erc_keeps_its_own_pictures_key(self):
        """ERC's independent image collection is untouched by this fix."""
        from app.imports import erc

        import inspect
        src = inspect.getsource(erc)
        assert '"pictures"' in src
        assert "collect_pictures" not in src

    def test_shared_runner_still_has_no_supplier_specific_image_rule(self):
        from pathlib import Path

        text = (Path(__file__).resolve().parents[1]
                / "app/imports/import_runner.py").read_text()
        assert "yugcontract" not in text.lower()
        assert "pictures" not in text.lower()

    def test_content_module_delegates_instead_of_reimplementing(self):
        """No second, divergent image-persistence implementation."""
        import inspect

        from app.imports import yugcontract_content_import as mod

        src = inspect.getsource(mod)
        assert "runner._upsert_images(cur, product_id, list(pictures))" in src
        assert "INSERT INTO product_images" not in src
        assert "DELETE FROM product_images" not in src


class TestMalformedPayloadNeverDeletesImages:
    """A failed/garbled pass must not be able to wipe a product's gallery."""

    def test_malformed_good_is_skipped_before_the_image_write(self):
        """The ``authoritative`` guard precedes the gallery write.

        ``resolve_good`` marks a payload malformed when ``params`` is not a
        list; the loop ``continue``s on that before images are touched, so a
        structurally broken response can never delete stored images.
        """
        import ast
        import inspect

        from app.imports import yugcontract_content_import as mod

        tree = ast.parse(inspect.getsource(mod.import_content))
        guard = call = None
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and "authoritative" in ast.dump(node.test):
                guard = node
            if (isinstance(node, ast.Call)
                    and getattr(node.func, "id", "") == "collect_pictures"):
                call = node
        assert guard is not None and call is not None
        assert guard.lineno < call.lineno, (
            "the authoritative guard must come before the image write")

    def test_malformed_good_resolves_as_non_authoritative(self):
        from app.imports.yugcontract_content_import import resolve_good

        resolver = type("R", (), {"resolve_attribute": lambda *a: None,
                                  "resolve_value": lambda *a: None})()
        # params is not a list -> malformed -> no writes at all
        resolved = resolve_good(resolver, {"id": "1", "params": "oops",
                                           "pictures": [AX53_MAIN]}, 1)
        assert resolved.authoritative is False
        assert resolved.rows == []


class TestSingleAndEmptyGalleries:
    """Requirement 3 — 1 image -> 1; and no image never destroys anything."""

    def test_single_image_stays_a_single_image(self):
        cur = _ConfigCursor([])
        _write_product_images(cur, 1, collect_pictures(
            {"pictures": [AX53_MAIN]}))
        assert cur.urls() == [AX53_MAIN]

    def test_no_pictures_leaves_existing_rows_untouched(self):
        cur = _ConfigCursor([_row(1, AX53_MAIN, 0, primary=True)])
        _write_product_images(cur, 1, collect_pictures({}))
        assert cur.urls() == [AX53_MAIN]

    def test_empty_pictures_list_is_not_destructive(self):
        cur = _ConfigCursor([_row(1, AX53_MAIN, 0, primary=True)])
        _write_product_images(cur, 1, collect_pictures({"pictures": []}))
        assert cur.urls() == [AX53_MAIN]



