import ProductCard from '@/components/ProductCard';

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
  if (products.length === 0) return null;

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
        {products.slice(0, 12).map((product) => (
          <ProductCard key={product.id} product={product} />
        ))}
      </div>
    </section>
  );
}
