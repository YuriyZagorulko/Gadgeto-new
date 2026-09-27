import {NextResponse, type NextRequest} from 'next/server';
import createMiddleware from 'next-intl/middleware';
import {routing} from './i18n/routing';

/**
 * Locale negotiation & routing middleware:
 * - serves unprefixed URLs in the default locale (uk), keeping the existing
 *   URL structure intact;
 * - remembers the visitor's choice via the NEXT_LOCALE cookie;
 * - detects the initial locale from the Accept-Language header.
 * When a new locale is added to `routing.ts`, prefixed routes (e.g. /en/*)
 * start working automatically with no further changes here.
 */
const intlMiddleware = createMiddleware(routing);

const API_BASE = (
  process.env.BACKEND_INTERNAL_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  'http://backend:8000'
).replace(/\/+$/, '');

/**
 * Matches `/product/{slug}` and `/{locale}/product/{slug}`. The locale is
 * optional and preceded by its own slash, so the leading `\/?` is required
 * before the locale group.
 * Capture 1 = optional locale (capturing, not `(?:...)` — the indices below
 * depend on it), capture 2 = slug. Indexed groups rather than named ones: the
 * project's TS target predates ES2018, where named groups are unavailable.
 */
const PRODUCT_PATH_RE = /^\/?([a-z]{2}(?:-[A-Z]{2})?)?\/?product\/([^/]+)$/;

type AliasResponse = {target: string | null; redirect: boolean};

/**
 * Rewrite a historical product URL onto its current one with a single 301.
 *
 * Why middleware and not the page component: `permanentRedirect()` in the App
 * Router emits **308**, which search engines handle inconsistently for a
 * permanent historical-URL move. 301 is the status the SEO policy requires, and
 * middleware is the layer that can emit it.
 *
 * Safety properties, in order of importance:
 *
 * 1. **Fail open.** If the backend is unreachable or errors, the request is
 *    handed to the normal routing pipeline. An alias lookup must never turn a
 *    working product page into a 500.
 * 2. **Only the requested path is touched.** A redirect is issued only when the
 *    resolver confirms a target; a broken alias, a cycle or a conflict simply
 *    returns "no redirect" and the request falls through to the product route,
 *    which renders the product (200) or a 404.
 * 3. **Locale and query string are preserved.** The locale prefix present in
 *    the request is re-applied to the target, and the query string rides along
 *    untouched, so `/uk/product/old?utm_source=x` becomes
 *    `/uk/product/current?utm_source=x`.
 */
async function handleProductAlias(request: NextRequest): Promise<NextResponse | null> {
  const {pathname} = request.nextUrl;
  const match = PRODUCT_PATH_RE.exec(pathname);
  if (!match) return null;

  const [, locale, slug] = match;
  let alias: AliasResponse | null = null;
  try {
    const url = new URL('/api/v1/resolve-alias', API_BASE);
    url.searchParams.set('slug', slug);
    const res = await fetch(url.toString(), {cache: 'no-store'});
    if (res.ok) {
      alias = (await res.json()) as AliasResponse;
    }
  } catch {
    // Backend down or slow: fail open.
    return null;
  }

  // No target => not a redirectable alias. Fall through to normal routing,
  // which serves the current product or a proper 404.
  if (!alias?.redirect || !alias.target) return null;

  const target = new URL(request.nextUrl.toString());
  const prefix = locale ? `/${locale}` : '';
  target.pathname = `${prefix}/product/${alias.target}`;
  return NextResponse.redirect(target, 301);
}

export default async function middleware(request: NextRequest) {
  const redirected = await handleProductAlias(request);
  if (redirected) return redirected;
  return intlMiddleware(request);
}

export const config = {
  // Skip API routes, Next.js internals and all static files.
  matcher: '/((?!api|_next|_vercel|.*\\..*).*)',
};
