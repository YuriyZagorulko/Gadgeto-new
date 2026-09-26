/**
 * Category navigation helpers (Phase 6).
 *
 * Indexability has exactly one source of truth: the server-side verdict in
 * `backend/app/services/category_indexability.py`, which the API returns as
 * `is_indexable` on every category node. The page metadata, the sitemap and
 * this navigation filter all read that same flag, so a category can never be
 * `noindex` in one place and advertised as a normal link in another.
 *
 * Kept in a dependency-free module so the rules are unit-testable without
 * rendering React.
 *
 * Deliberately NOT considered here: product inventory. A category with no
 * products today is a real, legitimate category in a supplier-driven store —
 * 77 active categories currently have no stock at all — and hiding them would
 * turn a temporary condition into a permanent navigation/SEO decision.
 */

/** Structural category node, as returned by `GET /api/v1/categories`. */
export type NavigableCategoryNode = {
  id: number;
  name: string;
  slug: string;
  /**
   * Server-side indexability verdict. `false` means the page is
   * `noindex, follow` and absent from the sitemap. Absent means "indexable", so
   * a partial payload can never hide a legitimate category.
   */
  is_indexable?: boolean;
  children?: NavigableCategoryNode[];
};

/**
 * Whether a category may be presented as a normal, clickable category.
 *
 * `!== false` on purpose: only an explicit `false` hides a node.
 */
export function isNavigableCategory(node: NavigableCategoryNode): boolean {
  return node?.is_indexable !== false;
}

/** True when any descendant is navigable. */
export function hasNavigableCategoryDescendant(node: NavigableCategoryNode): boolean {
  return (node?.children ?? []).some(
    (child) => isNavigableCategory(child) || hasNavigableCategoryDescendant(child),
  );
}

/**
 * Children that may be rendered: a non-navigable child survives only if it
 * still has a navigable subtree, so dropping a parent never orphans its
 * descendants.
 *
 * Generic over the concrete node type so callers keep their own richer shape
 * (e.g. the sidebar's `CategoryNode`, which also carries `parent_id`).
 */
export function navigableCategoryChildren<T extends NavigableCategoryNode>(
  node: T,
): T[] {
  const children = (node?.children ?? []) as T[];
  // The predicate only reads `is_indexable`/`children`, so the filtered result
  // is still `T[]`; the cast states that without loosening the public type.
  return children.filter(
    (child) => isNavigableCategory(child) || hasNavigableCategoryDescendant(child),
  ) as T[];
}

/**
 * Top-level categories safe to render, applying the same rule one level up.
 */
export function navigableTopLevelCategories<T extends NavigableCategoryNode>(
  nodes: T[],
): T[] {
  return (nodes ?? []).filter(
    (n) => isNavigableCategory(n) || hasNavigableCategoryDescendant(n),
  ) as T[];
}
