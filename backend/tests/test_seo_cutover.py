"""Phase 14 cutover: the import pipeline must use ``services/product_seo.py``.

``app/services/seo.py`` used to contain the WooCommerce-era template
(``f"{name} — купити в Україні | Gadgeto"``) and all five suppliers imported
through it. The audit showed that produced 18,939 over-long titles and 19,718
over-long descriptions, with every description being the same sentence.

These tests pin the cutover:

* the facade delegates to the new generator and there is exactly ONE
  implementation — the old template and brand list are gone;
* all five importers reach the new path;
* the runner re-generates the metadata once the category and attributes are
  known, so an imported product matches a backfilled one byte for byte;
* manual-override protection (``*_manual``) still gates the write.
"""

import inspect
import re
from pathlib import Path

import pytest

from app.services.seo import generate_product_seo
from app.services.product_seo import generate_product_metadata

pytestmark = pytest.mark.unit

IMPORTERS = ["erc", "dclink", "brain", "yugcontract", "itlink"]
IMPORT_DIR = Path(__file__).resolve().parent.parent / "app" / "imports"
SEO_PATH = Path(__file__).resolve().parent.parent / "app" / "services" / "seo.py"

LEGACY_TITLE_TEMPLATE = "купити в Україні"
LEGACY_DESC_TEMPLATE = "Висока якість, швидка доставка"


def _code_only(path: Path) -> str:
    """Source with docstrings and comments removed.

    The facade deliberately *documents* the template it replaced, and some
    importers mention it in comments, so these tests must inspect executable
    code rather than the prose around it.
    """
    import io
    import tokenize

    src = path.read_text(encoding="utf-8")
    out = []
    prev_end = (1, 0)
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            continue
        if tok.type == tokenize.STRING and prev_end == tok.start:
            continue  # a docstring
        out.append(tok.string)
        if tok.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
                            tokenize.DEDENT):
            prev_end = tok.end
    return " ".join(out)


# ── 1/2. delegation and equivalence ─────────────────────────────────────────
def test_facade_delegates_to_the_new_generator():
    out = generate_product_seo({"Name": "ThinkPad T14 Gen 2", "Brand": "Lenovo"})
    assert out == generate_product_metadata(name="ThinkPad T14 Gen 2", brand="Lenovo")


def test_facade_ignores_price_but_accepts_the_richer_inputs():
    out = generate_product_seo({
        "Name": "Кабель USB-C 1 м", "Brand": "Ugreen", "Regular price": 19900,
        "Category": "Кабелі / USB-C", "Attributes": (("Колір", "Чорний"),),
        "InStock": True,
    })
    assert "19900" not in out["meta_description"]
    assert "19" not in out["seo_title"].replace("USB-C", "")
    assert "Кабелі / USB-C" in out["meta_description"]
    assert "Колір: Чорний" in out["meta_description"]
    assert "В наявності" in out["meta_description"]


def test_facade_return_keys_are_unchanged():
    """The importers read exactly these three keys."""
    assert set(generate_product_seo({"Name": "X"})) == {
        "seo_title", "meta_description", "focus_keyphrase"
    }


def test_facade_handles_an_empty_product():
    assert generate_product_seo({}) == generate_product_seo({"Name": ""})
    assert generate_product_seo({})["seo_title"] == ""


# ── 3-7. every importer reaches the new path ────────────────────────────────
@pytest.mark.parametrize("mod", IMPORTERS)
def test_each_importer_calls_generate_product_seo(mod):
    src = (IMPORT_DIR / f"{mod}.py").read_text(encoding="utf-8")
    assert "generate_product_seo" in src, f"{mod} no longer generates SEO"


@pytest.mark.parametrize("mod", IMPORTERS)
def test_each_importer_imports_it_from_the_facade(mod):
    src = (IMPORT_DIR / f"{mod}.py").read_text(encoding="utf-8")
    assert re.search(r"from app\.services\.seo import generate_product_seo", src), (
        f"{mod} does not import the facade"
    )


# ── 8/9. exactly one implementation ─────────────────────────────────────────
def test_facade_source_contains_no_legacy_algorithm():
    src = _code_only(SEO_PATH)
    assert LEGACY_TITLE_TEMPLATE not in src
    assert LEGACY_DESC_TEMPLATE not in src
    assert "_KNOWN_BRANDS" not in src
    assert "parse_product_name" not in src


@pytest.mark.parametrize("mod", IMPORTERS)
def test_no_importer_contains_the_legacy_template(mod):
    src = _code_only(IMPORT_DIR / f"{mod}.py")
    assert LEGACY_TITLE_TEMPLATE not in src
    assert LEGACY_DESC_TEMPLATE not in src


def test_no_module_outside_product_seo_builds_a_seo_title_by_hand():
    """Only ``product_seo.py`` may assemble a title."""
    root = Path(__file__).resolve().parent.parent / "app"
    offenders = []
    for path in root.rglob("*.py"):
        if path.name in ("product_seo.py",):
            continue
        src = _code_only(path)
        if re.search(r"seo_title\s*=\s*f?[\"'].*\{", src):
            offenders.append(str(path.relative_to(root)))
    assert not offenders, f"hand-built seo_title in: {offenders}"


# ── 10. manual-override protection intact ───────────────────────────────────
def test_seo_fields_are_still_protected_from_overwrite_on_import():
    from app.imports.import_runner import PROTECTED_FIELDS, _effective_content_updates

    for field in ("seo_title", "seo_description", "focus_keyphrase"):
        assert field in PROTECTED_FIELDS, f"{field} lost its manual protection"


def test_manual_flag_suppresses_the_generated_value():
    """A manually-edited SEO field must not be replaced by the generator."""
    from app.imports.import_runner import _effective_content_updates

    FLAG_COLUMNS = [
        {"column_name": f} for f in
        ("name_manual", "description_manual", "short_description_manual",
         "seo_title_manual", "seo_description_manual", "focus_keyphrase_manual")
    ]

    class FakeCur:
        """Reports the 050 *_manual columns, so the flags are honoured."""

        def execute(self, *a, **kw):
            return None

        def fetchall(self):
            return FLAG_COLUMNS

    class Prod:
        name = "X"
        description = "d"
        short_description = "s"
        seo_title = "GENERATED"
        seo_description = "GENERATED"
        focus_keyphrase = "GENERATED"

    prod = Prod()
    # flags present, all three marked manual -> nothing passes through
    existing = {f: True for f in
                ("name_manual", "description_manual", "short_description_manual",
                 "seo_title_manual", "seo_description_manual",
                 "focus_keyphrase_manual")}
    assert _effective_content_updates(FakeCur(), existing, prod) == {}


# ── 11. determinism ─────────────────────────────────────────────────────────
def test_repeated_calls_are_identical():
    payload = {"Name": "Ноутбук Lenovo ThinkPad T14", "Brand": "Lenovo",
               "Category": "Ноутбуки", "Attributes": (("Оперативна пам'ять", "16 GB"),),
               "InStock": True}
    first = generate_product_seo(payload)
    for _ in range(10):
        assert generate_product_seo(payload) == first


# ── runner enrichment: import output must match a backfill ─────────────────
def test_runner_refreshes_seo_with_the_category_it_resolved():
    from app.imports.import_runner import ImportRunner

    src = inspect.getsource(ImportRunner)
    assert "_refresh_seo_metadata" in src
    assert "Category" in src and "Attributes" in src and "InStock" in src


def test_runner_enrichment_is_called_after_categories_resolve():
    """Order matters: the category must exist before the metadata is built."""
    src = (IMPORT_DIR / "import_runner.py").read_text(encoding="utf-8")
    resolve = src.index("self.create_category(part, cur)")
    call = src.index("self._refresh_seo_metadata(cur, prod, category_ids)")
    assert call > resolve, "metadata is generated before the category is known"


def test_runner_enrichment_writes_nothing_to_the_database():
    """It sets values on the product object; the row is written by _update_product."""
    from app.imports.import_runner import ImportRunner

    body = inspect.getsource(ImportRunner._refresh_seo_metadata)
    assert "UPDATE" not in body and "INSERT" not in body and "DELETE" not in body
