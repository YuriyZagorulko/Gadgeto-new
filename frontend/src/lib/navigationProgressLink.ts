export type NavigationLocation = {
  origin: string;
  pathname: string;
  search: string;
  hash: string;
};

export type NavigationClick = {
  defaultPrevented: boolean;
  button: number;
  metaKey: boolean;
  ctrlKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
};

/**
 * Whether a click on an anchor should start the global navigation progress bar.
 * Pure function — safe to unit test without a browser.
 */
export function shouldStartNavigationProgress(
  anchor: Pick<HTMLAnchorElement, 'href' | 'target' | 'download' | 'getAttribute'>,
  event: NavigationClick,
  location: NavigationLocation,
): boolean {
  if (event.defaultPrevented) return false;
  if (event.button !== 0) return false;
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return false;
  if (anchor.target === '_blank') return false;
  if (anchor.getAttribute('download') !== null) return false;

  const rawHref = anchor.getAttribute('href');
  if (!rawHref) return false;

  const trimmed = rawHref.trim();
  if (
    trimmed.startsWith('mailto:') ||
    trimmed.startsWith('tel:') ||
    trimmed.startsWith('javascript:')
  ) {
    return false;
  }

  let url: URL;
  try {
    url = new URL(anchor.href, location.origin);
  } catch {
    return false;
  }

  if (url.origin !== location.origin) return false;

  const samePath = url.pathname === location.pathname && url.search === location.search;
  if (samePath) {
    // Hash-only or exact same URL — not a route change.
    return false;
  }

  return true;
}
