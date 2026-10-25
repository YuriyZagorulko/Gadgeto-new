'use client';

import {useMemo} from 'react';
import {useBaseRouter} from './navigationCore';
import {startNavigationProgress} from '@/lib/navigationProgressStore';

/** Locale-aware router that starts the global navigation progress bar on push/replace. */
export function useRouter() {
  const router = useBaseRouter();

  return useMemo(
    () => ({
      ...router,
      push(
        href: Parameters<typeof router.push>[0],
        options?: Parameters<typeof router.push>[1],
      ) {
        startNavigationProgress();
        return router.push(href, options);
      },
      replace(
        href: Parameters<typeof router.replace>[0],
        options?: Parameters<typeof router.replace>[1],
      ) {
        startNavigationProgress();
        return router.replace(href, options);
      },
    }),
    [router],
  );
}
