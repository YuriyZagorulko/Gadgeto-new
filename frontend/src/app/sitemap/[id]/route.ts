import { API_BASE, SITE_URL, escapeXml } from '@/lib/site';

/**
 * Sitemap chunk route (/sitemap/pages.xml, /sitemap/categories.xml,
 * /sitemap/products-N.xml — see the index route for the architecture).
 *
 * Products include out-of-stock items on purpose: a stock change does not
 * invalidate the canonical product URL (the page itself reflects current
 * availability), so these URLs must stay discoverable to crawlers.
 * `lastmod` uses the import timestamp (date precision only, to avoid
 * timezone ambiguity between DB and search engines).
 */
const PRODUCTS_PER_SITEMAP = 5000;

export const revalidate = 3600;

/** Canonical static informational pages (locale-unprefixed). */
const STATIC_PATHS = [
  '/',
  '/catalog',
  '/about-us',
  '/contacts',
  '/dogovir-oferty',
  '/dostavka-i-oplata',
  '/guarantee',
  '/privacy_policy',
  '/questions-faq',
  '/return-instruction',
];

interface SitemapEntry {
  slug: string;
  updated?: string | null;
  children?: SitemapEntry[];
  /**
   * Server-side indexability verdict. Present on category nodes so the sitemap
   * can exclude exactly what the page marks `noindex` — see the `categories`
   * branch below.
   */
  is_indexable?: boolean;
}

function urlEntry(loc: string, lastmod?: string | null): string {
  const lm = lastmod ? `<lastmod>${lastmod}</lastmod>` : '';
  return `  <url><loc>${toXmlUrl(loc)}</loc>${lm}</url>`;
}

/**
 * Sitemap protocol requires URIs, not IRIs: non-ASCII (Cyrillic) slugs must
 * be percent-encoded. WHATWG URL serialization does exactly that for the
 * path; encodeURI is the fallback for anything URL rejects (e.g. spaces).
 */
function toXmlUrl(loc: string): string {
  try {
    return new URL(loc).href;
  } catch {
    return encodeURI(loc);
  }
}

function urlset(entries: string[]): Response {
  const xml =
    `<?xml version="1.0" encoding="UTF-8"?>\n` +
    `<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n` +
    entries.join('\n') +
    `\n</urlset>\n`;
  return new Response(xml, {
    headers: {
      'Content-Type': 'application/xml',
      'Cache-Control': 'public, max-age=3600',
    },
  });
}

function notFound(): Response {
  return new Response('Not Found', { status: 404 });
}

/** Flatten the nested category tree returned by /api/v1/categories. */
function flattenCategories(nodes: SitemapEntry[], out: SitemapEntry[] = []): SitemapEntry[] {
  for (const node of nodes ?? []) {
    if (node?.slug) out.push(node);
    if (Array.isArray(node?.children)) flattenCategories(node.children as SitemapEntry[], out);
  }
  return out;
}

export async function GET(
  _req: Request,
  { params }: { params: Promise<{ id: string }> },
): Promise<Response> {
  const { id: rawId } = await params;
  const id = rawId?.endsWith('.xml') ? rawId.slice(0, -4) : null;
  if (!id) return notFound();

  if (id === 'pages') {
    return urlset(
      STATIC_PATHS.map((p) => urlEntry(`${SITE_URL}${p}`)),
    );
  }

  if (id === 'categories') {
    try {
      const res = await fetch(new URL('/api/v1/categories', API_BASE).toString(), {
        cache: 'no-store',
      });
      if (!res.ok) return notFound();
      const data = await res.json();
      // The API already omits inactive categories (they 404) and stamps every
      // node with the server-side indexability verdict. Filtering on that same
      // flag is what keeps the sitemap and the page from ever disagreeing: a
      // noindexed category cannot appear here, and an indexable one always does.
      //
      // `is_indexable` is read as `!== false` so a node missing the field is
      // treated as indexable — a partial response must never silently drop URLs.
      const cats = flattenCategories(
        ((data?.items ?? []) as SitemapEntry[]).filter(
          (c) => (c as { is_indexable?: boolean })?.is_indexable !== false,
        ),
      );
      if (cats.length === 0) return notFound();
      return urlset(
        cats.map((c) => urlEntry(`${SITE_URL}/catalog/${c.slug}`)),
      );
    } catch {
      return notFound();
    }
  }

  // products-<chunk>.xml
  const match = /^products-([1-9]\d*)$/.exec(id);
  if (!match) return notFound();
  const chunk = Number(match[1]);
  const offset = (chunk - 1) * PRODUCTS_PER_SITEMAP;
  try {
    const res = await fetch(
      new URL(
        `/api/v1/sitemap/entries?offset=${offset}&limit=${PRODUCTS_PER_SITEMAP}`,
        API_BASE,
      ).toString(),
      { cache: 'no-store' },
    );
    if (!res.ok) return notFound();
    const data = await res.json();
    const items: SitemapEntry[] = data?.items ?? [];
    // Out-of-range chunk (empty page) → 404; the index never lists it.
    if (items.length === 0) return notFound();
    return urlset(
      items.map((i) =>
        urlEntry(`${SITE_URL}/product/${i.slug}`, i.updated ?? undefined),
      ),
    );
  } catch {
    return notFound();
  }
}
