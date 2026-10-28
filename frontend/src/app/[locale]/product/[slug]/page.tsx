import { useLocale, useTranslations } from 'next-intl';
import { Link } from '@/i18n/navigation';
import ProductCard from '@/components/ProductCard';
import PriceDisplay from '@/components/PriceDisplay';
import AddToCartButton from '@/components/AddToCartButton';
import ProductVariantLengthPicker from '@/components/ProductVariantLengthPicker';
import TrackViewedProduct from '@/components/TrackViewedProduct';
import ProductGallery from '@/components/ProductGallery';
import ProductReviews from '@/components/ProductReviews';
import NotifyWhenAvailable from '@/components/NotifyWhenAvailable';
import { routing, type Locale } from '@/i18n/routing';
import { notFound } from 'next/navigation';
import { getTranslations, setRequestLocale } from 'next-intl/server';
import { hasLocale } from 'next-intl';
import {
  absoluteSiteUrl,
  breadcrumbListJsonLd,
  ogImageUrl,
  OG_IMAGE_DIMENSIONS,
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
  // og:image resolution reuses `ogImageUrl`, so a product with no usable image
  // gets the same site fallback the Open Graph tag does rather than a second,
  // different default.
  const images = (Array.isArray(product.images) ? product.images : [])
    .map((i: any) => ogImageUrl(i?.url))
    .filter(Boolean);

  // Mirrors the visible availability label exactly: `in_stock` → "В наявності"
  // (green), any other status → "Немає в наявності" (red).
  const availability = product.stock_status === 'in_stock'
    ? 'https://schema.org/InStock'
    : 'https://schema.org/OutOfStock';

  const productUrl = absoluteSiteUrl(`/product/${product.slug}`);

  return {
    '@context': 'https://schema.org',
    '@type': 'Product',
    name: product.name,
    url: productUrl,
    ...(product.sku ? { sku: product.sku } : {}),
    // ── Identifiers: present only when a real value exists ──────────────────
    // `sku` above is the supplier's own stock-keeping unit (e.g. DCL-TL-SG1024D)
    // and is the only identifier the API exposes. `gtin`, `mpn`, `gtin13`,
    // `isbn` and `asin` are deliberately NOT emitted:
    //   * `products.barcode` is empty for all 23,110 rows;
    //   * no gtin/ean/upc/isbn/mpn column exists in any table;
    //   * nothing matching gtin|ean|barcode appears in raw_attributes_json.
    // Reusing `sku` or the numeric product id as a GTIN would emit an invalid
    // identifier that merchants' feeds and Google Merchant reject outright, so
    // the fields stay absent until a real barcode is imported. Nothing below
    // fabricates a placeholder.
    ...(product.brand ? { brand: { '@type': 'Brand', name: product.brand } } : {}),
    ...(description ? { description } : {}),
    ...(images.length ? { image: images } : {}),
    offers: {
      '@type': 'Offer',
      url: productUrl,
      // Selling price exactly as displayed (a discounted item shows the old
      // price crossed out, so `price` is the current selling price). Omitted
      // when 0/missing rather than advertising a false zero.
      ...(priceMajor > 0 ? { price: priceMajor.toFixed(2), priceCurrency: 'UAH' } : {}),
      availability,
      itemCondition: 'https://schema.org/NewCondition',
    },
  };
}

function buildBreadcrumbJsonLd(product: any): Record<string, unknown> | null {
  const crumbs = Array.isArray(product.breadcrumbs) ? product.breadcrumbs : [];
  // Trail mirrors the visible breadcrumb row. `absoluteSiteUrl` percent-encodes
  // each path, so a non-ASCII segment can never leak raw Unicode into JSON-LD.
  return breadcrumbListJsonLd([
    { name: 'Gadgeto', path: '/' },
    ...crumbs.map((b: any) => ({ name: b.name, path: `/catalog/${b.slug}` })),
    { name: product.name, path: `/product/${product.slug}` },
  ]);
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
  //
  // The stored seo_title already ends in "| Gadgeto" while the locale layout
  // appends "%s | Gadgeto"; stripping the stored one leaves exactly one suffix.
  const title = stripBrandSuffix(product.seo_title) || product.name;
  const description = (product.seo_description || '').trim()
    || (typeof product.description === 'string'
      ? product.description.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 158)
      : undefined);

  // Primary product image, falling back to the site image. Reusing the same
  // resolver as the JSON-LD builder keeps og:image and the Product schema
  // pointing at one asset.
  const primaryImage = (Array.isArray(product.images) ? product.images : [])
    .slice()
    .sort((a: any, b: any) => Number(!!b?.is_primary) - Number(!!a?.is_primary))[0];
  const image = ogImageUrl(primaryImage?.url);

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
      // ── og:type is `website`, not `product` — deliberately ────────────────
      // Next.js 15.5.23 cannot emit `og:type=product`. `openGraph.type` is
      // resolved by a hard-coded `switch` in
      // `next/dist/lib/metadata/generate/opengraph.js` whose `default` branch
      // throws `Invalid OpenGraph type: <value>`; `product` is not one of the
      // implemented cases (website, article, book, profile, music.*, video.*).
      // That throw happens inside the metadata resolver, so it does not merely
      // drop og:type — it aborts the WHOLE metadata render, and the product page
      // ends up with no <title>, no description, no canonical and no OG tags at
      // all. Verified against a production build: every product tag vanished.
      //
      // The two workarounds were rejected on purpose:
      //   * `other: { 'og:type': 'product' }` renders as `<meta name=...>`, not
      //     `<meta property=...>`, which crawlers do not read as Open Graph.
      //   * a hand-hoisted `<meta property="og:type" content="product">` would
      //     duplicate and contradict the `website` value inherited from the
      //     locale layout, and suppressing the inherited value would strip
      //     og:type from every static page.
      // So the accurate-but-unemittable value is left out rather than faked.
      // Revisit when Next.js adds the case.
      type: 'website',
      title,
      description: description || undefined,
      url: absoluteSiteUrl(`/product/${slug}`),
      locale: 'uk_UA',
      siteName: SITE_NAME,
      images: [{ url: image, ...OG_IMAGE_DIMENSIONS }],
    },
    twitter: {
      card: 'summary_large_image',
      title,
      description: description || undefined,
      images: [image],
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

          {product.variation_group && (
            <ProductVariantLengthPicker
              currentSlug={product.slug}
              group={product.variation_group}
            />
          )}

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
