/**
 * Category lookup for the storefront category route.
 *
 * Extracted from the page component so the 404-vs-5xx decision is unit
 * testable without booting Next.js, and so both the metadata generator and the
 * page body share one implementation.
 *
 * ── Why the three states are kept distinct ──────────────────────────────────
 * The original implementation collapsed "backend answered 404" and "backend is
 * unreachable / answered 5xx" into a single `null`, and the render then
 * dereferenced it (`category.breadcrumbs`), so any unknown slug produced an
 * unhandled TypeError and the route answered HTTP 500. Going the other way —
 * mapping every failure to a 404 — would silently hide real backend outages.
 * The three outcomes must therefore stay separate until the route handler maps
 * them to `notFound()` (404) or `throw` (5xx).
 */

/** Structural subset of the category payload that the page renders. */
export type CategoryPayload = {
  name: string;
  slug?: string;
  /**
   * Server-side indexability verdict (`services.category_indexability`).
   * Optional because the field is newer than some fixtures; treat a missing
   * value as "indexable" so a partial payload can never silently noindex a
   * page. Inventory is never an input to this verdict.
   */
  is_indexable?: boolean;
  indexability_reason?: string;
  /**
   * Admin-authored HTML shown below the product grid. Present for 147 of 474
   * categories and empty for the rest, so the page must treat it as optional
   * rather than assuming a description exists.
   */
  description?: string | null;
  /**
   * Category artwork. The column exists but is empty for every row today, so
   * Open Graph resolution always falls back to the site image until an admin
   * populates it.
   */
  image?: string | null;
  seo_title?: string | null;
  seo_description?: string | null;
  breadcrumbs?: BreadcrumbNode[];
  children?: CategoryNode[];
};

/**
 * A `CategoryPayload` after normalisation, where the collection fields are
 * guaranteed to be arrays. Encoding the guarantee in the type means consumers
 * do not need optional chaining, and TypeScript catches a missed case.
 */
export type NormalizedCategoryPayload = Omit<CategoryPayload, 'breadcrumbs' | 'children'> & {
  breadcrumbs: BreadcrumbNode[];
  children: CategoryNode[];
};

export type BreadcrumbNode = { id: number; name: string; slug: string };
export type CategoryNode = {
  id: number;
  name: string;
  slug: string;
  product_count?: number;
  /**
   * Server-side indexability verdict. Navigation hides a node flagged
   * `false`, so a non-indexable category is never linked as a normal sidebar
   * entry. Absent means "indexable" — see `CategoryPayload.is_indexable`.
   */
  is_indexable?: boolean;
};

export type CategoryLookup =
  | { status: 'ok'; category: NormalizedCategoryPayload }
  | { status: 'not_found' }
  | { status: 'error'; error: unknown };

/**
 * Minimal structural shape of the parts of `Response` this module uses, so
 * tests can supply plain objects instead of constructing real fetch responses.
 */
export type FetchLikeResponse = {
  ok: boolean;
  status: number;
  json(): Promise<unknown>;
};

export type FetchLike = (url: string) => Promise<FetchLikeResponse>;

export type FetchCategoryOptions = {
  apiBase: string;
  /** Injection point for tests; defaults to the global `fetch`. */
  fetchImpl?: FetchLike;
};

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Normalise a raw category payload.
 *
 * `breadcrumbs` and `children` are optional in the API response. Normalising
 * them to arrays means a root category (no ancestors) and a leaf category (no
 * children) render normally instead of relying on optional chaining at every
 * call site.
 */
export function normalizeCategoryPayload(
  payload: Record<string, unknown>,
): NormalizedCategoryPayload {
  return {
    ...(payload as unknown as NormalizedCategoryPayload),
    breadcrumbs: Array.isArray(payload.breadcrumbs) ? (payload.breadcrumbs as BreadcrumbNode[]) : [],
    children: Array.isArray(payload.children) ? (payload.children as CategoryNode[]) : [],
  };
}

/**
 * Resolve a category slug to a renderable payload.
 *
 * Outcomes:
 *   ok          — HTTP 200 with an object body; safe to render.
 *   not_found   — HTTP 404, or HTTP 200 with a body that is not a renderable
 *                 object. The caller should call `notFound()`.
 *   error       — transport failure, non-404 error status, or unparsable JSON.
 *                 The caller should rethrow so the route answers 5xx.
 */
export async function fetchCategoryBySlug(
  slug: string,
  { apiBase, fetchImpl }: FetchCategoryOptions,
): Promise<CategoryLookup> {
  const doFetch: FetchLike =
    fetchImpl ??
    ((url: string) => fetch(url, { cache: 'no-store' }) as unknown as Promise<FetchLikeResponse>);

  let res: FetchLikeResponse;
  try {
    res = await doFetch(new URL(`/api/v1/categories/${slug}`, apiBase).toString());
  } catch (error) {
    // Backend down, DNS failure, connection reset, timeout: a server problem.
    return { status: 'error', error };
  }

  if (res.status === 404) return { status: 'not_found' };

  if (!res.ok) {
    return {
      status: 'error',
      error: new Error(`Category API responded with HTTP ${res.status} for slug "${slug}"`),
    };
  }

  let payload: unknown;
  try {
    payload = await res.json();
  } catch (error) {
    return { status: 'error', error };
  }

  if (!isPlainObject(payload)) return { status: 'not_found' };

  return { status: 'ok', category: normalizeCategoryPayload(payload) };
}
