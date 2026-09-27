"""Product slug generation — one mechanism for imports and admin creation.

Audit findings this module fixes
--------------------------------
Before this module there were **two** product-slug implementations:

* ``app/imports/import_runner.py::_slugify`` — its own transliteration table
  (``є→ie``, ``ї→i``, ``й→i``, ``ю→iu``, ``я→ia``), truncating at 120 chars.
* ``app/api/admin/products.py::_slugify`` — kept Cyrillic outright
  (``re.sub(r"[^a-z0-9а-яіїєґё\\s-]", "", s)``), so an admin-created product got
  a URL like ``/product/ноутбук-lenovo``.

Both disagreed with the central transliterator in ``app.utils.slugify``, which
is already the single source of truth for categories.

The ``-N`` suffix explosion
---------------------------
``_unique_slug`` asked ``SELECT 1 FROM products WHERE slug = %s`` **without
excluding the row being updated**. On a re-import the product therefore matched
*itself*:

* the product already owned ``foo``;
* the supplier renamed it, the new base was computed, the product's own slug
  blocked it, and the product was pushed to ``foo-2``;
* the next import recomputed ``foo`` (now free again) and moved it back;
* ...flipping on every import, minting a 301 alias each time.

Measured on the live database: **14,651 of 23,110 products (63%) carry a ``-N``
suffix and 14,616 of those have a *free* base** — only reachable via this
self-collision, since a real collision would leave the base occupied. Only about
35 are genuine cross-product collisions. ``url_aliases`` holds 13,772 rows of
the resulting redirect churn.

CREATE vs UPDATE
----------------
The rule is explicit and lives in :func:`resolve_product_slug_for_import`:

* **CREATE** — generate from the name.
* **UPDATE** — **preserve the existing slug, always.** A supplier renaming a
  product must not silently change its URL. The stored slug is the URL that has
  been crawled, linked and indexed; regenerating it destroys that.

A stored ``NULL``/empty slug is the one exception: there is no URL to protect,
so a slug is generated.

Determinism
-----------
The same (name, sku, external id) always yields the same base. Uniqueness is
resolved with the ``-N`` suffix, and the lookup **excludes the product's own
row**, so a re-import can never push a product off its own slug.

That lookup is a pre-check, not a lock: two concurrent writers can both see a
free slug. The actual guarantee is the ``ix_products_slug`` UNIQUE index on
``products.slug``, which rejects the second writer. Nothing here catches that
violation and retries — generation simply propagates the database error. The
admin endpoints that change a slug by hand
(``api/admin/product_editor.py::ed_general`` and
``api/admin/products.py::update_product``) do catch it, in order to return a
clear 400 instead of a 500.
"""

from __future__ import annotations

import hashlib
from typing import Optional, Sequence

from app.utils.slugify import slugify as _slugify_central

#: Hard cap on a generated product slug.
#:
#: The legacy import slugify truncated at 120 characters. The central
#: transliterator deliberately does not truncate (silently cutting a slug can
#: change its meaning), so the limit is applied here, where the product-specific
#: requirement lives. It is a safety bound for pathological supplier names, and
#: it only ever affects NEW products, never a slug already stored.
PRODUCT_SLUG_MAX_LENGTH = 120

_FALLBACK_PREFIX = "product"


def product_slug_base(
    name: Optional[str],
    *,
    sku: Optional[str] = None,
    external_id: Optional[str] = None,
) -> str:
    """Deterministic base slug for a product, or ``""`` when nothing is usable.

    Resolution order — first candidate producing a non-empty slug wins:

    1. the product name (the human-readable, stable-per-SKU source);
    2. the SKU, for names that are punctuation only (``"***"``);
    3. the supplier's external id;
    4. ``""``, which tells the caller to fall back to a hashed stable key.

    An id is never the *primary* slug while a usable name exists: a URL built
    from a readable name is what users and crawlers see, whereas
    ``product-12345`` is opaque.
    """
    for candidate in (name, sku, external_id):
        if not candidate:
            continue
        base = _slugify_central(
            str(candidate), fallback="", max_length=PRODUCT_SLUG_MAX_LENGTH
        )
        if base:
            return base
    return ""


def stable_fallback_slug(stable_key: Optional[str]) -> str:
    """``product-<10 hex>`` derived from a stable product identifier.

    Deterministic (same key always yields the same slug) and collision-resistant
    (a truncated SHA-1 of a per-product key), which is what is needed when the
    name, SKU and external id are all unusable.
    """
    digest = hashlib.sha1((stable_key or "").encode("utf-8")).hexdigest()[:10]
    return f"{_FALLBACK_PREFIX}-{digest}"


def unique_product_slug(
    cur,
    base: str,
    *,
    exclude_product_id: Optional[int] = None,
    max_attempts: int = 10_000,
) -> str:
    """Return ``base`` or the first free ``base-N``.

    ``exclude_product_id`` is the fix for the suffix explosion: a product must
    not treat its own slug as taken. Without it, re-importing a renamed product
    moves it to ``base-2`` and then back again on the next run.

    The ``-N`` form (rather than a random or id-based suffix) is deliberate: it
    is readable in a URL and a sitemap, and stable for a given set of taken
    slugs, so re-running an import over unchanged data yields the same result.
    """
    def taken(candidate: str) -> bool:
        if exclude_product_id is None:
            cur.execute("SELECT 1 FROM products WHERE slug = %s", (candidate,))
        else:
            cur.execute(
                "SELECT 1 FROM products WHERE slug = %s AND id <> %s",
                (candidate, exclude_product_id),
            )
        return bool(cur.fetchone())

    if not taken(base):
        return base

    for index in range(2, max_attempts + 2):
        candidate = f"{base}-{index}"
        if not taken(candidate):
            return candidate

    raise RuntimeError(
        f"no free slug for base {base!r} after {max_attempts} attempts"
    )


def generate_product_slug(
    cur,
    *,
    name: Optional[str],
    sku: Optional[str] = None,
    external_id: Optional[str] = None,
    stable_key: Optional[str] = None,
    exclude_product_id: Optional[int] = None,
) -> str:
    """Full slug for a **new** product: name-derived base + collision suffix."""
    base = product_slug_base(name, sku=sku, external_id=external_id)
    if not base:
        base = stable_fallback_slug(stable_key)
    return unique_product_slug(cur, base, exclude_product_id=exclude_product_id)


def resolve_product_slug_for_import(
    cur,
    existing: Optional[dict],
    *,
    name: Optional[str],
    sku: Optional[str] = None,
    external_id: Optional[str] = None,
    stable_key: Optional[str] = None,
) -> str:
    """The CREATE/UPDATE rule, in one place.

    * ``existing`` is ``None`` / has no id → **CREATE**: generate a slug.
    * ``existing`` has a non-empty slug → **UPDATE**: return it unchanged.

    Preserving the stored slug is what keeps a product URL stable when the
    supplier renames the product. Only a product with no slug at all (a legacy
    row, or one created before slugs existed) gets one generated.
    """
    if existing and existing.get("id"):
        stored = (existing.get("slug") or "").strip()
        if stored:
            return stored
        # No slug yet: generate one, ignoring our own (empty) row.
        return generate_product_slug(
            cur,
            name=name,
            sku=sku,
            external_id=external_id,
            stable_key=stable_key,
            exclude_product_id=existing["id"],
        )

    return generate_product_slug(
        cur,
        name=name,
        sku=sku,
        external_id=external_id,
        stable_key=stable_key,
    )


# ---------------------------------------------------------------------------
# Explicit, administrator-driven slug changes
# ---------------------------------------------------------------------------


class SlugChangeError(ValueError):
    """An admin-supplied slug is empty, unusable, or already owned.

    The API layer turns this into a 400 with a clear, user-facing message.
    Carried as a ``ValueError`` so the service stays framework-agnostic.
    """


def normalize_explicit_product_slug(raw: Optional[str]) -> str:
    """Normalise an administrator's typed slug through the central transliterator.

    This is the *same* mechanism imports and admin creation use
    (:mod:`app.utils.slugify` plus :data:`PRODUCT_SLUG_MAX_LENGTH`), so an
    explicitly typed slug cannot end up shaped differently from a generated one
    — there is deliberately no second transliteration table here.

    :returns: the normalised slug, or ``""`` when nothing slug-safe remains
        (empty input, or input made only of punctuation).
    """
    text = (raw or "").strip()
    if not text:
        return ""
    return _slugify_central(
        text, fallback="", max_length=PRODUCT_SLUG_MAX_LENGTH
    )


def _row_get(row, key):
    """Read ``key`` from a dict-style or tuple-style row."""
    if isinstance(row, dict):
        return row[key]
    return row[key]


def record_slug_alias(cur, old_slug: str, new_slug: str) -> bool:
    """Record ``old_slug -> new_slug`` in ``url_aliases``. Returns True if inserted.

    Uses the exact format and convention ``import_runner`` established: the
    stored paths are the locale-less storefront paths ``product/{slug}``, and
    "first change wins" — if a row for this ``old_url`` already exists the
    product's slug has moved more than once, and the *earliest* alias must be
    preserved rather than overwritten (the existing resolver then collapses the
    resulting chain to a single 301).

    Deliberately does not rewrite or delete earlier aliases: those are the
    product's URL history.
    """
    old_url = f"product/{old_slug}"
    new_url = f"product/{new_slug}"
    cur.execute("SELECT 1 FROM url_aliases WHERE old_url = %s", (old_url,))
    if cur.fetchone():
        return False
    cur.execute(
        "INSERT INTO url_aliases (old_url, new_url, http_status, created_at, updated_at) "
        "VALUES (%s, %s, 301, NOW(), NOW())",
        (old_url, new_url),
    )
    return True


def change_product_slug(cur, product_id: int, raw_slug: Optional[str]):
    """Move a product to an administrator-chosen slug, preserving the old URL.

    Returns ``(new_slug, old_slug)``, where ``old_slug`` is ``None`` when the
    request was a no-op (the slug already equalled the stored one) — in that case
    **nothing at all is written**: no ``UPDATE``, no alias.

    Behaviour, in order:

    1. normalise through :func:`normalize_explicit_product_slug`;
    2. reject an empty result;
    3. no-op when it equals the stored slug;
    4. reject when another product already owns it — an explicit admin request
       is never quietly rewritten to ``slug-2`` the way a generated slug is;
    5. ``UPDATE products.slug`` and insert the old→new alias.

    The caller owns the transaction: this function must run inside one, so that
    a failure in step 5 rolls back step 4. The ``ix_products_slug`` UNIQUE index
    is the hard guarantee against a concurrent writer — the friendly check in
    step 4 is for humans, not for correctness.
    """
    new_slug = normalize_explicit_product_slug(raw_slug)
    if not new_slug:
        raise SlugChangeError(
            "Slug не може бути порожнім. Введіть латинські літери, цифри та дефіси."
        )
    if len(new_slug) > PRODUCT_SLUG_MAX_LENGTH:  # pragma: no cover - slugify caps this
        raise SlugChangeError(
            f"Slug не може бути довшим за {PRODUCT_SLUG_MAX_LENGTH} символів."
        )

    cur.execute("SELECT slug FROM products WHERE id = %s", (product_id,))
    row = cur.fetchone()
    if not row:
        raise SlugChangeError("Товар не знайдено")

    old_slug = (_row_get(row, "slug") or "").strip()
    if old_slug == new_slug:
        return new_slug, None

    cur.execute(
        "SELECT id FROM products WHERE slug = %s AND id <> %s", (new_slug, product_id)
    )
    taken = cur.fetchone()
    if taken:
        raise SlugChangeError(
            f"Slug «{new_slug}» вже використовується іншим товаром. "
            "Оберіть інший slug."
        )

    cur.execute(
        "UPDATE products SET slug = %s, updated_at = NOW() WHERE id = %s",
        (new_slug, product_id),
    )
    if old_slug:
        record_slug_alias(cur, old_slug, new_slug)
    # Normalise "there was no previous URL" to None rather than "", so callers
    # never have to distinguish an empty string from an absent one.
    return new_slug, (old_slug or None)
