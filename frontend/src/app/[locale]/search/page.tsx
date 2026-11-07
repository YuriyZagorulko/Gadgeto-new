import { getTranslations, setRequestLocale } from 'next-intl/server';
import CatalogResultsPanel from '@/components/CatalogResultsPanel';
import { hasLocale } from 'next-intl';
import { notFound } from 'next/navigation';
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

// Server-only backend origin (Docker DNS in production). Prefer the internal
// URL; the public NEXT_PUBLIC_API_URL must not be used for server fetches.
const API_BASE = (
  process.env.BACKEND_INTERNAL_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  'http://backend:8000'
).replace(/\/+$/, '');
const PAGE_SIZE = 24;

/** Admin-configured category filters for the selected category (may be null). */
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

/** Products endpoint (not /search) so q, price and attribute filters combine server-side.

`searchSource` is set only for the request that opens the results of a
committed search. Pagination and later filter changes omit it, so they do
not record the same search again. Suggestion requests never come here. */
async function getProducts(query: CatalogQuery, searchSource: string) {
  try {
    const url = new URL(buildProductsApiUrl(API_BASE, query, PAGE_SIZE));
    if (searchSource && query.q && query.page === 1) {
      url.searchParams.set('search_source', searchSource);
    }
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) return { items: [], total: 0, total_pages: 1 };
    return res.json();
  } catch { return { items: [], total: 0, total_pages: 1 }; }
}

export async function generateMetadata({
  params,
  searchParams,
}: {
  params: Promise<{ locale: string }>;
  searchParams: Promise<RawParams>;
}) {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) return {};

  const t = await getTranslations({ locale, namespace: 'search' });
  const query = parseCatalogParams(await searchParams);
  const q = query.q;

  // Internal search results must not be indexed (thin/duplicate content,
  // unbounded ?q= space). noindex,follow: crawled for links, kept out of the
  // index — no robots.txt conflict (robots.txt only Disallows /api and other
  // service areas; /search itself must stay crawlable to see the directive).
  return {
    title: q ? t('resultsFor', { q }) : t('title'),
    robots: { index: false, follow: true },
  };
}

export default async function SearchPage({
  params,
  searchParams,
}: {
  params: Promise<{ locale: string }>;
  searchParams: Promise<RawParams>;
}) {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) notFound();
  setRequestLocale(locale);

  const sp = await searchParams;
  const query = parseCatalogParams(sp);
  const pageParams = rawParamsRecord(sp);
  const searchSource = ['header', 'mobile', 'search_page'].includes(pageParams.src)
    ? pageParams.src
    : '';
  // Keep src off the links this page renders. A filter, sort or page change
  // must not send the same search to analytics a second time.
  delete pageParams.src;
  const [products, filters, categories] = await Promise.all([
    getProducts(query, searchSource),
    query.category ? getFilters(query.category, query) : Promise.resolve(null),
    getCategoriesTree(),
  ]);

  const t = await getTranslations('search');
  const tProducts = await getTranslations('products');
  const basePath = '/search';
  const listingContentKey = new URLSearchParams(pageParams).toString();
  const total = products.total ?? products.items?.length ?? 0;
  const totalPages = products.total_pages ?? Math.max(1, Math.ceil(total / PAGE_SIZE));
  const bare = !query.q && !query.category && !query.brand && query.attrs.length === 0 &&
    query.priceMin === null && query.priceMax === null;

  return (
    <div className="max-w-7xl mx-auto px-4 py-6">
      <div className="flex justify-between items-center mb-4">
        <h1 className="text-2xl font-bold">
          {query.q
            ? t('resultsFor', { q: query.q })
            : query.brand
              ? t('brandResults', { brand: query.brand })
              : t('title')}
        </h1>
        {!bare && (
          <span className="text-sm text-gray-500">
            {tProducts('productsCount', { count: total })}
          </span>
        )}
      </div>

      <div className="flex gap-6 items-start">
        <div className="w-full md:w-64 md:flex-shrink-0">
          <FiltersSidebar
            basePath={basePath}
            params={pageParams}
            filters={filters?.filters ?? []}
            categories={categories}
            activeCategorySlug={query.category || undefined}
            categoryMode="param"
          />
        </div>

        <CatalogResultsPanel contentKey={listingContentKey}>
          {bare ? (
            <p className="text-gray-500 mt-4">{t('entryPrompt')}</p>
          ) : (products.items || []).length > 0 ? (
            <>
              <div className="flex justify-end mb-3">
                <SortSelect basePath={basePath} params={pageParams} value={query.sort} />
              </div>
              <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-4">
                {products.items.map((p: any) => <ProductCard key={p.id} product={p} />)}
              </div>
              <CatalogPagination
                basePath={basePath}
                params={pageParams}
                page={query.page}
                totalPages={totalPages}
              />
            </>
          ) : (
            <p className="text-gray-500 mt-4">{t('noResults')}</p>
          )}
        </CatalogResultsPanel>
      </div>
    </div>
  );
}