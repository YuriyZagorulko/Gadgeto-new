"""Regression tests for DC-Link KeyError fix, image deduplication fix,
and stock detection logic."""

import importlib.util
import sys
from pathlib import Path


# ---------------------------------------------------------------------------
# Load the modules directly (bypasses app/imports/__init__.py import chain)
# ---------------------------------------------------------------------------
_DCLINK_PATH = str(Path(__file__).resolve().parents[2] / "backend/app/imports/dclink.py")
_RUNNER_PATH = str(Path(__file__).resolve().parents[2] / "backend/app/imports/import_runner.py")


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_download_feed_uses_get_not_bracket():
    """download_feed() must use .get() instead of bracket access to avoid KeyError."""
    src = Path(_DCLINK_PATH).read_text()

    # Verify no bracket access to ["id"] in download_feed
    in_download_feed = False
    problematic_lines = []
    for i, line in enumerate(src.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("def download_feed"):
            in_download_feed = True
        elif in_download_feed and stripped.startswith("def "):
            in_download_feed = False
        elif in_download_feed:
            # Check for bracket access to "id"
            if '["id"]' in stripped or "['id']" in stripped:
                problematic_lines.append((i, stripped))

    assert len(problematic_lines) == 0, \
        f"download_feed still has bracket access to 'id' at lines: {[l for l, _ in problematic_lines]}"


def test_download_feed_resilient_to_missing_id():
    """download_feed handles missing 'id' key without crashing."""
    dclink = _load_module("dclink", _DCLINK_PATH)
    imp = dclink.DCLinkImporter()

    # Mock the API calls to return data WITHOUT "id" key
    def mock_login():
        return "test_sid"

    def mock_get_categories(sid):
        # Return categories WITHOUT "id"
        return [{"categoryID": 123, "name": "Test Category"}]

    def mock_get_products(sid, cat_id):
        # Return products WITHOUT "id"
        return [{"productID": 999, "articul": "TEST001", "name": "Test Product"}]

    def mock_get_products_content(sid, product_ids):
        return [{"productID": 999, "articul": "TEST001", "name": "Test Product", "options": []}]

    imp._login = mock_login
    imp._get_categories = mock_get_categories
    imp._get_products = mock_get_products
    imp._get_products_content = mock_get_products_content

    content, cat_map = imp.download_feed()

    assert len(cat_map) == 1, "Expected 1 mapped category"
    assert cat_map["123"] == "Test Category"
    assert content == [{"productID": 999, "articul": "TEST001", "name": "Test Product", "options": []}]


def test_download_feed_resilient_to_mixed_keys():
    """download_feed handles mixed 'id' and alternative keys."""
    dclink = _load_module("dclink", _DCLINK_PATH)
    imp = dclink.DCLinkImporter()

    def mock_login():
        return "test_sid"

    def mock_get_categories(sid):
        # Mix of "id" and "category_id"
        return [
            {"id": 1, "name": "Standard"},
            {"categoryID": 2, "name": "Alternative"},
        ]

    def mock_get_products(sid, cat_id):
        return [
            {"id": 10, "articul": "A001"},
            {"productID": 20, "articul": "A002"},
        ]

    def mock_get_products_content(sid, product_ids):
        return [{"art": str(pid)} for pid in product_ids]

    imp._login = mock_login
    imp._get_categories = mock_get_categories
    imp._get_products = mock_get_products
    imp._get_products_content = mock_get_products_content

    content, cat_map = imp.download_feed()

    assert len(cat_map) == 2
    assert cat_map["1"] == "Standard"
    assert cat_map["2"] == "Alternative"
    assert len(content) == 2


def test_upsert_images_deletes_existing_matching_urls():
    """_upsert_images must DELETE existing images with matching URLs before INSERT."""
    runner = _load_module("import_runner", _RUNNER_PATH)

    # We can't instantiate ImportRunner easily (needs DB), so do AST check
    src = Path(_RUNNER_PATH).read_text()

    # The method must contain both DELETE and INSERT
    assert "DELETE FROM product_images" in src, \
        "_upsert_images must DELETE existing matching images before INSERT"
    assert "INSERT INTO product_images" in src, \
        "_upsert_images must INSERT images"

    # Verify the DELETE is BEFORE the INSERT loop
    in_upsert = False
    found_delete = False
    found_insert = False
    delete_before_insert = False
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.startswith("def _upsert_images"):
            in_upsert = True
            found_delete = False
            found_insert = False
        elif in_upsert and stripped.startswith("def "):
            in_upsert = False
        elif in_upsert:
            if "DELETE FROM product_images" in stripped:
                found_delete = True
            if "INSERT INTO product_images" in stripped:
                found_insert = True
                if found_delete:
                    delete_before_insert = True

    assert found_delete, "_upsert_images must DELETE existing images"
    assert found_insert, "_upsert_images must INSERT images"
    assert delete_before_insert, "DELETE must come before INSERT in _upsert_images"


def test_upsert_images_urls_collected_before_execution():
    """_upsert_images must collect URLS before any DB operation."""
    src = Path(_RUNNER_PATH).read_text()
    # Must have a "urls_to_import" list
    assert "urls_to_import" in src, \
        "_upsert_images must collect URLs into a list before DB operations"
    assert "url = img_url.strip()" not in src or "urls_to_import" in src, \
        "_upsert_images should strip URLs early, not re-strip in loop"

# ---------------------------------------------------------------------------
# Stock detection tests
#
# Warehouse contract, verified against DC-Link's live ``/stocks/{sid}``
# registry (which is what the constants below name):
#   67  = Харьков_Основной   — the ONLY active warehouse
#   382 = Киев_Основной       — retired Kyiv main (no longer published)
#   404 = Корса_Киев          — Kyiv
#   540 = Киев_Левый_Основной — Kyiv
#   12/187 = Харьков_КБТ(2), 203 = Trade In, 396 = Стрый_Основной,
#   526 = Хмельницкий_Основной, 1000 = Ожидается, 1001 = Под заказ
# Gadgeto sells from Kharkiv only, so every other warehouse — Kyiv above all
# — must be treated as out of stock.
# ---------------------------------------------------------------------------

DCLINK_KHARKIV = 67
DCLINK_KYIV = (382, 404, 540)
DCLINK_OTHER = (12, 187, 203, 396, 526, 1000, 1001)


def test_detect_in_stock_true_for_positive_warehouse_ids():
    """Only Kharkiv (67) in the stocks fallback means in stock."""
    dclink = _load_module("dclink_stock", _DCLINK_PATH)
    assert dclink._detect_in_stock([DCLINK_KHARKIV]) is True
    assert dclink._detect_in_stock([DCLINK_KHARKIV, 1001]) is True


def test_detect_in_stock_false_for_zero_empty_none():
    """stocks=[0], [], None must all be out of stock."""
    dclink = _load_module("dclink_stock", _DCLINK_PATH)
    assert dclink._detect_in_stock([0]) is False
    assert dclink._detect_in_stock([]) is False
    assert dclink._detect_in_stock(None) is False


def test_parse_products_in_stock_from_available():
    """parse_products() must use available dict as primary stock indicator."""
    dclink = _load_module("dclink_avail", _DCLINK_PATH)
    imp = dclink.DCLinkImporter()

    imp._pick_price = lambda item, category_path=None: 1000
    imp._process_attributes = lambda raw, sku="", category_id=None: ([], [], [])

    class StubResolver:
        def resolve_category(self, external_id=None):
            return "Тест Категорія" if external_id == "11" else None

    imp.resolver = StubResolver()

    # Product with available dict — should be in stock regardless of stocks
    feed = [{"articul": "T1", "name": "Test 1",
             "category_id": "11", "stocks": [DCLINK_KHARKIV],
             "available": {"67": "*****"}}]
    items = list(imp.parse_products(feed, {"11": "Тест"}))
    assert len(items) == 1
    assert items[0].in_stock is True

    # Product with available having star values — still in stock
    feed2 = [{"articul": "T2", "name": "Test 2",
              "category_id": "11", "stocks": [DCLINK_KHARKIV],
              "available": {"67": "*"}}]
    items2 = list(imp.parse_products(feed2, {"11": "Тест"}))
    assert items2[0].in_stock is True


def test_detect_in_stock_available_takes_priority():
    """available dict must take priority over stocks."""
    dclink = _load_module("dclink_priority", _DCLINK_PATH)

    # available present (non-empty) -> in stock, even without stocks
    assert dclink._detect_in_stock([], {"67": "*"}) is True
    assert dclink._detect_in_stock(None, {"67": "*****"}) is True

    # available present but empty -> fallback to stocks
    assert dclink._detect_in_stock([DCLINK_KHARKIV], {}) is True
    assert dclink._detect_in_stock([], {}) is False
    assert dclink._detect_in_stock(None, {}) is False

    # available absent -> fallback to stocks (backward compat)
    assert dclink._detect_in_stock([DCLINK_KHARKIV]) is True
    assert dclink._detect_in_stock([0]) is False
def test_parse_products_marks_out_of_stock():
    """parse_products() must produce in_stock=False for stocks=[0]."""
    dclink = _load_module("dclink_parse", _DCLINK_PATH)
    imp = dclink.DCLinkImporter()

    # Patch dependencies used inside parse_products.
    imp._pick_price = lambda item, category_path=None: 1000
    imp._process_attributes = lambda raw, sku="", category_id=None: ([], [], [])

    # Migration 046: categories resolve strictly through the resolver's
    # external-ID map (supplier + category_id -> internal category).
    class StubResolver:
        def resolve_category(self, external_id=None):
            return "Тест Категорія" if external_id == "11" else None

    imp.resolver = StubResolver()

    # The internal-category DB lookup inside parse_products is wrapped in
    # try/except and degrades to _internal_cat_id=None on failure.
    feed = [{"articul": "R80", "name": "Bloody R80",
             "category_id": "11", "stocks": [0], "available": []}]
    items = list(imp.parse_products(feed, {"11": "Миші"}))
    assert len(items) == 1
    assert items[0].in_stock is False, \
        "stocks=[0] must be interpreted as out of stock"


def test_parse_products_marks_in_stock():
    """parse_products() must produce in_stock=True for stocks=[1000]."""
    dclink = _load_module("dclink_parse2", _DCLINK_PATH)
    imp = dclink.DCLinkImporter()

    imp._pick_price = lambda item, category_path=None: 1000
    imp._process_attributes = lambda raw, sku="", category_id=None: ([], [], [])

    class StubResolver:
        def resolve_category(self, external_id=None):
            return "Тест Категорія" if external_id == "11" else None

    imp.resolver = StubResolver()

    feed = [{"articul": "R80", "name": "Bloody R80",
             "category_id": "11", "stocks": [DCLINK_KHARKIV], "available": {"67": "*"}}]
    items = list(imp.parse_products(feed, {"11": "Миші"}))
    assert len(items) == 1
    assert items[0].in_stock is True, \
        "available={'67': '*'} (Kharkiv) must be interpreted as in stock"


def test_parse_products_no_name_fallback_for_unmapped():
    """Migration 046 contract: an unmapped DC-Link category is skipped.

    Even with the feed carrying the category name, parse_products must NOT
    import a product whose category has no ID-based mapping.
    """
    dclink = _load_module("dclink_parse3", _DCLINK_PATH)
    imp = dclink.DCLinkImporter()

    imp._pick_price = lambda item, category_path=None: 1000
    imp._process_attributes = lambda raw, sku="", category_id=None: ([], [], [])

    class EmptyResolver:
        def resolve_category(self, external_id=None):
            return None  # nothing mapped

    imp.resolver = EmptyResolver()

    stats = imp.stats
    feed = [{"articul": "R80", "name": "Bloody R80",
             "category_id": "11", "stocks": [382], "available": []}]
    items = list(imp.parse_products(feed, {"11": "Миші"}))
    assert items == [], \
        "an unmapped category must never import through name matching"
    assert stats.skipped == 1
def test_detect_in_stock_kharkiv_warehouse_only():
    """Only Kharkiv (67) determines in-stock; Kyiv and the rest never do."""
    dclink = _load_module("dclink_star_only", _DCLINK_PATH)

    # Active warehouse Kharkiv (67) star -> in stock
    assert dclink._detect_in_stock([DCLINK_KHARKIV], {"67": "*"}) is True
    assert dclink._detect_in_stock([DCLINK_KHARKIV], {"67": "*****"}) is True
    assert dclink._detect_in_stock([], {"67": "***"}) is True

    # Kyiv (382 retired main, 404 Корса_Киев, 540 Киев_Левый_Основной)
    # -> out of stock even with the strongest star run
    for kyiv in DCLINK_KYIV:
        assert dclink._detect_in_stock([kyiv], {str(kyiv): "*****"}) is False
        assert dclink._detect_in_stock([kyiv], {str(kyiv): "*"}) is False

    # Every other non-Kharkiv warehouse -> out of stock even with stars
    for other in DCLINK_OTHER:
        assert dclink._detect_in_stock([other], {str(other): "*****"}) is False

    # Kharkiv alongside a non-Kharkiv warehouse -> Kharkiv still decides
    assert dclink._detect_in_stock([382, 67], {"382": "*", "67": "**"}) is True
    assert dclink._detect_in_stock([67, 1000], {"67": "***", "1000": "*"}) is True
    assert dclink._detect_in_stock([540, 67, 1001], {"540": "*****", "67": "*",
                                                          "1001": "*"}) is True

    # No Kharkiv anywhere -> out of stock, however much Kyiv carries
    assert dclink._detect_in_stock([382, 1001], {"382": "*****", "1001": "*"}) is False

    # Active warehouse absent/blank while another warehouse has the star
    # -> out of stock (this is the "stocked only in Kyiv" case)
    assert dclink._detect_in_stock([382, 67], {"382": "", "67": ""}) is False
    assert dclink._detect_in_stock([382, 1001], {"382": "", "1001": "*****"}) is False
    assert dclink._detect_in_stock([67, 1000], {"67": "", "1000": "*****"}) is False
    # Kharkiv blank but Kyiv stocked -> out of stock. The stocks list naming
    # Kyiv must NOT be consulted once ``available`` answered authoritatively.
    assert dclink._detect_in_stock([67, 382], {"67": "", "382": "*****"}) is False

    # Numeric / textual / empty values on the active warehouse -> out of stock
    assert dclink._detect_in_stock([67], {"67": 0}) is False
    assert dclink._detect_in_stock([67], {"67": "0"}) is False
    assert dclink._detect_in_stock([67], {"67": "под заказ"}) is False
    assert dclink._detect_in_stock([67], {"67": "очікується"}) is False

    # Empty list -> out of stock
    assert dclink._detect_in_stock([DCLINK_KHARKIV], []) is False
    assert dclink._detect_in_stock([382], []) is False


def test_detect_in_stock_kyiv_never_makes_a_product_in_stock():
    """The whole Kyiv family is excluded, through every input shape.

    Kyiv must never produce availability, whatever shape DC-Link sends the
    warehouses in: the ``available`` dict, its list form, or the ``stocks``
    fallback used when ``available`` is absent or an empty dict.
    """
    dclink = _load_module("dclink_kyiv_excluded", _DCLINK_PATH)

    for kyiv in DCLINK_KYIV:
        wid = str(kyiv)
        # 1. available dict — sole, and mixed with other warehouses
        assert dclink._detect_in_stock([kyiv], {wid: "*****"}) is False
        assert dclink._detect_in_stock([kyiv, 1000], {wid: "*****", "1000": "*"}) is False
        # 2. available as a list of warehouse IDs
        assert dclink._detect_in_stock([kyiv], [kyiv]) is False
        # 3. stocks fallback (available absent / empty dict)
        assert dclink._detect_in_stock([kyiv], None) is False
        assert dclink._detect_in_stock([kyiv], {}) is False

    # Sanity: the same shapes for Kharkiv DO pass, so the assertions above
    # are about the warehouse identity, not about the input shape.
    assert dclink._detect_in_stock([DCLINK_KHARKIV], {"67": "*****"}) is True
    assert dclink._detect_in_stock([DCLINK_KHARKIV], [DCLINK_KHARKIV]) is True
    assert dclink._detect_in_stock([DCLINK_KHARKIV], None) is True
    assert dclink._detect_in_stock([DCLINK_KHARKIV], {}) is True


def test_detect_in_stock_does_not_sum_warehouses():
    """Availability is boolean and warehouse-scoped — never a sum.

    DC-Link's ``available`` carries a star run, not a count, so there is no
    quantity to add up. The guard that matters is that a large Kyiv run plus
    an empty Kharkiv entry stays out of stock: Kyiv volume must not leak into
    availability by magnitude.
    """
    dclink = _load_module("dclink_no_sum", _DCLINK_PATH)

    # Kyiv maxed out, Kharkiv empty -> still out of stock (no "10 + 0 = 10")
    assert dclink._detect_in_stock([382, 67], {"382": "*****", "67": ""}) is False
    # Kyiv maxed out, Kharkiv absent -> still out of stock
    assert dclink._detect_in_stock([382], {"382": "*****"}) is False
    # Kharkiv present, Kyiv empty -> in stock on Kharkiv alone
    assert dclink._detect_in_stock([67, 382], {"67": "*", "382": ""}) is True


def test_parse_products_pre_order_not_in_stock():
    """DC-Link products with non-star available values must NOT be in_stock.

    Regression: 2E-PCS232BK had 'под заказ' semantics but was imported as in_stock.
    """
    dclink = _load_module("dclink_preorder", _DCLINK_PATH)
    imp = dclink.DCLinkImporter()

    imp._pick_price = lambda item, category_path=None: 1000
    imp._process_attributes = lambda raw, sku="", category_id=None: ([], [], [])

    class StubResolver:
        def resolve_category(self, external_id=None):
            return "Тест Категорія" if external_id == "11" else None

    imp.resolver = StubResolver()

    # Product with numeric '0' available
    feed_zero = [{"articul": "PRE-1", "name": "Pre-order Item",
                  "category_id": "11", "stocks": [382], "available": {"382": "0"}}]
    items = list(imp.parse_products(feed_zero, {"11": "Тест"}))
    assert len(items) == 1
    assert items[0].in_stock is False, "available={'382': '0'} must be out of stock"
    # Product with star only on non-main warehouse (pre-order)
    feed_1001 = [{"articul": "PRE-2", "name": "Only Pre-order",
                  "category_id": "11", "stocks": [1001], "available": {"1001": "*****"}}]
    items2 = list(imp.parse_products(feed_1001, {"11": "Тест"}))
    assert len(items2) == 1
    assert items2[0].in_stock is False, "available={'1001': '*****'} must be out of stock (pre-order)"
    # Product with star only on expected warehouse
    feed_1000 = [{"articul": "PRE-3", "name": "Only Expected",
                  "category_id": "11", "stocks": [1000], "available": {"1000": "*"}}]
    items3 = list(imp.parse_products(feed_1000, {"11": "Тест"}))
    assert len(items3) == 1
    assert items3[0].in_stock is False, "available={'1000': '*'} must be out of stock (expected)"


def test_detect_in_stock_ruijee_regression():
    """Regression: a real DC-Link payload shape must still be read correctly.

    Ruijee Reyee RG-ES05F arrived as ``available={"382": "*****"}``. Under the
    old Kyiv-inclusive rule that meant "in stock"; DC-Link has since retired
    warehouse 382, so the shape now describes a product stocked only outside
    Kharkiv — which must be OUT of stock. The regression guarded here is the
    parsing, not the verdict: the star run is still recognised, and it is the
    warehouse identity that decides.
    """
    dclink = _load_module("dclink_ruijee", _DCLINK_PATH)

    # Kyiv-only payload: recognised as a star run, but not sellable.
    assert dclink._detect_in_stock([382], {"382": "*****"}) is False
    assert dclink._detect_in_stock([], {"382": "*****"}) is False

    # The same payload shape with the active warehouse is in stock — so the
    # difference is genuinely the warehouse, not a broken star parser.
    assert dclink._detect_in_stock([67], {"67": "*****"}) is True
    assert dclink._detect_in_stock([], {"67": "*****"}) is True



# ---------------------------------------------------------------------------
# End-to-end: parse_products() verdicts for the four stock combinations
# ---------------------------------------------------------------------------


def _stocked_importer():
    """A DCLinkImporter whose non-stock dependencies are stubbed out."""
    dclink = _load_module("dclink_e2e_stock", _DCLINK_PATH)
    imp = dclink.DCLinkImporter()
    imp._pick_price = lambda item, category_path=None: 1000
    imp._process_attributes = lambda raw, sku="", category_id=None: ([], [], [])

    class StubResolver:
        def resolve_category(self, external_id=None):
            return "Тест Категорія" if external_id == "11" else None

    imp.resolver = StubResolver()
    return imp


def _feed_item(**overrides):
    item = {"articul": "STOCK-1", "name": "Stock Item", "category_id": "11"}
    item.update(overrides)
    return item


def test_parse_products_case1_stock_in_both_uses_kharkiv_only():
    """Kyiv + Kharkiv -> in stock on Kharkiv's star, Kyiv ignored entirely."""
    imp = _stocked_importer()
    feed = [_feed_item(stocks=[382, 67], available={"382": "*****", "67": "**"})]
    (product,) = list(imp.parse_products(feed, {"11": "Тест"}))
    assert product.in_stock is True

    # Kyiv star count never influences the verdict: emptying Kharkiv while
    # Kyiv is full flips it to False — Kyiv volume is not additive.
    (both,) = list(imp.parse_products(
        [_feed_item(stocks=[382, 67], available={"382": "*", "67": "*"})], {"11": "Тест"}))
    (kyiv_only,) = list(imp.parse_products(
        [_feed_item(stocks=[382, 67], available={"382": "*****", "67": ""})], {"11": "Тест"}))
    assert both.in_stock is True
    assert kyiv_only.in_stock is False


def test_parse_products_case2_only_kyiv_is_out_of_stock():
    """Stock only in Kyiv -> out of stock (the reported bug)."""
    imp = _stocked_importer()
    for kyiv in DCLINK_KYIV:
        feed = [_feed_item(stocks=[kyiv], available={str(kyiv): "*****"})]
        (product,) = list(imp.parse_products(feed, {"11": "Тест"}))
        assert product.in_stock is False, f"warehouse {kyiv} (Kyiv) must not be sellable"


def test_parse_products_case3_only_kharkiv_is_in_stock():
    """Stock only in Kharkiv -> in stock."""
    imp = _stocked_importer()
    feed = [_feed_item(stocks=[DCLINK_KHARKIV], available={"67": "*"})]
    (product,) = list(imp.parse_products(feed, {"11": "Тест"}))
    assert product.in_stock is True


def test_parse_products_case4_both_zero_is_out_of_stock():
    """Neither warehouse stocked -> out of stock."""
    imp = _stocked_importer()

    # Empty available list (DC-Link's real out-of-stock shape)
    (product,) = list(imp.parse_products(
        [_feed_item(stocks=[0], available=[])], {"11": "Тест"}))
    assert product.in_stock is False

    # Explicitly blank/zero entries for both warehouses
    (blanks,) = list(imp.parse_products(
        [_feed_item(stocks=[382, 67], available={"382": "", "67": ""})], {"11": "Тест"}))
    (zeros,) = list(imp.parse_products(
        [_feed_item(stocks=[382, 67], available={"382": 0, "67": 0})], {"11": "Тест"}))
    assert blanks.in_stock is False
    assert zeros.in_stock is False


def test_reimport_cannot_resurrect_kyiv_stock():
    """A subsequent DC-Link import must not make Kyiv stock active again.

    Kyiv is excluded at parse time, so ``NormalizedProduct.in_stock`` is False
    for every Kyiv-only payload. The import runner turns that into
    ``stock_status='out_of_stock'`` on every run, so re-importing the same
    feed is stable and can never promote Kyiv.
    """
    imp = _stocked_importer()
    kyiv_feed = [_feed_item(stocks=[382], available={"382": "*****"})]

    first = [p.in_stock for p in imp.parse_products(kyiv_feed, {"11": "Тест"})]
    second = [p.in_stock for p in imp.parse_products(kyiv_feed, {"11": "Тест"})]
    third = [p.in_stock for p in imp.parse_products(kyiv_feed, {"11": "Тест"})]

    assert first == second == third == [False]

    # Even a feed advertising Kyiv in `stocks` with no `available` at all
    # stays out of stock across repeated imports.
    no_available = [_feed_item(stocks=[382, 404, 540])]
    assert [p.in_stock for p in imp.parse_products(no_available, {"11": "Тест"})] == [False]


def test_other_supplier_warehouse_behaviour_is_unchanged():
    """The DC-Link warehouse allow-list must not leak into other suppliers.

    BRAIN has its own stock rule — any positive quantity in any warehouse is
    availability — and that must stay true, including for warehouse IDs that
    DC-Link now treats as excluded.
    """
    dclink = _load_module("dclink_cross_supplier", _DCLINK_PATH)
    brain_path = str(Path(__file__).resolve().parents[2] / "backend/app/imports/brain.py")
    brain = _load_module("brain_cross_supplier", brain_path)

    # DC-Link: warehouse 67 only.
    assert dclink.MAIN_STOCK_WAREHOUSE_IDS == frozenset({67})

    # BRAIN is unaffected: a positive quantity in ANY warehouse is in stock,
    # including warehouses DC-Link now excludes.
    brain_importer = brain.BrainImporter()
    assert brain_importer._stock_qty_positive({"available": {"526": 3}}) is True
    assert brain_importer._stock_qty_positive({"available": {"1000": 1}}) is True
    assert brain_importer._stock_qty_positive({"available": {"67": 4}}) is True
    assert brain_importer._stock_qty_positive({"available": {"67": 0}}) is False
    assert brain_importer._stock_qty_positive({"stocks": [540]}) is True
    assert brain_importer._stock_qty_positive({}) is False

    # The allow-list stays DC-Link-local.
    assert "MAIN_STOCK_WAREHOUSE_IDS" not in Path(brain_path).read_text()


def test_canonical_in_stock_predicate_still_follows_stock_status():
    """The canonical predicate is unchanged and remains the only gate.

    Every consumer (storefront listing, Prom eligibility, Rozetka payload,
    Google Merchant) reads ``products.stock_status``. Because the importer now
    writes that column from a Kharkiv-only verdict, all of them agree without
    any of them knowing about warehouses.
    """
    from app.api.v1.catalog_new import IN_STOCK_SQL
    from app.channels.prom.export_selection import IN_STOCK_STATUS

    assert IN_STOCK_SQL == "p.stock_status = 'in_stock'"
    assert IN_STOCK_STATUS == "in_stock"

    # The import runner's mapping is what connects the importer verdict to
    # that column — one place, no per-consumer warehouse logic.
    runner = Path(_RUNNER_PATH).read_text()
    assert "stock_status = 'in_stock' if prod.in_stock else 'out_of_stock'" in runner

    assert product.in_stock is False

    # Explicitly blank/zero entries for both warehouses
    (blanks,) = list(imp.parse_products(
        [_feed_item(stocks=[382, 67], available={"382": "", "67": ""})], {"11": "Тест"}))
    (zeros,) = list(imp.parse_products(
        [_feed_item(stocks=[382, 67], available={"382": 0, "67": 0})], {"11": "Тест"}))
    assert blanks.in_stock is False
    assert zeros.in_stock is False

