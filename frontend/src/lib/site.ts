/**
 * Single source of truth for public URL construction (metadataBase,
 * canonical/OG URLs, JSON-LD, sitemap). Never hardcode the production
 * domain here — it is provided via environment:
 *
 *   production: NEXT_PUBLIC_SITE_URL=https://gadgeto.com.ua
 *   dev:        NEXT_PUBLIC_SITE_URL=http://localhost:3000
 *
 * `NEXT_PUBLIC_*` vars are baked into the client bundle at build time, so
 * the value must be present both as a build arg and at runtime (docker-compose
 * passes it through; production sets it in the deployment environment).
 */
export const SITE_URL = (
  process.env.NEXT_PUBLIC_SITE_URL || 'http://localhost:3000'
).replace(/\/+$/, '');

/** Backend API origin for server-side fetches (sitemap, SSR pages).
 *
 * This module is imported ONLY by server components / route handlers, so the
 * Docker-internal origin is preferred. `NEXT_PUBLIC_API_URL` remains a fallback
 * for dev setups; it is never required here and must not be the public origin
 * (a public URL would make these module-scope fetches loop back through the
 * frontend rewrite).
 */
export const API_BASE = (
  process.env.BACKEND_INTERNAL_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  'http://backend:8000'
).replace(/\/+$/, '');

/** Convert a possibly-relative URL to an absolute one (JSON-LD, sitemaps). */
export function absoluteUrl(url: string): string {
  if (!url) return '';
  if (/^https?:\/\//i.test(url)) return url;
  return `${SITE_URL}${url.startsWith('/') ? url : `/${url}`}`;
}

/** Escape a string for inclusion in XML (sitemap loc values). */
export function escapeXml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}
