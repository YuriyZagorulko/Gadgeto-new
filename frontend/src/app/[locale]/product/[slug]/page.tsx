import { useLocale, useTranslations } from 'next-intl';
import { Link } from '@/i18n/navigation';
import ProductCard from '@/components/ProductCard';
import PriceDisplay from '@/components/PriceDisplay';
import AddToCartButton from '@/components/AddToCartButton';
import TrackViewedProduct from '@/components/TrackViewedProduct';
import ProductGallery from '@/components/ProductGallery';
import ProductReviews from '@/components/ProductReviews';
import { routing, type Locale } from '@/i18n/routing';
import { notFound } from 'next/navigation';
import { getTranslations, setRequestLocale } from 'next-intl/server';
import { hasLocale } from 'next-intl';

const API_BASE = (process.env.NEXT_PUBLIC_API_URL || 'http://backend:8000').replace(/\/+$/, '');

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

export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string; slug: string }>;
}) {
  const { locale, slug } = await params;
  if (!hasLocale(routing.locales, locale)) return {};
  const product = await getProduct(slug);
  if (!product) return {};

  const description = typeof product.description === 'string'
    ? product.description.replace(/<[^>]+>/g, '').slice(0, 160)
    : undefined;

  return {
    title: product.name,
    description,
    alternates: {
      canonical: `/product/${slug}`,
      languages: {
        uk: `/product/${slug}`,
        'x-default': `/product/${slug}`,
      },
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

  return (
    <ProductView
      product={product}
      catalogLabel={tCatalog('title')}
    />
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
              <span className="text-red-600">{tProducts('outOfStock')}</span>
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
    </div>
  );
}
