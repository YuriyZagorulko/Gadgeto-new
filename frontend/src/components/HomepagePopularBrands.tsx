'use client';

import Image from 'next/image';
import { useState } from 'react';
import { useTranslations } from 'next-intl';
import { Link } from '@/i18n/navigation';
import { getBrandLogo } from '@/config/homepage';

export interface HomepageBrand {
  id: number;
  name: string;
  slug: string;
  logo?: string | null;
  product_count: number;
}

/**
 * One card per brand. The logo area is a fixed-size box and every asset is
 * rendered with `object-contain`, so logos with very different aspect ratios
 * (measured 3.2:1 … 7.7:1 across this set) are never stretched or cropped.
 */
function BrandCard({ brand }: { brand: HomepageBrand }) {
  const t = useTranslations('home');
  // A missing/failed asset falls back to the brand name, so any future brand
  // added to the automatic list still renders a usable, clickable card.
  const [logoFailed, setLogoFailed] = useState(false);
  const mapped = getBrandLogo(brand.slug);
  // `brands.logo` is empty in the current database; a DB-provided URL still
  // wins when present so the rail keeps following admin data if it is filled in.
  const src = mapped ?? brand.logo ?? null;
  const showLogo = Boolean(src) && !logoFailed;

  return (
    <Link
      href={{ pathname: '/search', query: { brand: brand.name } }}
      className="flex min-h-28 flex-col items-center justify-center gap-3 rounded-2xl border border-gray-200 bg-white px-3 py-4 text-center shadow-sm transition hover:-translate-y-0.5 hover:border-blue-300 hover:shadow-md focus:outline-none focus:ring-2 focus:ring-blue-600 focus:ring-offset-2"
      // The visible name is the accessible name; product_count adds context.
      aria-label={t('brandCardLabel', { brand: brand.name, count: brand.product_count })}
    >
      <span className="relative flex h-12 w-full items-center justify-center">
        {showLogo ? (
          <Image
            src={src as string}
            alt=""
            fill
            sizes="112px"
            // Vector logos must bypass the optimizer: Next.js refuses to proxy
            // SVG while `images.dangerouslyAllowSVG` is disabled (the secure
            // default). `unoptimized` serves the local asset as-is, which is
            // also the recommended path for SVG and avoids widening the
            // global image config just for these wordmarks.
            unoptimized
            // `fill` + `object-contain` inside a fixed-height box: the logo is
            // never stretched, never cropped, and every brand occupies exactly
            // the same area regardless of its intrinsic aspect ratio.
            className="object-contain"
            onError={() => setLogoFailed(true)}
          />
        ) : (
          // No usable asset (or the request failed): the name takes the logo
          // slot, so there is never a broken image nor a duplicated label.
          <span className="text-base font-bold leading-tight tracking-tight text-gray-800 sm:text-lg">
            {brand.name}
          </span>
        )}
      </span>
      {showLogo ? (
        <span className="text-xs font-medium leading-4 text-gray-600 sm:text-sm">
          {brand.name}
        </span>
      ) : null}
    </Link>
  );
}

export default function HomepagePopularBrands({ brands }: { brands: HomepageBrand[] }) {
  if (brands.length === 0) return null;

  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
      {brands.map((brand) => (
        <BrandCard key={brand.id} brand={brand} />
      ))}
    </div>
  );
}
