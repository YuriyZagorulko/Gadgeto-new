/**
 * Locale-aware navigation utilities.
 *
 * Use these instead of `next/link` / `next/navigation` so that internal
 * links and programmatic navigations automatically stay consistent with
 * the active locale configuration.
 */
export {Link, redirect, usePathname, getPathname} from './navigationCore';
export {useRouter} from './useProgressRouter';
