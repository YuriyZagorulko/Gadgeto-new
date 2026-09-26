import type { MetadataRoute } from 'next';
import { SITE_URL } from '@/lib/site';

/**
 * robots.txt for the storefront.
 *
 * ── What belongs here and what does not ─────────────────────────────────────
 * robots.txt is a *crawl control* file, not an *indexing* control file. It can
 * only say "fetch this" or "do not fetch this". It cannot say "fetch it, then
 * drop it from the index" — a `Disallow`ed URL is never fetched, so any
 * `noindex` directive on it is never observed and the URL can linger as
 * "Indexed (though blocked by robots.txt)".
 *
 * The rules are therefore split in two:
 *
 *   A. Pages that must stay crawlable so the crawler can SEE their
 *      `noindex, follow` robots meta tag (emitted by `noindexMetadata()` in
 *      `lib/seo.ts` from each route's `layout.tsx`):
 *        /search, /cart, /checkout, /checkout/success, /account,
 *        /login, /register, /forgot-password, /reset-password, /verify-email
 *      These are deliberately NOT listed here. They were previously
 *      `Disallow`ed *and* `noindex`ed, which is the contradictory combination
 *      described above.
 *
 *   B. Resources that should never be crawled at all, where robots.txt is the
 *      correct and only mechanism:
 *        /api/ — the backend API proxied through this origin (auth, cart,
 *                checkout, Nova Poshta lookups, admin-adjacent endpoints).
 *                These are JSON endpoints with no indexable content, and some
 *                are session-scoped.
 *
 * Also intentionally NOT blocked, because crawlers need them:
 *   /media/*    — product images; blocking them would break image search.
 *   /sitemap/*  — the generated sitemap chunks referenced from sitemap.xml.
 *   /robots.txt, /sitemap.xml — the discovery entry points themselves.
 *
 * Public SEO pages (home, /catalog, /catalog/{slug}, /product/{slug}, static
 * informational pages) are never blocked. Product and category images are
 * served from the same origin, so no image path is blocked.
 *
 * Sitemap index reference: /sitemap.xml (index) -> /sitemap/pages.xml,
 * /sitemap/categories.xml, /sitemap/products-N.xml.
 */
export default function robots(): MetadataRoute.Robots {
  return {
    rules: [
      {
        userAgent: '*',
        allow: '/',
        disallow: [
          // Category B only: private/technical endpoints. See notes above.
          '/api/',
        ],
      },
    ],
    sitemap: `${SITE_URL}/sitemap.xml`,
  };
}
