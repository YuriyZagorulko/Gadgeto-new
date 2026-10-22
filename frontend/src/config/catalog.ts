/**
 * Public catalogue root (`/catalog`) curation.
 *
 * Root categories remain in the database and API for direct URLs, navigation
 * elsewhere, and supplier mappings. Slugs listed here are omitted only from the
 * top-level grid on `/catalog`.
 */
export const CATALOG_ROOT_EXCLUDED_SLUGS: readonly string[] = ['avtotovary'];

export function isCatalogRootCategoryVisible(slug: string): boolean {
  return !CATALOG_ROOT_EXCLUDED_SLUGS.includes(slug);
}

/** Active API root categories shown on `/catalog` (excludes curated hides). */
export function filterCatalogRootCategories<T extends { parent_id?: unknown; slug: string }>(
  items: T[],
): T[] {
  return items.filter(
    (c) => !c.parent_id && isCatalogRootCategoryVisible(c.slug),
  );
}
