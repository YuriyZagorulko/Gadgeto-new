/**
 * Single source of truth for public URL construction (metadataBase,
 * canonical/OG URLs, JSON-LD, sitemap).
 *
 * Configured via environment:
 *
 *   production: NEXT_PUBLIC_SITE_URL=https://gadgeto.com.ua   (REQUIRED)
 *   dev:        NEXT_PUBLIC_SITE_URL=http://localhost:3000    (optional)
 *
 * `NEXT_PUBLIC_*` vars are baked into the client bundle at build time, so the
 * value must be present both as a build arg and at runtime (docker-compose
 * passes it through; production sets it in the deployment environment).
 *
 * ── Why this is validated instead of defaulted ─────────────────────────────
 * Every absolute URL the storefront emits (metadataBase → canonical, og:url,
 * Product `offers.url`, sitemap `<loc>`, JSON-LD `url`) is derived from this
 * single constant. A silent `http://localhost:3000` fallback in production
 * therefore does not degrade gracefully — it emits canonicals pointing at an
 * origin nobody can reach, which is a de-indexing condition that is very hard
 * to diagnose after the fact.
 *
 * So: in production the app refuses to start/build without a valid, non-local
 * public origin. In development the localhost fallback is kept so `npm run dev`
 * works with no configuration.
 */

/** Development-only fallback origin. Never valid in production. */
const DEV_FALLBACK_SITE_URL = 'http://localhost:3000';

/**
 * Hostnames that are never a valid public site origin.
 *
 * `::1` and `[::1]` are both listed because `URL.hostname` keeps the brackets
 * for IPv6 literals, and the value is lower-cased before lookup.
 */
const LOCAL_HOSTNAMES = new Set([
  'localhost',
  '127.0.0.1',
  '0.0.0.0',
  '::1',
  '[::1]',
]);

/**
 * Suffixes that can never resolve on the public internet.
 *
 * `localhost` / `local` are mDNS and loopback; `internal` / `intranet` /
 * `private` / `home` / `corp` / `lan` are reserved by RFC 2606 / RFC 8375 for
 * private use. A docker service name (`backend`, `frontend`) is caught by the
 * "no dot" rule in {@link isLocalOrigin}.
 */
const LOCAL_SUFFIXES = ['.localhost', '.local', '.internal', '.intranet', '.private', '.home', '.corp', '.lan'];

export type SiteUrlResolution =
  | { ok: true; value: string }
  | { ok: false; reason: string };

/** True for origins that only resolve on the machine running the app. */
export function isLocalOrigin(hostname: string): boolean {
  const host = hostname.toLowerCase();
  if (LOCAL_HOSTNAMES.has(host)) return true;
  if (LOCAL_SUFFIXES.some((suffix) => host.endsWith(suffix))) return true;
  // Docker service names and single-label hosts have no public DNS record.
  return !host.includes('.');
}

/**
 * Normalize a configured public origin, or explain why it is unusable.
 *
 * Split out as a pure function so the policy is unit-testable without
 * mutating `process.env` or relying on `NODE_ENV`.
 *
 * @param raw          Raw `NEXT_PUBLIC_SITE_URL` value (may be empty/undefined).
 * @param isProduction Whether production strictness applies.
 */
export function resolveSiteUrl(
  raw: string | undefined | null,
  isProduction: boolean,
): SiteUrlResolution {
  const configured = (raw ?? '').trim();

  if (!configured) {
    return isProduction
      ? {
          ok: false,
          reason:
            'NEXT_PUBLIC_SITE_URL is required in production. It provides metadataBase, ' +
            'canonical, og:url, Product offers.url and sitemap <loc>. ' +
            'Set it to the public origin (e.g. https://gadgeto.com.ua).',
        }
      : { ok: true, value: DEV_FALLBACK_SITE_URL };
  }

  let parsed: URL;
  try {
    parsed = new URL(configured);
  } catch {
    return {
      ok: false,
      reason: isProduction
        ? `NEXT_PUBLIC_SITE_URL="${configured}" is not an absolute URL. ` +
          'Use a full origin including the scheme, e.g. https://gadgeto.com.ua.'
        : `NEXT_PUBLIC_SITE_URL="${configured}" is not an absolute URL; ` +
          `falling back to ${DEV_FALLBACK_SITE_URL}.`,
    };
  }

  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return {
      ok: false,
      reason: isProduction
        ? `NEXT_PUBLIC_SITE_URL="${configured}" must use http: or https:.`
        : `NEXT_PUBLIC_SITE_URL="${configured}" must use http: or https:; ` +
          `falling back to ${DEV_FALLBACK_SITE_URL}.`,
    };
  }

  if (isProduction && isLocalOrigin(parsed.hostname)) {
    return {
      ok: false,
      reason:
        `NEXT_PUBLIC_SITE_URL="${configured}" points at a local host. ` +
        'Production canonical/og:url must be the public origin.',
    };
  }

  // Keep a path prefix if one was configured (e.g. a sub-path deployment),
  // but never emit a trailing slash so joins produce `/path`, not `/path//x`.
  const pathname = parsed.pathname.replace(/\/+$/, '');
  return { ok: true, value: `${parsed.origin}${pathname}` };
}

function readIsProduction(): boolean {
  return process.env.NODE_ENV === 'production';
}

const resolution = resolveSiteUrl(process.env.NEXT_PUBLIC_SITE_URL, readIsProduction());

if (!resolution.ok) {
  // Fail fast, in both `next build` and `next start`: a production bundle that
  // cannot resolve its own public origin is worse than a failed deployment.
  throw new Error(`[site] ${resolution.reason}`);
}

/** Public site origin, without a trailing slash. */
export const SITE_URL = resolution.value;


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
