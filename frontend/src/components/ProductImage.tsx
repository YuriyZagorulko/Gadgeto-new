'use client';

import Image from 'next/image';
import { useEffect, useRef, useState } from 'react';
import { useTranslations } from 'next-intl';
import {
  initialProductImageStatus,
  normalizeProductImageSrc,
  type ProductImageStatus,
} from '@/lib/productImageUrl';

export type { ProductImageStatus } from '@/lib/productImageUrl';
export { normalizeProductImageSrc, initialProductImageStatus } from '@/lib/productImageUrl';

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

type PlaceholderTone = 'light' | 'dark';

function placeholderIconClass(compact: boolean, tone: PlaceholderTone, kind: 'loading' | 'error') {
  const size = compact ? 'h-4 w-4' : 'h-8 w-8';
  if (tone === 'dark') {
    return kind === 'loading' ? `${size} text-white/40` : `${size} text-white/60`;
  }
  return kind === 'loading' ? `${size} text-blue-300` : `${size} text-gray-400`;
}

export function ProductImagePlaceholder({
  status,
  compact = false,
  showLabel = true,
  tone = 'light',
}: {
  status: 'loading' | 'error';
  compact?: boolean;
  showLabel?: boolean;
  tone?: PlaceholderTone;
}) {
  const t = useTranslations('products');
  const isLoading = status === 'loading';

  return (
    <div
      aria-hidden="true"
      className={[
        'product-image-placeholder pointer-events-none absolute inset-0 flex flex-col items-center justify-center gap-2 transition-opacity duration-500 ease-out',
        isLoading ? 'product-image-placeholder--loading' : '',
        tone === 'dark' ? '!bg-transparent !bg-none' : '',
      ].join(' ')}
    >
      {isLoading ? (
        <ImageGlyph className={placeholderIconClass(compact, tone, 'loading')} />
      ) : (
        <>
          <ImageOffGlyph className={placeholderIconClass(compact, tone, 'error')} />
          {showLabel && !compact && (
            <span className={tone === 'dark' ? 'text-sm text-white/70' : 'text-sm text-gray-400'}>
              {t('noImage')}
            </span>
          )}
        </>
      )}
    </div>
  );
}

/**
 * Product card image (`next/image` + crossfade placeholder). Used by `ProductCard`
 * and every listing that reuses it.
 */
export function ProductCardImage({ src, alt }: { src?: string | null; alt: string }) {
  const normalized = normalizeProductImageSrc(src);
  const [status, setStatus] = useState<ProductImageStatus>(() => initialProductImageStatus(src));

  // Re-initialize status when the image URL changes. The `useState` initializer
  // only runs on mount, so without this a `src` change without remounting would
  // leave a stale status and the new image would never render / the placeholder
  // would stay stuck.
  useEffect(() => {
    setStatus(initialProductImageStatus(src));
  }, [src]);

  const isLoading = status === 'loading';

  return (
    <>
      {normalized && status !== 'error' ? (
        <Image
          src={normalized}
          alt={alt}
          fill
          sizes="(min-width: 1280px) 16vw, (min-width: 1024px) 25vw, (min-width: 768px) 33vw, 50vw"
          unoptimized={normalized.startsWith('http')}
          className="object-cover group-hover:scale-105 transition"
          onLoad={() => setStatus('loaded')}
          onError={() => setStatus('error')}
        />
      ) : null}
      <div
        className={[
          'pointer-events-none absolute inset-0 transition-opacity duration-500 ease-out',
          status === 'loaded' ? 'opacity-0' : 'opacity-100',
        ].join(' ')}
      >
        <ProductImagePlaceholder
          status={isLoading ? 'loading' : 'error'}
          showLabel={status !== 'loaded'}
        />
      </div>
    </>
  );
}

/**
 * Native `<img>` with the same loading / error placeholder overlay.
 * Parent must be `relative` with explicit size or aspect ratio.
 */
export function ProductImageView({
  src,
  alt,
  fit = 'cover',
  compact = false,
  showLabel = true,
  tone = 'light',
  className = '',
  imgClassName = '',
}: {
  src?: string | null;
  alt: string;
  fit?: 'cover' | 'contain';
  compact?: boolean;
  showLabel?: boolean;
  tone?: PlaceholderTone;
  className?: string;
  imgClassName?: string;
}) {
  const normalized = normalizeProductImageSrc(src);
  const [status, setStatus] = useState<ProductImageStatus>(() => initialProductImageStatus(src));
  const imgRef = useRef<HTMLImageElement>(null);

  // Re-initialize status when the image URL changes. The `useState` initializer
  // only runs on mount, so without this a `src` change without remounting would
  // leave a stale status and the new image would never render / the placeholder
  // would stay stuck.
  useEffect(() => {
    setStatus(initialProductImageStatus(src));
  }, [src]);

  // If the image is already complete (loaded from cache, or fetched before the
  // `onLoad` handler could be attached during hydration — e.g. a cold page load
  // where `loading="lazy"` is treated as eager for in-viewport images), mark it
  // loaded immediately instead of waiting for an `onLoad` that may never fire.
  // Genuine load failures still go through `onError` → 'error' and are not hidden.
  useEffect(() => {
    if (status === 'loading' && imgRef.current?.complete) {
      setStatus('loaded');
    }
  }, [src, status]);

  const objectClass = fit === 'contain' ? 'object-contain' : 'object-cover';
  const showPlaceholder = status !== 'loaded';

  return (
    <div className={`relative h-full w-full overflow-hidden bg-gray-100 ${className}`.trim()}>
      {normalized && status !== 'error' ? (
        <img
          ref={imgRef}
          src={normalized}
          alt={alt}
          className={`h-full w-full ${objectClass} ${imgClassName}`.trim()}
          loading="lazy"
          onLoad={() => setStatus('loaded')}
          onError={() => setStatus('error')}
        />
      ) : null}
      {showPlaceholder ? (
        <ProductImagePlaceholder
          status={status === 'loading' ? 'loading' : 'error'}
          compact={compact}
          showLabel={showLabel}
          tone={tone}
        />
      ) : null}
    </div>
  );
}

/** Empty product gallery panel (no images at all). */
export function ProductImageEmptyPanel({ className = '' }: { className?: string }) {
  return (
    <div className={`aspect-square rounded-lg overflow-hidden ${className}`.trim()}>
      <ProductImageView src={null} alt="" fit="contain" showLabel />
    </div>
  );
}
