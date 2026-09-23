import { useLocale, useTranslations } from 'next-intl';
import { Link } from '@/i18n/navigation';
import ProductCard from '@/components/ProductCard';
import PriceDisplay from '@/components/PriceDisplay';
import AddToCartButton from '@/components/AddToCartButton';
import TrackViewedProduct from '@/components/TrackViewedProduct';
import ProductGallery from '@/components/ProductGallery';
import ProductReviews from '@/components/ProductReviews';
import NotifyWhenAvailable from '@/components/NotifyWhenAvailable';
import { routing, type Locale } from '@/i18n/routing';
import { notFound } from 'next/navigation';
import { getTranslations, setRequestLocale } from 'next-intl/server';
import { hasLocale } from 'next-intl';
import { SITE_URL, absoluteUrl } from '@/lib/site';

// Server-only backend origin (Docker DNS in production). Prefer the internal
// URL; the public NEXT_PUBLIC_API_URL must not be used for server fetches.
const API_BASE = (
  process.env.BACKEND_INTERNAL_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  'http://backend:8000'
).replace(/\/+$/, '');

async function getProduct(slug: string) {
  try {
    // Build URL via URL constructor for correct encoding
    const url = new URL(`/api/v1/products/${slug}`, API_BASE).toString();
    // Availability must always be fresh: stock can change at any re-import,
    // and a cached response may carry a stale stock_status/slug. Never cache.
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) return null;
    const product = await res.json();
    // Guard against serving a product whose canonical slug no longer matches
    // the requested URL (e.g. after a re-import changed the slug). Search
    // engines may keep indexing the old URL, but the user must see either a
    // 404 or the product under its current canonical URL — never stale data.
    if (typeof product?.slug === 'string' && product.slug !== slug) return null;
    return product;
  } catch { return null; }
}

/**
 * Structured-data builders — derived from the SAME server-fetched `product`
 * object the visible page renders, so HTML and JSON-LD cannot diverge.
 * Price conversion mirrors the visible price display (lib/format.ts).
 */
function stripHtml(html: string): string {
  return html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
}

function toMajorUnits(minor: number | null | undefined): number {
  return Math.round(((minor || 0) / 100) * 100) / 100;
}

function buildProductJsonLd(product: any): Record<string, unknown> {
  const priceMajor = toMajorUnits(product.price);
  const description = typeof product.description === 'string'
    ? stripHtml(product.description).slice(0, 5000)
    : '';
  const images = (Array.isArray(product.images) ? product.images : [])
    .map((i: any) => absoluteUrl(i?.url ?? ''))
    .filter(Boolean);

  // Mirrors the visible availability label exactly: `in_stock` → "В наявності"
  // (green), any other status → "Немає в наявності" (red).
  const availability = product.stock_status === 'in_stock'
    ? 'https://schema.org/InStock'
    : 'https://schema.org/OutOfStock';

  return {
    '@context': 'https://schema.org',
    '@type': 'Product',
    name: product.name,
    ...(product.sku ? { sku: product.sku } : {}),
    // brand/GTIN/MPN are added ONLY when a real value exists (no fabrication);
    // GTIN/MPN are not yet available from the API (Phase 2 task).
    ...(product.brand ? { brand: { '@type': 'Brand', name: product.brand } } : {}),
    ...(description ? { description } : {}),
    ...(images.length ? { image: images } : {}),
    offers: {
      '@type': 'Offer',
      url: `${SITE_URL}/product/${product.slug}`,
      // Selling price exactly as displayed (a discounted item shows the old
      // price crossed out, so `price` is the current selling price). Omitted
      // when 0/missing rather than advertising a false zero.
      ...(priceMajor > 0 ? { price: priceMajor.toFixed(2), priceCurrency: 'UAH' } : {}),
      availability,
      itemCondition: 'https://schema.org/NewCondition',
    },
  };
}

function buildBreadcrumbJsonLd(product: any): Record<string, unknown> {
  const crumbs = Array.isArray(product.breadcrumbs) ? product.breadcrumbs : [];
  return {
    '@context': 'https://schema.org',
    '@type': 'BreadcrumbList',
    itemListElement: [
      { '@type': 'ListItem', position: 1, name: 'Gadgeto', item: `${SITE_URL}/` },
      ...crumbs.map((b: any, i: number) => ({
        '@type': 'ListItem',
        position: i + 2,
        name: b.name,
        item: `${SITE_URL}/catalog/${b.slug}`,
      })),
      {
        '@type': 'ListItem',
        position: crumbs.length + 2,
        name: product.name,
        item: `${SITE_URL}/product/${product.slug}`,
      },
    ],
  };
}

export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string; slug: string }>;
}) {
  const { locale, slug } = await params;
  if (!hasLocale(routing.locales, locale)) return {};
  const product = await getProduct(slug);
  if (!product) return {};

  // SEO fields from the DB (filled by the backend SEO generator at import
  // time; manual fields are respected by the import itself) — fall back to
  // the backend-computed seo_title, then to the visible product name.
  const title = product.seo_title || product.name;
  const description = (product.seo_description || '').trim()
    || (typeof product.description === 'string'
      ? product.description.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 158)
      : undefined);

  return {
    title,
    description: description || undefined,
    alternates: {
      canonical: `/product/${slug}`,
      languages: {
        uk: `/product/${slug}`,
        'x-default': `/product/${slug}`,
      },
    },
    openGraph: {
      type: 'website',
      title,
      description: description || undefined,
      url: `${SITE_URL}/product/${slug}`,
      locale: 'uk_UA',
      siteName: 'Gadgeto',
    },
    twitter: {
      card: 'summary_large_image',
      title,
      description: description || undefined,
    },
  };
}

export default async function ProductPage({
  params,
}: {
  params: Promise<{ locale: string; slug: string }>;
}) {
  const { locale, slug } = await params;
  if (!hasLocale(routing.locales, locale)) notFound();
  setRequestLocale(locale);

  const tCatalog = await getTranslations({ locale, namespace: 'catalog' });
  const product = await getProduct(slug);
  if (!product) notFound();

  const productJsonLd = buildProductJsonLd(product);
  const breadcrumbJsonLd = buildBreadcrumbJsonLd(product);

  return (
    <>
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: JSON.stringify(productJsonLd) }}
      />
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: JSON.stringify(breadcrumbJsonLd) }}
      />
      <ProductView
        product={product}
        catalogLabel={tCatalog('title')}
      />
    </>
  );
}

function ProductView({
  product,
  catalogLabel,
}: {
  product: any;
  catalogLabel: string;
}) {
  const t = useTranslations('product');
  const tProducts = useTranslations('products');

  return (
    <div className="max-w-7xl mx-auto px-4 py-6">
      <TrackViewedProduct productId={product.id} product={{ id: product.id, name: product.name, price: product.price, sku: product.sku }} />
      <nav className="text-sm text-gray-500 mb-4">
        <Link href="/catalog" className="hover:text-blue-600">{catalogLabel}</Link>
        {product.breadcrumbs?.map((b: any, i: number) => (
          <span key={b.slug}> <span className="mx-1">›</span> <Link href={"/catalog/" + b.slug} className="hover:text-blue-600">{b.name}</Link></span>
        ))}
      </nav>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-8">
        <div>
          <ProductGallery images={product.images ?? []} alt={product.name} />

          {/* Product Reviews */}
          {product.id && <ProductReviews productId={product.id} />}
        </div>

        <div>
          <h1 className="text-2xl font-bold mb-2">{product.name}</h1>
          {product.sku && <div className="text-sm text-gray-500 mb-2">{t('sku', { sku: product.sku })}</div>}
          {product.brand && <div className="text-sm text-gray-500 mb-2">{t('brand', { brand: product.brand })}</div>}

          <div className="my-4">
            <PriceDisplay price={product.price} oldPrice={product.old_price} variant="detail" />
          </div>

          <div className="mb-4">
            {product.stock_status === 'in_stock' ? (
              <span className="text-green-600 font-medium">{tProducts('inStock')}</span>
            ) : (
              <span className="text-red-600 font-medium">{tProducts('outOfStock')}</span>
            )}
          </div>

          <AddToCartButton product={{
            id: product.id,
            name: product.name,
            slug: product.slug,
            sku: product.sku,
            price: product.price,
            old_price: product.old_price,
            image: product.images?.[0]?.url || '',
            stock_status: product.stock_status,
          }} />

          {/* Notify when available — only for out-of-stock products */}
          {product.stock_status === 'out_of_stock' && (
            <NotifyWhenAvailable productId={product.id} productName={product.name} />
          )}

          {product.attributes?.length > 0 && (
            <div className="mt-6 border-t pt-4">
              <h3 className="font-semibold mb-3">{t('specifications')}</h3>
              <table className="w-full text-sm">
                <tbody>
                  {product.attributes.map((attr: any) => (
                    <tr key={attr.id} className="border-b last:border-0">
                      <td className="py-2 pr-4 text-gray-600 font-medium">{attr.name}</td>
                      <td className="py-2">{attr.value}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {product.description && (
            <div className="mt-6 border-t pt-4">
              <h3 className="font-semibold mb-2">{t('description')}</h3>
              <div className="text-sm text-gray-700 whitespace-pre-wrap">{product.description.replace(/<[^>]+>/g, '')}</div>
            </div>
          )}
        </div>
      </div>

      {/* Similar in-stock products from the same category */}
      {product.breadcrumbs?.length > 0 && (
        <SimilarInStockProducts
          categorySlug={product.breadcrumbs[0].slug}
          excludeProductId={product.id}
        />
      )}
    </div>
  );
}

/* ───────────────────────────────────────────────────────────────────
 * SimilarInStockProducts — server component fetches in-stock products
 * from the same category
 * ─────────────────────────────────────────────────────────────────── */

async function SimilarInStockProducts({ categorySlug, excludeProductId }: { categorySlug: string; excludeProductId: number }) {
  const t = useTranslations('product');
  const tProducts = useTranslations('products');

  try {
    const url = new URL(`/api/v1/products?category=${encodeURIComponent(categorySlug)}&in_stock=true&page_size=6&sort=price_asc`, API_BASE).toString();
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) return null;
    const data = await res.json();
    const items = (data.items || []).filter((p: any) => p.id !== excludeProductId);
    if (items.length === 0) return null;

    return (
      <section className="mt-10">
        <h2 className="text-lg font-semibold mb-4">{t('similarInStock')}</h2>
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4">
          {items.map((p: any) => (
            <ProductCard key={p.id} product={{
              id: p.id,
              sku: p.sku,
              name: p.name,
              slug: p.slug,
              price: p.price,
              old_price: p.old_price,
              stock_status: p.stock_status,
              image: p.image,
              brand: p.brand_name,
              category: p.category,
            }} />
          ))}
        </div>
      </section>
    );
  } catch {
    return null;
  }
}
