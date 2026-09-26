/**
 * Wiring tests for route-level metadata.
 *
 * These are static assertions over the App Router sources. They exist because
 * the SEO audit found the *absence* of metadata on whole routes — a class of
 * regression that is invisible until a crawler sees it, and that no unit test
 * of a helper would catch. They lock in the wiring; the behaviour itself is
 * verified against the running app separately.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { load, SRC } = require('./helpers/loadTs.cjs');

const APP = path.join(SRC, 'app');

function readSource(...segments) {
  return fs.readFileSync(path.join(APP, ...segments), 'utf8');
}

function exists(...segments) {
  return fs.existsSync(path.join(APP, ...segments));
}

// ── Service routes must attach noindex metadata ─────────────────────────────

const SERVICE_ROUTES = [
  'cart',
  'checkout',
  'checkout/success',
  'account',
  'login',
  'register',
  'forgot-password',
  'reset-password',
  'verify-email',
];

test('every service route has a layout that applies noindex metadata', () => {
  for (const route of SERVICE_ROUTES) {
    const layout = path.join(APP, '[locale]', route, 'layout.tsx');
    assert.ok(exists('[locale]', route, 'layout.tsx'), `${route}/layout.tsx is missing`);

    const source = fs.readFileSync(layout, 'utf8');
    assert.match(
      source,
      /noindexMetadata\(/,
      `${route}/layout.tsx must call noindexMetadata()`,
    );
    assert.match(
      source,
      /export async function generateMetadata|export const metadata/,
      `${route}/layout.tsx must export metadata`,
    );
  }
});

test('service layouts resolve their title from the i18n catalogue', () => {
  // No hardcoded user-facing strings: titles come from messages/uk.json.
  for (const route of SERVICE_ROUTES) {
    const source = readSource('[locale]', route, 'layout.tsx');
    assert.match(
      source,
      /getTranslations\(/,
      `${route}/layout.tsx must use getTranslations() for its title`,
    );
  }
});

test('service layouts keep the route crawlable (no robots.txt-style blocking)', () => {
  // A layout must never try to enforce indexing via a redirect or a 404; the
  // route should stay fetchable so the crawler can read the noindex tag.
  for (const route of SERVICE_ROUTES) {
    const source = readSource('[locale]', route, 'layout.tsx');
    assert.ok(
      !/permanentRedirect|redirect\(|notFound\(\)\s*;?\s*$/m.test(source.replace(/^.*if \(!hasLocale.*$/gm, '')),
      `${route}/layout.tsx must not redirect; it should render noindex`,
    );
  }
});

// ── Public SEO pages must keep a self-referencing canonical ─────────────────
//
// [route directory relative to [locale], expected canonical]
// The homepage has an empty directory, i.e. `[locale]` itself.
const PUBLIC_PAGES = [
  ['', '/'],
  ['about-us', '/about-us'],
  ['contacts', '/contacts'],
  ['dogovir-oferty', '/dogovir-oferty'],
  ['dostavka-i-oplata', '/dostavka-i-oplata'],
  ['guarantee', '/guarantee'],
  ['privacy_policy', '/privacy_policy'],
  ['questions-faq', '/questions-faq'],
  ['return-instruction', '/return-instruction'],
  ['catalog', '/catalog'],
];

function pagePathOf(dir) {
  return dir === '' ? '[locale]/page.tsx' : `[locale]/${dir}/page.tsx`;
}

/** Canonical value a page source declares, handling the homepage's local const. */
function declaredCanonical(source) {
  const literal = source.match(/canonical:\s*'([^']*)'/);
  if (literal) return literal[1];
  // The homepage assigns the path to a local first: `const canonical = '/'`.
  const viaConst = source.match(/const canonical = '([^']*)';/);
  if (viaConst) return viaConst[1];
  return null;
}

test('homepage and every static public page emit a self-canonical', () => {
  for (const [dir, expected] of PUBLIC_PAGES) {
    const source = readSource(pagePathOf(dir));
    assert.ok(source, `source not found for ${expected}`);

    const actual = declaredCanonical(source);
    assert.ok(actual !== null, `${expected} must declare a canonical`);
    assert.equal(actual, expected, `${expected} canonical must be self, not "${actual}"`);
  }
});

test('public SEO pages never point their canonical at the homepage by mistake', () => {
  for (const [dir, expected] of PUBLIC_PAGES) {
    if (expected === '/') continue; // the homepage's canonical IS "/"
    const actual = declaredCanonical(readSource(pagePathOf(dir)));
    if (actual === null) continue;
    assert.notEqual(actual, '/', `${expected} must not canonicalise to the homepage`);
  }
});

test('category page canonical is derived from the slug and never carries filter params', () => {
  const source = readSource('[locale]', 'catalog', '[slug]', 'page.tsx');

  assert.match(
    source,
    /const canonicalPath = page > 1 \? `\/catalog\/\$\{slug\}\?page=\$\{page\}` : `\/catalog\/\$\{slug\}`;/,
    'canonical must be /catalog/{slug} (+ pagination only)',
  );
  // Filter/sort parameters must never leak into the canonical.
  assert.ok(!/canonicalPath = .*\bsort\b/.test(source), 'canonical must not include sort');
  assert.ok(!/canonicalPath = .*price_/.test(source), 'canonical must not include price');
});

test('product page canonical is self-referencing and absolute via SITE_URL', () => {
  const source = readSource('[locale]', 'product', '[slug]', 'page.tsx');

  assert.match(source, /canonical:\s*`\/product\/\$\{slug\}`/);
  // og:url and the Product JSON-LD Offer url both go through `absoluteSiteUrl`,
  // which prefixes SITE_URL (asserted in siteUrl.test.cjs). The page must not
  // build either URL by string-concatenating an origin of its own.
  assert.match(
    source,
    /url:\s*absoluteSiteUrl\(`\/product\/\$\{slug\}`\)/,
    'openGraph.url must be resolved through absoluteSiteUrl',
  );
  assert.match(
    source,
    /const productUrl = absoluteSiteUrl\(`\/product\/\$\{product\.slug\}`\)/,
    'the Product JSON-LD Offer url must be resolved through absoluteSiteUrl',
  );
  assert.match(source, /offers:\s*\{[\s\S]*?url:\s*productUrl/);
  assert.ok(
    !/url:\s*`\$\{SITE_URL\}/.test(source),
    'product page must not concatenate an origin literal; use absoluteSiteUrl',
  );
});

// ── Root layout: metadataBase must come from SITE_URL ───────────────────────

test('locale layout derives metadataBase from SITE_URL', () => {
  const source = readSource('[locale]', 'layout.tsx');

  assert.match(source, /metadataBase:\s*new URL\(SITE_URL\)/);
  assert.ok(!/metadataBase:\s*['"`]http/.test(source), 'metadataBase must not be a literal origin');
  assert.ok(!source.includes('localhost'), 'locale layout must not mention localhost');
});
