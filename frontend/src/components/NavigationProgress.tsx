'use client';

import {useEffect, useRef} from 'react';
import {usePathname, useSearchParams} from 'next/navigation';
import {clsx} from 'clsx';
import {
  finishNavigationProgress,
  startNavigationProgress,
  useNavigationProgressStore,
} from '@/lib/navigationProgressStore';
import {shouldStartNavigationProgress} from '@/lib/navigationProgressLink';

function NavigationProgressBar({active}: {active: boolean}) {
  return (
    <div
      className={clsx(
        'pointer-events-none fixed inset-x-0 top-0 z-[110] h-0.5 overflow-hidden transition-opacity duration-150',
        active ? 'opacity-100' : 'opacity-0',
      )}
      role="progressbar"
      aria-hidden={!active}
      aria-busy={active}
    >
      <div
        className={clsx(
          'h-full w-full origin-left bg-blue-600',
          active ? 'navigation-progress-bar-active' : '',
        )}
      />
    </div>
  );
}

/** Listens for internal link clicks and route settles to drive the progress bar. */
export default function NavigationProgress() {
  const active = useNavigationProgressStore((s) => s.active);
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const queryKey = searchParams.toString();
  const settleRef = useRef(0);

  useEffect(() => {
    const onClick = (event: MouseEvent) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      const anchor = target.closest('a');
      if (!(anchor instanceof HTMLAnchorElement)) return;

      if (
        !shouldStartNavigationProgress(anchor, event, {
          origin: window.location.origin,
          pathname: window.location.pathname,
          search: window.location.search,
          hash: window.location.hash,
        })
      ) {
        return;
      }

      startNavigationProgress();
    };

    document.addEventListener('click', onClick, true);
    return () => document.removeEventListener('click', onClick, true);
  }, []);

  // Route settled (pathname or query changed) — hide after the next paint.
  useEffect(() => {
    const id = ++settleRef.current;
    const frame = requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        if (id !== settleRef.current) return;
        finishNavigationProgress();
      });
    });
    return () => cancelAnimationFrame(frame);
  }, [pathname, queryKey]);

  // Browser back/forward: URL updates without a click — bar may not have started; still finish.
  useEffect(() => {
    const onPopState = () => {
      finishNavigationProgress();
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  return <NavigationProgressBar active={active} />;
}
