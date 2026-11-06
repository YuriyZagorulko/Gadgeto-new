import { getTranslations, setRequestLocale } from 'next-intl/server';
import { hasLocale } from 'next-intl';
import { notFound } from 'next/navigation';
import { Link } from '@/i18n/navigation';
import { routing } from '@/i18n/routing';
import ProductCard from '@/components/ProductCard';
import FiltersSidebar from '@/components/FiltersSidebar';
import SortSelect from '@/components/SortSelect';
import CatalogPagination from '@/components/CatalogPagination';
import {
  buildCategoryFiltersApiUrl,
  buildProductsApiUrl,
  parseCatalogParams,
  rawParamsRecord,
  type CatalogQuery,
  type RawParams,
} from '@/lib/catalogParams';
import CatalogResultsPanel from '@/components/CatalogResultsPanel';
import {
  fetchCategoryBySlug,
  type BreadcrumbNode,
} from '@/lib/catalogCategory';
import {
  absoluteSiteUrl,
  breadcrumbListJsonLd,
  firstNonEmpty,
  itemListJsonLd,
  ogImageUrl,
  OG_IMAGE_DIMENSIONS,
  sanitizeSeoHtml,
  SITE_NAME,
  stripBrandSuffix,
} from '@/lib/seo';

// Server-only backend origin (Docker DNS in production). Prefer the internal
// URL; the public NEXT_PUBLIC_API_URL must not be used for server fetches.
const API_BASE = (
  process.env.BACKEND_INTERNAL_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  'http://backend:8000'
).replace(/\/+$/, '');
const PAGE_SIZE = 24;

/**
 * Category lookup.
 *
 * The 404-vs-5xx contract lives in `lib/catalogCategory.ts` so it can be unit
 * tested without booting Next.js. In short:
 *   unknown slug / unusable 200 body → `not_found` → notFound() → HTTP 404
 *   backend unreachable or 5xx       → `error`      → rethrow     → HTTP 500
 * Collapsing both into a 404 would hide real outages; dereferencing a null
 * category is what previously produced the HTTP 500.
 */
const fetchCategory = (slug: string) => fetchCategoryBySlug(slug, { apiBase: API_BASE });

/** Admin-configured category filters (counts follow the active listing query). */
async function getFilters(slug: string, query: CatalogQuery) {
  try {
    const url = buildCategoryFiltersApiUrl(API_BASE, slug, query);
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) return null;
    return res.json();
  } catch { return null; }
}

async function getCategoriesTree() {
  try {
    const res = await fetch(new URL('/api/v1/categories', API_BASE).toString(), { cache: 'no-store' });
    if (!res.ok) return [];
    const d = await res.json();
    return d.items ?? [];
  } catch { return []; }
}

async function getProducts(query: CatalogQuery, catSlug: string) {
  try {
    const url = buildProductsApiUrl(API_BASE, { ...query, category: catSlug }, PAGE_SIZE);
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) return { items: [], total: 0, total_pages: 1 };
    return res.json();
  } catch { return { items: [], total: 0, total_pages: 1 }; }
}

/**
 * Total number of products in a category subtree.
 *
 * `GET /api/v1/categories/{slug}` reports `product_count` as the number of
 * *direct* product assignments, so every parent category reports 0 even though
 * its subtree holds thousands of products. The listing endpoint resolves the
 * whole subtree and reports the real total, so that is what we ask for.
 * `page_size=1` keeps the payload tiny — only `total` is read.
 */
async function countCategoryProducts(catSlug: string): Promise<number> {
  try {
    const url = buildProductsApiUrl(
      API_BASE,
      { ...parseCatalogParams(null), category: catSlug },
      1,
    );
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) return 0;
    const data = await res.json();
    const total = Number(data?.total);
    return Number.isFinite(total) && total > 0 ? total : 0;
  } catch {
    return 0;
  }
}

export async function generateMetadata({
  params,
  searchParams,
}: {
  params: Promise<{ locale: string; slug: string }>;
  searchParams: Promise<RawParams>;
}) {
  const { locale, slug: rawSlug } = await params;
  // Next.js App Router delivers dynamic params percent-encoded; decode once so
  // downstream URLs (categories/products APIs) do not get double-encoded.
  const slug = decodeURIComponent(rawSlug);
  if (!hasLocale(routing.locales, locale)) return {};
  const tCatalog = await getTranslations({ locale, namespace: 'catalog' });

  // Pagination self-canonicalization: ?page=N pages are crawlable (see
  // CatalogPagination links + products-N sitemap sections), so each indexable
  // page canonicalizes to itself. Page 1 keeps the clean URL (its ?page=1
  // variant redirects through the shared canonical logic); filter/sort
  // combinations stay canonical to the base category — they intentionally
  // remain crawlable but consolidated.
  const sp = await searchParams;
  const page = parseCatalogParams(sp).page;
  const canonicalPath = page > 1 ? `/catalog/${slug}?page=${page}` : `/catalog/${slug}`;
  const lookup = await fetchCategory(slug);

  // DB SEO fields first (admin-managed), fall back to category name.
  // Metadata generation must stay total: it runs BEFORE the page component, so
  // throwing here would turn every lookup problem — including a legitimate
  // unknown slug — into a 500. The page component is what decides 404 vs 5xx.
  const category = lookup.status === 'ok' ? lookup.category : null;

  // The stored seo_title already ends in "| Gadgeto" (services/seo.py), and the
  // locale layout appends "%s | Gadgeto" — strip the stored one so exactly one
  // brand suffix survives. Falls back to the clean category name.
  const title =
    stripBrandSuffix(category?.seo_title) || category?.name || tCatalog('metaTitle');

  // Description priority: the admin-managed seo_description, then a fallback
  // built from the category name and live catalogue context. The fallback
  // always embeds the name and count, so no two categories share it.
  // `count` is passed as a NUMBER: the message uses an ICU plural, which needs
  // a numeric value to pick one/few/many/other correctly.
  const total = await countCategoryProducts(slug);
  const description =
    firstNonEmpty(
      category?.seo_description,
      total > 0
        ? tCatalog('metaDescriptionFallback', {
            name: category?.name ?? '',
            count: total,
          })
        : tCatalog('metaDescriptionEmpty', { name: category?.name ?? '' }),
    ) ?? undefined;

  // Indexability comes from the API's single source of truth
  // (`services.category_indexability`), not from anything computed here. When it
  // is false the page emits `noindex, follow` — still HTTP 200 and still fully
  // navigable, because an active category is never a 404 (that is the inactive
  // path). Inventory plays no part in this decision: a category with no stock
  // today must not be deindexed by a temporary supplier condition.
  const robots = category?.is_indexable === false
    ? { index: false, follow: true }
    : undefined;

  return {
    title,
    description,
    ...(robots ? { robots } : {}),
    alternates: {
      canonical: canonicalPath,
      languages: {
        uk: canonicalPath,
        'x-default': canonicalPath,
      },
    },
    openGraph: {
      type: 'website',
      title,
      description,
      url: absoluteSiteUrl(canonicalPath),
      locale: 'uk_UA',
      siteName: SITE_NAME,
      // categories.image is empty for every row today, so this resolves to the
      // site fallback; it uses the category image the moment one is set.
      images: [{ url: ogImageUrl(category?.image), ...OG_IMAGE_DIMENSIONS }],
    },
    twitter: {
      card: 'summary_large_image',
      title,
      description,
      images: [ogImageUrl(category?.image)],
    },
  };
}

export default async function CatalogSlugPage({
  params,
  searchParams,
}: {
  params: Promise<{ locale: string; slug: string }>;
  searchParams: Promise<RawParams>;
}) {
  const { locale, slug: rawSlug } = await params;
  // Decode once at the route boundary (see note in generateMetadata).
  const slug = decodeURIComponent(rawSlug);
  if (!hasLocale(routing.locales, locale)) notFound();
  setRequestLocale(locale);

  const sp = await searchParams;
  const query = parseCatalogParams(sp);
  const [lookup, filters, categories, products] = await Promise.all([
    fetchCategory(slug),
    getFilters(slug, query),
    getCategoriesTree(),
    getProducts(query, slug),
  ]);

  // Status contract for this route:
  //   unknown slug / unusable 200 body → notFound() → HTTP 404
  //   backend unreachable or 5xx      → rethrow  → HTTP 500
  // Collapsing both into a 404 would hide real outages; rendering a null
  // category would crash. This is the fix for the previous HTTP 500.
  if (lookup.status !== 'ok') {
    if (lookup.status === 'not_found') notFound();
    throw lookup.error;
  }
  const category = lookup.category;

  // Out-of-range pagination (page beyond total_pages): Next renders a valid
  // 200 shell, but the requested URL has no content. Render the localized
  // 404 page (HTTP 404 + noindex) instead of an empty listing.
  const total = products.total ?? products.items?.length ?? 0;
  const totalPages = products.total_pages ?? Math.max(1, Math.ceil(total / PAGE_SIZE));
  if (query.page > 1 && query.page > totalPages) notFound();


  const t = await getTranslations('catalog');
  const tProducts = await getTranslations('products');

  const basePath = `/catalog/${slug}`;
  const pageParams = rawParamsRecord(sp);
  const listingContentKey = `${slug}?${new URLSearchParams(pageParams).toString()}`;

  // ── Breadcrumbs ───────────────────────────────────────────────────────────
  // Trail: Головна → Каталог → …ancestors… → current category.
  // `category.breadcrumbs` holds the ancestors root-first and excludes the
  // category itself, so the current page is appended last.
  const breadcrumbTrail = [
    { name: t('homeBreadcrumb'), path: '/' },
    { name: t('title'), path: '/catalog' },
    ...category.breadcrumbs.map((crumb) => ({
      name: crumb.name,
      path: `/catalog/${crumb.slug}`,
    })),
    { name: category.name, path: basePath },
  ];

  const breadcrumbJsonLd = breadcrumbListJsonLd(breadcrumbTrail);

  // ── ItemList ──────────────────────────────────────────────────────────────
  // Only the products this page actually renders. `items` is the paginated
  // slice, so an empty listing yields `null` and no ItemList is emitted.
  const renderedProducts: any[] = products.items || [];
  const itemListJsonLdData = itemListJsonLd(
    renderedProducts.map((p: any) => ({ name: p.name, path: `/product/${p.slug}` })),
  );

  // ── Category description ──────────────────────────────────────────────────
  // Rendered below the product grid rather than above it: the grid is what a
  // visitor came for, and a wall of marketing copy before it hurts the primary
  // task. Sanitised because this is admin-authored DB HTML.
  const descriptionHtml = sanitizeSeoHtml(category.description);

  return (
    <>
      {breadcrumbJsonLd ? (
        <script
          type="application/ld+json"
          dangerouslySetInnerHTML={{ __html: JSON.stringify(breadcrumbJsonLd) }}
        />
      ) : null}
      {itemListJsonLdData ? (
        <script
          type="application/ld+json"
          dangerouslySetInnerHTML={{ __html: JSON.stringify(itemListJsonLdData) }}
        />
      ) : null}

      <div className="max-w-7xl mx-auto px-4 py-6">
      <nav aria-label={t('title')} className="text-sm text-gray-500 mb-4">
        <ol className="flex flex-wrap items-center">
          <li className="flex items-center">
            <Link href="/" className="hover:text-blue-600">{t('homeBreadcrumb')}</Link>
          </li>
          <li className="flex items-center" aria-hidden="true">
            <span className="mx-1">›</span>
          </li>
          <li className="flex items-center">
            <Link href="/catalog" className="hover:text-blue-600">{t('title')}</Link>
          </li>
          {category.breadcrumbs.map((crumb: BreadcrumbNode) => (
            <li key={crumb.slug} className="flex items-center">
              <span className="mx-1" aria-hidden="true">›</span>
              <Link href={`/catalog/${crumb.slug}`} className="hover:text-blue-600">
                {crumb.name}
              </Link>
            </li>
          ))}
          {/* The current page is the last crumb and is deliberately not a link. */}
          <li className="flex items-center">
            <span className="mx-1" aria-hidden="true">›</span>
            <span className="text-gray-800" aria-current="page">{category.name}</span>
          </li>
        </ol>
      </nav>

      <div className="flex gap-6 items-start">
        <div className="w-full md:w-64 md:flex-shrink-0">
          <FiltersSidebar
            basePath={basePath}
            params={pageParams}
            filters={filters?.filters ?? []}
            categories={categories}
            activeCategorySlug={slug}
            categoryMode="path"
          />
        </div>

        <CatalogResultsPanel contentKey={listingContentKey}>
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <h1 className="text-2xl font-bold">{category.name}</h1>
            <div className="flex items-center gap-4">
              <SortSelect basePath={basePath} params={pageParams} value={query.sort} />
              <span className="text-sm text-gray-500">
                {tProducts('productsCount', { count: total })}
              </span>
            </div>
          </div>

          {(products.items || []).length > 0 ? (
            <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-4">
              {(products.items || []).map((p: any) => <ProductCard key={p.id} product={p} />)}
            </div>
          ) : (
            <p className="text-gray-500 mt-4">{t('noProducts')}</p>
          )}

          <CatalogPagination
            basePath={basePath}
            params={pageParams}
            page={query.page}
            totalPages={totalPages}
          />
        </CatalogResultsPanel>
      </div>

      {/*
        Admin-authored category copy (`categories.description`), rendered after
        the product grid. Only shown when the sanitised HTML actually contains
        text, so a category without a description renders nothing rather than an
        empty heading. `prose` styles come from @tailwindcss/typography, already
        a dependency.
      */}
      {descriptionHtml ? (
        <section
          aria-labelledby="category-description-heading"
          className="mt-10 border-t pt-8"
        >
          <h2 id="category-description-heading" className="sr-only">
            {t('aboutCategory')}
          </h2>
          <div
            className="prose max-w-none text-sm text-slate-700"
            dangerouslySetInnerHTML={{ __html: descriptionHtml }}
          />
        </section>
      ) : null}
      </div>
    </>
  );
}
