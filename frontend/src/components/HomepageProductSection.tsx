import ProductCard from '@/components/ProductCard';
import { normalizeProductImageSrc } from '@/lib/productImageUrl';

export interface HomepageProduct {
  id: number;
  sku?: string;
  name: string;
  slug: string;
  price: number;
  old_price?: number | null;
  stock_status?: string;
  image?: string;
  brand?: string;
  discount_percent?: number;
}

/**
 * Backend (`GET /api/v1/home`) already returns only products that pass the
 * canonical availability predicate (`stock_status === 'in_stock'`), so this is
 * NOT the primary filter — it is a cheap last line of defence so a product
 * that somehow reached the client as unavailable is never rendered as
 * buyable. It reuses the same single field the API exposes, so it cannot drift
 * into a second, parallel stock rule.
 */
function isAvailable(product: HomepageProduct): boolean {
  return product.stock_status === 'in_stock';
}

/** Same non-blank URL rule the backend uses before returning homepage rows. */
function hasPublicImage(product: HomepageProduct): boolean {
  return Boolean(normalizeProductImageSrc(product.image));
}

export default function HomepageProductSection({
  title,
  eyebrow,
  products,
  tone = 'light',
}: {
  title: string;
  eyebrow?: string;
  products: HomepageProduct[];
  tone?: 'light' | 'accent';
}) {
  // Cap the rendered set first, then drop unavailable products: the backend
  // already limits each block, so this only guards against regressions.
  const available = products.slice(0, 12).filter(isAvailable).filter(hasPublicImage);
  if (available.length === 0) return null;

  return (
    <section aria-label={title} className={`rounded-2xl border p-4 sm:p-6 lg:p-8 ${tone === 'accent' ? 'border-blue-200 bg-blue-50' : 'border-gray-200 bg-white shadow-sm'}`}>
      <div className="mb-5 flex items-end justify-between gap-4">
        <div>
          {tone === 'accent' ? (
            <span className="mb-2 block text-xs font-bold uppercase tracking-[0.18em] text-blue-600">{eyebrow}</span>
          ) : null}
          <h2 className={`text-2xl font-bold tracking-tight sm:text-3xl ${tone === 'accent' ? 'text-blue-900' : 'text-gray-900'}`}>{title}</h2>
        </div>
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6 xl:gap-4">
        {available.map((product) => (
          <ProductCard key={product.id} product={product} />
        ))}
      </div>
    </section>
  );
}
