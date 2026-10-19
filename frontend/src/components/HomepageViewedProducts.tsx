'use client';

import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import ProductCard from '@/components/ProductCard';
import type { HomepageProduct } from '@/components/HomepageProductSection';
import { normalizeProductImageSrc } from '@/lib/productImageUrl';

const STORAGE_KEY = 'gadgeto_viewed_products';
const MAX_IDS = 12;
const MIN_SHOW = 6;

export default function HomepageViewedProducts({ products }: { products: HomepageProduct[] }) {
  const t = useTranslations('home');
  const [viewed, setViewed] = useState<HomepageProduct[]>([]);

  useEffect(() => {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const ids: number[] = JSON.parse(raw);
      if (!Array.isArray(ids) || ids.length < MIN_SHOW) return;
      const unique = [...new Set(ids)].slice(0, MAX_IDS);
      const byId = new Map(products.map((product) => [product.id, product]));
      const found = unique
        .map((id) => byId.get(id))
        .filter((product): product is HomepageProduct => Boolean(product))
        .filter((product) => Boolean(normalizeProductImageSrc(product.image)));
      if (found.length >= MIN_SHOW) setViewed(found.slice(0, MAX_IDS));
    } catch {
      // Ignore malformed local storage and keep the rest of the homepage usable.
    }
  }, [products]);

  if (viewed.length < MIN_SHOW) return null;

  return (
    <section className="rounded-3xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6 lg:p-8">
      <h2 className="mb-5 text-2xl font-bold tracking-tight sm:text-3xl">{t('viewedTitle')}</h2>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6 xl:gap-4">
        {viewed.map((product) => <ProductCard key={product.id} product={product} />)}
      </div>
    </section>
  );
}
