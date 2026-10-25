'use client';

import { useEffect } from 'react';
import { useTranslations } from 'next-intl';
import Overlay from '@/components/ui/Overlay';
import { useCatalogLoadingStore } from '@/lib/catalogLoadingStore';

/**
 * Wraps catalog/search product results. Shows a scoped loading overlay while
 * URL-driven navigation is in flight; clears pending when the server sends a
 * new results payload (`contentKey`), not when the client URL alone updates.
 */
export default function CatalogResultsPanel({
  children,
  /** Stable key for the current server-rendered listing (e.g. sorted query string). */
  contentKey,
  className = '',
}: {
  children: React.ReactNode;
  contentKey: string;
  className?: string;
}) {
  const t = useTranslations('catalog');
  const pending = useCatalogLoadingStore((s) => s.pending);
  const finishNavigation = useCatalogLoadingStore((s) => s.finishNavigation);

  useEffect(() => {
    const seq = useCatalogLoadingStore.getState().navigationSeq;
    finishNavigation(seq);
  }, [contentKey, finishNavigation]);

  // Safety net: never leave the overlay stuck if navigation is abandoned.
  useEffect(() => {
    if (!pending) return;
    const timer = window.setTimeout(() => {
      useCatalogLoadingStore.getState().setPending(false);
    }, 30_000);
    return () => window.clearTimeout(timer);
  }, [pending]);

  return (
    <div className={`relative flex-1 min-w-0 ${className}`}>
      <Overlay isOpen={pending} text={t('loadingProducts')} variant="scoped" />
      <div
        className={pending ? 'pointer-events-none select-none opacity-90' : undefined}
        aria-busy={pending}
      >
        {children}
      </div>
    </div>
  );
}
