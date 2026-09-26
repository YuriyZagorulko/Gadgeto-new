/**
 * Tests for the robots/noindex split.
 *
 * The regression these guard: nine routes were BOTH `Disallow`ed in robots.txt
 * AND marked `noindex`. A `Disallow`ed URL is never fetched, so the crawler can
 * never observe its `noindex`, and the URL survives in the index as
 * "Indexed (though blocked by robots.txt)".
 *
 * Two distinct groups are asserted here:
 *   A. service pages  — must be crawlable, must carry `noindex` metadata
 *   B. private paths  — must stay `Disallow`ed in robots.txt
 */
const assert = require('node:assert/strict');
const test = require('node:test');
const { load } = require('./helpers/loadTs.cjs');

const { noindexMetadata } = load('../src/lib/seo.ts');
const robots = load('../src/app/robots.ts').default;

// ── Group B: private / technical paths stay blocked ──────────────────────────

test('private API paths remain disallowed in robots.txt', () => {
  const rules = robots().rules;
  const disallow = rules.flatMap((r) => r.disallow ?? []);

  assert.ok(disallow.includes('/api/'), '/api/ must stay disallowed');
});

test('crawler still gets an explicit allow for the storefront', () => {
  const rules = robots().rules;
  assert.ok(rules.some((r) => r.allow === '/'));
  assert.ok(rules.every((r) => r.userAgent === '*'));
});

// ── Group A: service pages must NOT be blocked ───────────────────────────────

const SERVICE_ROUTES = [
  '/search',
  '/cart',
  '/checkout',
  '/checkout/success',
  '/account',
  '/login',
  '/register',
  '/forgot-password',
  '/reset-password',
  '/verify-email',
];

test('no service route is disallowed in robots.txt', () => {
  const disallow = robots().rules.flatMap((r) => r.disallow ?? []);

  for (const route of SERVICE_ROUTES) {
    assert.ok(
      !disallow.includes(route),
      `${route} must stay crawlable so its noindex can be observed (found in robots.txt)`,
    );
  }
});

test('robots.txt disallow list is limited to private/technical paths', () => {
  const disallow = robots().rules.flatMap((r) => r.disallow ?? []);

  // Everything a crawler legitimately needs must remain reachable.
  for (const mustBeOpen of ['/', '/media/', '/sitemap/', '/catalog', '/product/']) {
    assert.ok(
      !disallow.some((d) => mustBeOpen !== '/' && d === mustBeOpen),
      `${mustBeOpen} must not be disallowed`,
    );
  }
  assert.deepEqual(disallow, ['/api/']);
});

test('robots.txt still advertises the sitemap', () => {
  assert.match(robots().sitemap, /\/sitemap\.xml$/);
});

// ── Group A: service pages must carry noindex ────────────────────────────────

test('noindexMetadata emits noindex + follow and no canonical', () => {
  const meta = noindexMetadata('Кошик');

  assert.equal(meta.title, 'Кошик');
  assert.deepEqual(meta.robots, { index: false, follow: true });
  // A noindexed URL must not be canonicalised anywhere.
  assert.equal(meta.alternates, undefined);
  assert.equal(meta.canonical, undefined);
});

test('noindexMetadata never opts into indexing', () => {
  for (const title of ['', 'Вхід', 'Мій акаунт', 'Підтвердження email']) {
    const meta = noindexMetadata(title);
    assert.equal(meta.robots.index, false);
    assert.equal(meta.robots.follow, true);
  }
});

test('noindexMetadata carries no openGraph/twitter payload', () => {
  const meta = noindexMetadata('Кошик');
  // Service pages must not present themselves as shareable landing pages.
  assert.equal(meta.openGraph, undefined);
  assert.equal(meta.twitter, undefined);
});
