import type { Metadata } from 'next';
import { SITE_URL } from './site';

/**
 * Shared SEO metadata for non-indexable storefront routes (cart, checkout,
 * account, auth, password reset, email verification).
 *
 * ── Why `noindex` metadata and NOT a robots.txt `Disallow` ───────────────────
 * robots.txt `Disallow` stops the crawler from *fetching* the page, so it can
 * never observe a `noindex` directive on it. The URL then lingers in the index
 * as "Indexed (though blocked by robots.txt)" with an empty snippet. The
 * correct mechanism for a page that exists and should be reachable-but-not-indexed
 * is a `noindex` robots meta tag — the crawler must be allowed to fetch it.
 * robots.txt is reserved for resources that should not be crawled at all
 * (private APIs, internal endpoints), which is why those paths stay listed
 * there and service pages do not.
 *
 * ── Why these pages get a title at all ─────────────────────────────────────
 * Without one, a route inherits `metadata.title.default` from
 * `[locale]/layout.tsx`, which is the homepage's marketing title
 * ("Gadgeto — магазин комп'ютерної техніки та електроніки"). A cart or login
 * page presenting itself as the storefront homepage in search results is
 * actively misleading, so each service route passes its own short, functional
 * label. These labels are deliberately not keyword-optimised and no extra
 * on-page SEO content or H1 is introduced for these routes.
 *
 * Note: no `canonical` is emitted. A noindexed URL must not be canonicalised
 * anywhere — pointing it at the homepage would be a false consolidation
 * signal, and pointing it at itself is meaningless while it is excluded.
 */
export function noindexMetadata(title: string): Metadata {
  return {
    title,
    robots: {
      index: false,
      follow: true,
    },
  };
}
export const SITE_NAME = 'Gadgeto';

/**
 * Shared SEO helpers for the public storefront pages.
 *
 * ── Title composition ──────────────────────────────────────────────────────
 * The locale layout declares `title: { default, template: "%s | Gadgeto" }`, so
 * any page passing a plain string gets exactly one brand suffix. Values coming
 * from the database (`categories.seo_title`, `products.seo_title`) are built by
 * `backend/app/services/seo.py` and already end in "| Gadgeto", which produced a
 * doubled suffix in every snippet:
 *
 *     Комп'ютери та ноутбуки — купити в Україні | Gadgeto | Gadgeto
 *
 * {@link stripBrandSuffix} removes the stored suffix so the layout template
 * re-adds exactly one. The stored value stays untouched in the database — this
 * is a presentation fix, not a data migration.
 */

/** Remove a trailing "| Gadgeto" (and separator variants) from a stored title. */
export function stripBrandSuffix(
  title: string | null | undefined,
  brand: string = SITE_NAME,
): string {
  if (!title) return '';
  const escaped = brand.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const re = new RegExp(`\\s*[|–—-]\\s*${escaped}\\s*$`, 'i');
  let out = String(title).trim();
  // Bounded loop: guards a pathological input while still collapsing
  // "… | Gadgeto | Gadgeto | Gadgeto".
  for (let i = 0; i < 5; i += 1) {
    const next = out.replace(re, '').trim();
    if (next === out) break;
    out = next;
  }
  return out;
}

/** First non-empty trimmed string, or `undefined`. */
export function firstNonEmpty(
  ...values: (string | null | undefined)[]
): string | undefined {
  for (const value of values) {
    const trimmed = (value ?? '').trim();
    if (trimmed) return trimmed;
  }
  return undefined;
}

// ── absolute URLs, breadcrumbs & JSON-LD ─────────────────────────────────────

export type BreadcrumbEntry = { name: string; path: string };

/**
 * Absolute URL for a site-relative path.
 *
 * `path` is a decoded site path such as `/catalog/komplektuyuchi`. Any
 * non-ASCII segment is percent-encoded, so a future non-Latin slug still yields
 * a canonical URL instead of raw Unicode inside JSON-LD. Every URL the frontend
 * publishes goes through here, which guarantees `SITE_URL` is used rather than a
 * hardcoded origin.
 */
export function absoluteSiteUrl(path: string): string {
  const normalized = path.startsWith('/') ? path : `/${path}`;
  return `${SITE_URL}${encodeURI(normalized)}`;
}

/**
 * `BreadcrumbList` JSON-LD mirroring the visible breadcrumb trail.
 *
 * The trail must be exactly what the page renders, root-first, current page
 * last. Every `item` is an absolute URL; nothing is invented. Returns `null` for
 * an empty trail so callers can skip the script tag entirely.
 */
export function breadcrumbListJsonLd(
  trail: BreadcrumbEntry[],
): Record<string, unknown> | null {
  if (trail.length === 0) return null;

  return {
    '@context': 'https://schema.org',
    '@type': 'BreadcrumbList',
    itemListElement: trail.map((entry, index) => ({
      '@type': 'ListItem',
      position: index + 1,
      name: entry.name,
      item: absoluteSiteUrl(entry.path),
    })),
  };
}

export type ItemListEntry = { name: string; path: string };

/**
 * `ItemList` JSON-LD for the products *actually rendered on this page*.
 *
 * Callers must pass only items present in the HTML. The catalogue paginates, so
 * this is one page's worth of products, never the whole category —
 * `numberOfItems` reflects the rendered slice, not the category total. Returns
 * `null` when nothing is rendered, so a page showing only subcategories never
 * claims to list products it does not display.
 */
export function itemListJsonLd(
  items: ItemListEntry[],
): Record<string, unknown> | null {
  if (items.length === 0) return null;

  return {
    '@context': 'https://schema.org',
    '@type': 'ItemList',
    numberOfItems: items.length,
    itemListElement: items.map((item, index) => ({
      '@type': 'ListItem',
      position: index + 1,
      name: item.name,
      url: absoluteSiteUrl(item.path),
    })),
  };
}

// ── Open Graph image ─────────────────────────────────────────────────────────

/**
 * Declared pixel size for Open Graph images.
 *
 * Facebook/LinkedIn/X render best at 1200×630. These attributes are advisory
 * hints — the asset itself decides the rendered size — but declaring them saves
 * crawlers an extra fetch to learn the dimensions.
 */
export const OG_IMAGE_DIMENSIONS = { width: 1200, height: 630 };

/**
 * Site-wide fallback Open Graph image.
 *
 * The repository has no dedicated branded OG asset and this task must not
 * fabricate one, so this points at a real image that ships in `public/` and
 * therefore resolves regardless of database state. Swap for a proper 1200×630
 * brand asset when one is produced.
 */
export const SITE_OG_IMAGE_PATH = '/images/categories/category-real/components.jpg';

/**
 * Resolve an OG image reference to an absolute URL.
 *
 * - empty        → the site fallback above
 * - absolute URL → passed through unchanged (supplier CDN product images)
 * - site path    → resolved against `SITE_URL` and percent-encoded
 *
 * Never returns a relative URL, which social crawlers cannot resolve.
 */
export function ogImageUrl(candidate?: string | null): string {
  const value = (candidate ?? '').trim();
  if (!value) return absoluteSiteUrl(SITE_OG_IMAGE_PATH);
  if (/^https?:\/\//i.test(value)) return value;
  return absoluteSiteUrl(value);
}

// ── rendering of DB-authored HTML ────────────────────────────────────────────

/**
 * Tags allowed in category descriptions authored through the admin.
 *
 * `categories.description` is rendered as HTML, so it must never reach
 * `dangerouslySetInnerHTML` unfiltered. The project has no sanitiser
 * dependency and the 147 existing descriptions use only these formatting tags,
 * so an allowlist is both sufficient and auditable. Everything else — including
 * all attributes — is dropped.
 */
const ALLOWED_TAGS = new Set([
  'p', 'br', 'ul', 'ol', 'li',
  'h2', 'h3', 'strong', 'em', 'b', 'i',
  'a',
]);

const ALLOWED_ATTRS: Record<string, Set<string>> = {
  a: new Set(['href', 'title']),
};

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/**
 * Sanitise admin-authored category HTML.
 *
 * Allowlists tag names, drops every attribute except `href`/`title` on anchors,
 * and rejects `href` values that are not http(s), relative, mailto or a
 * fragment — so `javascript:` and `data:` URLs cannot survive. `<script>`,
 * `<style>`, `<iframe>`, `<object>` and `<embed>` are removed together with
 * their contents, so no inner text is resurrected as visible copy.
 */
export function sanitizeSeoHtml(html: string | null | undefined): string {
  if (!html) return '';

  let out = html.replace(
    /<\s*(script|style|iframe|object|embed)\b[\s\S]*?<\s*\/\s*\1\s*>/gi,
    '',
  );
  out = out.replace(/<\s*(script|style|iframe|object|embed)\b[^>]*>/gi, '');

  out = out.replace(
    /<\s*(\/?)\s*([a-zA-Z][a-zA-Z0-9]*)\b([^>]*)>/g,
    (_match, closing: string, rawName: string, rawAttrs: string) => {
      const name = rawName.toLowerCase();
      if (!ALLOWED_TAGS.has(name)) return '';
      if (closing) return `</${name}>`;

      const allowed = ALLOWED_ATTRS[name];
      if (!allowed) return `<${name}>`;

      const kept: string[] = [];
      const attrRe =
        /([a-zA-Z_:][a-zA-Z0-9_:.-]*)\s*=\s*("([^"]*)"|'([^']*)'|([^\s"'>]+))/g;
      let attr: RegExpExecArray | null;
      while ((attr = attrRe.exec(rawAttrs)) !== null) {
        const attrName = attr[1].toLowerCase();
        if (!allowed.has(attrName)) continue;
        const value = attr[3] ?? attr[4] ?? attr[5] ?? '';
        if (attrName === 'href') {
          const href = value.trim();
          if (!/^(https?:\/\/|\/|#|mailto:)/i.test(href)) continue;
          kept.push(`href="${escapeHtml(href)}"`);
        } else {
          kept.push(`${attrName}="${escapeHtml(value)}"`);
        }
      }

      return `<${name}${kept.length ? ' ' + kept.join(' ') : ''}>`;
    },
  );

  return out.trim();
}

/** True when the sanitised HTML would render visible text. */
export function hasRenderableHtml(html: string | null | undefined): boolean {
  if (!html) return false;
  return sanitizeSeoHtml(html).replace(/<[^>]*>/g, '').trim().length > 0;
}
