'use client';

import Image from 'next/image';
import { useState } from 'react';
import { useTranslations } from 'next-intl';
import { Link } from '@/i18n/navigation';
import PriceDisplay from '@/components/PriceDisplay';
import AddToCartButton from '@/components/AddToCartButton';

interface ProductCardProps {
  product: {
    id: number; sku?: string; name: string; slug: string;
    price: number; old_price?: number | null;
    stock_status?: string; image?: string; brand?: string; category?: string;
  };
}

/**
 * Image box state.
 *
 * `loading` resolves to `loaded` on a successful fetch, or to `error` when the
 * URL is missing entirely / the request fails. `error` is a terminal state, so
 * a broken image can never sit behind an endless shimmer.
 */
type ImageStatus = 'loading' | 'loaded' | 'error';

/** Neutral "photo" glyph — inline SVG, no icon dependency and no extra request. */
function ImageGlyph({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
    >
      <rect x="3" y="3" width="18" height="18" rx="2" />
      <circle cx="8.5" cy="8.5" r="1.5" />
      <path d="m21 15-5-5L5 21" />
    </svg>
  );
}

/** "No image available" glyph — the same plate struck through. */
function ImageOffGlyph({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
    >
      <rect x="3" y="3" width="18" height="18" rx="2" />
      <circle cx="8.5" cy="8.5" r="1.5" />
      <path d="m21 15-5-5L5 21" />
      <path d="M3 3l18 18" />
    </svg>
  );
}

/**
 * The product image plus its loading / missing placeholder.
 *
 * Rendered by `ProductCard`, so every list that reuses the card (search,
 * category pages, homepage sections, related products) gets it for free.
 *
 * Layering: the `<Image>` sits underneath and the placeholder on top of it,
 * absolutely filling the card's `aspect-square` box. While loading the
 * placeholder is opaque and hides the pending image; once `next/image` reports
 * `onLoad` (which it only does after `decode()` has resolved) the placeholder
 * fades out over 500ms to reveal an already-painted image — a crossfade rather
 * than a pop, with no layout shift and no blank frame in between.
 *
 * `key` is set by the caller on the image URL, so a URL change remounts this
 * component and resets the state. An ordinary re-render of the card keeps the
 * same key, so an already-loaded image never flashes its placeholder again.
 */
function ProductImage({ src, alt }: { src?: string; alt: string }) {
  const t = useTranslations('products');
  const [status, setStatus] = useState<ImageStatus>(() => (src ? 'loading' : 'error'));

  const isLoading = status === 'loading';

  return (
    <>
      {src ? (
        <Image
          src={src}
          alt={alt}
          fill
          sizes="(min-width: 1280px) 16vw, (min-width: 1024px) 25vw, (min-width: 768px) 33vw, 50vw"
          unoptimized={src.startsWith('http')}
          className="object-cover group-hover:scale-105 transition"
          onLoad={() => setStatus('loaded')}
          onError={() => setStatus('error')}
        />
      ) : null}
      <div
        aria-hidden="true"
        className={[
          'product-image-placeholder pointer-events-none absolute inset-0 flex flex-col items-center justify-center gap-2 transition-opacity duration-500 ease-out',
          status === 'loaded' ? 'opacity-0' : 'opacity-100',
          isLoading ? 'product-image-placeholder--loading' : '',
        ].join(' ')}
      >
        {isLoading ? (
          <ImageGlyph className="h-8 w-8 text-blue-300" />
        ) : status === 'error' ? (
          <>
            <ImageOffGlyph className="h-8 w-8 text-gray-400" />
            <span className="text-sm text-gray-400">{t('noImage')}</span>
          </>
        ) : null}
      </div>
    </>
  );
}

export default function ProductCard({ product }: ProductCardProps) {
  const t = useTranslations('products');

  return (
    <div className="card overflow-hidden group relative flex flex-col">
      <Link href={`/product/${product.slug}`} className="block">
        <div className="relative aspect-square bg-gray-100 flex items-center justify-center overflow-hidden">
          <ProductImage
            key={product.image ?? '__no_image__'}
            src={product.image}
            alt={product.name}
          />
        </div>
        <div className="p-3">
          {product.brand && <div className="text-xs text-gray-500 mb-1">{product.brand}</div>}
          <h3 className="text-sm font-medium line-clamp-2 mb-2">{product.name}</h3>
          <div className="flex items-center gap-2">
            <PriceDisplay price={product.price} oldPrice={product.old_price} variant="card" />
          </div>
          {product.stock_status === 'out_of_stock' && (
            <span className="text-xs text-red-600">{t('outOfStock')}</span>
          )}
        </div>
      </Link>
      <div className="px-3 pb-3 mt-auto">
        <AddToCartButton
          product={{
            id: product.id,
            name: product.name,
            slug: product.slug,
            sku: product.sku,
            price: product.price,
            old_price: product.old_price,
            image: product.image,
            stock_status: product.stock_status,
          }}
          className="w-full text-sm py-2"
        />
      </div>
    </div>
  );
}
