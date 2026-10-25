'use client';

import { useRouter } from 'next/navigation';
import { useTranslations } from 'next-intl';
import Loader from '@/components/ui/Loader';
import { useCatalogLoadingStore } from '@/lib/catalogLoadingStore';
import { startNavigationProgress } from '@/lib/navigationProgressStore';

/**
 * Catalog sorting select. URL-driven: sets/replaces `sort`, resets `page`,
 * keeps every other filter parameter.
 */
export default function SortSelect({
  basePath,
  params,
  value,
}: {
  basePath: string;
  params: Record<string, string>;
  value: string;
}) {
  const t = useTranslations('filters');
  const router = useRouter();
  const isLoading = useCatalogLoadingStore((s) => s.pending);
  const startNavigation = useCatalogLoadingStore((s) => s.startNavigation);

  const options: [string, string][] = [
    ['', t('sortDefault')],
    ['price_asc', t('sortPriceAsc')],
    ['price_desc', t('sortPriceDesc')],
    ['name', t('sortName')],
    ['newest', t('sortNewest')],
  ];

  return (
    <label className="flex items-center gap-2 text-sm text-gray-600">
      {t('sort')}
      <select
        className="input-field w-auto py-1.5"
        value={value}
        disabled={isLoading}
        onChange={(e) => {
          const sp = new URLSearchParams(params);
          if (e.target.value) sp.set('sort', e.target.value);
          else sp.delete('sort');
          sp.delete('page');
          const qs = sp.toString();
          startNavigation();
          startNavigationProgress();
          router.push(qs ? `${basePath}?${qs}` : basePath, { scroll: false });
        }}
      >
        {options.map(([v, label]) => (
          <option key={v || 'default'} value={v}>
            {label}
          </option>
        ))}
      </select>
      {isLoading && <Loader size="sm" inline ariaLabel={t('sort')} />}
    </label>
  );
}
