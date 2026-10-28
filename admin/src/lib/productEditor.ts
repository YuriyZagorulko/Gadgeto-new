/**
 * Payload builders for the Product Card ("Моя картка" tab).
 *
 * Extracted as pure functions so the exact request body can be asserted in
 * tests without a DOM — the admin has no component test runner, matching
 * `lib/productFilters.ts`.
 *
 * Slug semantics, which matter and are easy to get wrong:
 *
 * - `undefined` means "not part of this save" and the key is omitted, so the
 *   backend keeps the stored slug. A product that has no slug at all must land
 *   in this case.
 * - `''` (the admin cleared the field) is sent as an empty string on purpose:
 *   the backend rejects it rather than silently clearing a live URL, so the
 *   admin gets a validation error instead of a 404 product page.
 * - any other value is sent verbatim, unnormalised. Normalisation is the
 *   backend's single source of truth (`app.utils.slugify`), so a typed slug
 *   cannot be shaped differently here than it is on the server.
 */

export type GeneralProductFields = {
  name?: string | null;
  sku?: string | null;
  slug?: string | null;
  product_type?: string | null;
  status?: string | null;
  visibility?: string | null;
  short_description?: string | null;
  description?: string | null;
  brand_id?: number | string | null;
};

/**
 * Body for `PUT /products/{id}/general`.
 *
 * `slug` is passed through untouched. It is deliberately NOT trimmed to
 * `undefined` when blank: an emptied field must reach the server so it can
 * refuse, rather than being silently interpreted as "leave the slug alone".
 */
export function buildGeneralPayload(p: GeneralProductFields): Record<string, unknown> {
  const slug = p.slug === undefined || p.slug === null ? undefined : String(p.slug);
  return {
    name: p.name ?? undefined,
    sku: p.sku ?? undefined,
    ...(slug === undefined ? {} : { slug }),
    product_type: p.product_type ?? undefined,
    status: p.status ?? undefined,
    visibility: p.visibility ?? undefined,
    short_description: p.short_description ?? undefined,
    description: p.description ?? undefined,
    brand_id: p.brand_id === null || p.brand_id === undefined ? null : p.brand_id,
  };
}

/** Turn FastAPI ``detail`` (string, object, or validation list) into one line for toasts. */
export function formatAdminApiDetail(detail: unknown, fallback: string): string {
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (typeof item === 'string') return item;
        if (item && typeof item === 'object' && 'msg' in item) {
          const loc = 'loc' in item && Array.isArray(item.loc) ? item.loc.join('.') : '';
          return loc ? `${loc}: ${String((item as { msg: unknown }).msg)}` : String((item as { msg: unknown }).msg);
        }
        return '';
      })
      .filter(Boolean);
    if (parts.length) return parts.join('; ');
  }
  if (detail && typeof detail === 'object' && 'message' in detail) {
    return String((detail as { message: unknown }).message);
  }
  return fallback;
}
