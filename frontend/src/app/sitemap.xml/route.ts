import { API_BASE, SITE_URL, escapeXml } from '@/lib/site';

/**
 * Sitemap INDEX route (/sitemap.xml).
 *
 * Architecture for a 10k+ product catalog (Google limit: 50k URLs / 50MB per
 * file — chunks stay far below it):
 *
 *   /sitemap.xml            → sitemap index (this route)
 *   /sitemap/pages.xml      → home + static informational pages
 *   /sitemap/categories.xml → all active categories (flat, canonical paths)
 *   /sitemap/products-N.xml → product URL chunks (5000 per file, incl. OOS)
 *
 * Only canonical, locale-unprefixed URLs are listed (default locale `uk` is
 * served without a prefix per i18n `localePrefix: 'as-needed'`). Search,
 * cart, checkout, auth, filter and sort URLs are intentionally excluded.
 * The chunk count is derived live from the product total, so new chunks
 * appear automatically as the catalog grows.
 */

/** Product URLs per sitemap file (safe margin under the 50k URL limit). */
const PRODUCTS_PER_SITEMAP = 5000;

export const revalidate = 3600;

export async function GET(): Promise<Response> {
  let productChunks = 1;
  try {
    const res = await fetch(
      new URL('/api/v1/sitemap/entries?offset=0&limit=1', API_BASE).toString(),
      { cache: 'no-store' },
    );
    if (res.ok) {
      const data = await res.json();
      const total = Number(data?.total) || 0;
      productChunks = Math.max(1, Math.ceil(total / PRODUCTS_PER_SITEMAP));
    }
  } catch {
    // Backend unavailable: fall back to a single product chunk so the index
    // stays syntactically valid instead of failing the whole route.
  }

  const entries = [
    `${SITE_URL}/sitemap/pages.xml`,
    `${SITE_URL}/sitemap/categories.xml`,
    ...Array.from(
      { length: productChunks },
      (_, i) => `${SITE_URL}/sitemap/products-${i + 1}.xml`,
    ),
  ];

  const xml =
    `<?xml version="1.0" encoding="UTF-8"?>\n` +
    `<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n` +
    entries
      .map((loc) => `  <sitemap><loc>${escapeXml(loc)}</loc></sitemap>`)
      .join('\n') +
    `\n</sitemapindex>\n`;

  return new Response(xml, {
    headers: {
      'Content-Type': 'application/xml',
      'Cache-Control': 'public, max-age=3600',
    },
  });
}
