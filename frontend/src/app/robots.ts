import type { MetadataRoute } from 'next';
import { SITE_URL } from '@/lib/site';

/**
 * robots.txt for the storefront.
 *
 * - Public SEO pages (home, catalog, product, info pages) are crawlable.
 * - Service/utility areas that must not be crawled are disallowed. This is a
 *   crawl directive only, NOT a noindex replacement (noindex meta on those
 *   pages is a separate task from the SEO audit).
 * - Product and category pages are never blocked. Product images are served
 *   from the same origin (`/media/*` rewrites + supplier-hosted images), so
 *   no image paths are blocked.
 * - Sitemap index reference points at the generated sitemap architecture:
 *   /sitemap.xml (index) -> /sitemap/pages.xml, /sitemap/categories.xml,
 *   /sitemap/products-N.xml.
 */
export default function robots(): MetadataRoute.Robots {
  return {
    rules: [
      {
        userAgent: '*',
        allow: '/',
        disallow: [
          '/api/',
          '/search',
          '/cart',
          '/checkout',
          '/account',
          '/login',
          '/register',
          '/forgot-password',
          '/reset-password',
          '/verify-email',
        ],
      },
    ],
    sitemap: `${SITE_URL}/sitemap.xml`,
  };
}
