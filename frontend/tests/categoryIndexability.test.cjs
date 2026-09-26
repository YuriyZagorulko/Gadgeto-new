/**
 * Phase 6 — category indexability, sitemap sync and navigation consistency.
 *
 * The single source of truth is the server-side verdict
 * (`backend/app/services/category_indexability.py`) which the API returns as
 * `is_indexable`. The page metadata, the sitemap and the sidebar all consume
 * that one flag.
 *
 * The load-bearing regression: a category with **zero products today must stay
 * indexable**. This store is supplier-driven — 16,206 of 23,110 products are
 * currently unavailable and that moves with every feed — so a stock-driven
 * indexability rule would be a temporary condition making a permanent SEO
 * decision. Several of these assertions exist specifically to fail if someone
 * reintroduces an inventory threshold.
 */
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');

const APP = path.resolve(__dirname, '..', 'src', 'app');
const SRC = path.resolve(__dirname, '..', 'src');
const read = (...p) => fs.readFileSync(path.join(...p), 'utf8');

const CATEGORY_PAGE = read(APP, '[locale]', 'catalog', '[slug]', 'page.tsx');
const SITEMAP_ROUTE = read(APP, 'sitemap', '[id]', 'route.ts');
const SIDEBAR = read(SRC, 'components', 'FiltersSidebar.tsx');
const NAVIGATION = read(SRC, 'lib', 'navigation.ts');
const CATALOG_LIB = read(SRC, 'lib', 'catalogCategory.ts');

const { load } = require('./helpers/loadTs.cjs');
const { navigableTopLevelCategories } = load('../src/lib/navigation.ts');

// ── 1. The policy must not be derivable from inventory ─────────────────────

test('no route derives indexability from a product count', () => {
  const forbidden = [
    /product_count\s*==\s*0/,
    /product_count\s*<\s*\d/,
    /product_count\s*>\s*\d/,
    /subtree_visible_count\s*==\s*0/,
    /visibleCount\s*<\s*\d/,
  ];
  for (const [name, source] of [
    ['category page', CATEGORY_PAGE],
    ['sitemap', SITEMAP_ROUTE],
    ['sidebar', SIDEBAR],
  ]) {
    for (const re of forbidden) {
      assert.ok(!re.test(source), `${name} must not use an inventory threshold (${re})`);
    }
  }
});

test('a temporarily empty active category stays indexable', () => {
  // The page only noindexes when the *server* says so — never locally.
  assert.match(
    CATEGORY_PAGE,
    /category\?\.is_indexable === false/,
    'noindex must depend solely on the server-side verdict',
  );
  assert.match(CATEGORY_PAGE, /index: false, follow: true/);
  // No local product-count branch feeds the robots decision.
  const robotsBlock = CATEGORY_PAGE.slice(
    CATEGORY_PAGE.indexOf('const robots ='),
    CATEGORY_PAGE.indexOf('const robots =') + 260,
  );
  assert.ok(
    !/product_count|count/.test(robotsBlock),
    'the robots decision must not read a count',
  );
});

test('a missing verdict defaults to indexable', () => {
  // `!== false` / `=== false` only: a partial payload must never silently
  // noindex a page nor silently drop a URL.
  assert.match(SITEMAP_ROUTE, /is_indexable\s*!==\s*false/);
  assert.match(NAVIGATION, /is_indexable\s*!==\s*false/);
  assert.match(CATEGORY_PAGE, /category\?\.is_indexable === false/);
  // A node with no `is_indexable` field at all is navigable.
  assert.equal(
    navigableTopLevelCategories([{ id: 1, name: 'Legacy payload', slug: 'legacy' }]).length,
    1,
  );
});

test('the type layer carries the verdict', () => {
  assert.match(CATALOG_LIB, /is_indexable\?: boolean/);
  assert.match(SIDEBAR, /is_indexable\?: boolean/);
});

// ── 2. Sitemap <-> indexability synchronisation ─────────────────────────────

test('the sitemap excludes exactly what the page noindexes', () => {
  // Both filter on the identical expression, so they cannot disagree.
  const pageCond = /is_indexable === false/;
  const sitemapCond = /is_indexable\s*!==\s*false/;
  assert.match(CATEGORY_PAGE, pageCond);
  assert.match(SITEMAP_ROUTE, sitemapCond);
  // The sitemap consumes the tree endpoint, which already drops inactive
  // categories, so a 404 category can never be listed.
  assert.match(SITEMAP_ROUTE, /api\/v1\/categories/);
});

// ── 3. Navigation consistency ───────────────────────────────────────────────

test('sidebar drops a non-indexable category with nothing beneath it', () => {
  const tree = [
    { id: 1, name: 'Keep', slug: 'keep', children: [] },
    { id: 2, name: 'Hidden', slug: 'hidden', is_indexable: false, children: [] },
  ];
  const out = navigableTopLevelCategories(tree).map((n) => n.slug);
  assert.deepEqual(out, ['keep']);
});

test('sidebar keeps a non-indexable parent so its children stay reachable', () => {
  const tree = [
    {
      id: 1, name: 'Group', slug: 'group', is_indexable: false,
      children: [{ id: 3, name: 'Child', slug: 'child', children: [] }],
    },
  ];
  const out = navigableTopLevelCategories(tree).map((n) => n.slug);
  assert.deepEqual(out, ['group'], 'parent kept as a structural group');
});

test('a zero-stock category is still navigable', () => {
  // product_count = 0 is a stock fact, not an SEO verdict.
  const tree = [{ id: 1, name: 'No stock', slug: 'no-stock', product_count: 0, children: [] }];
  assert.deepEqual(navigableTopLevelCategories(tree).map((n) => n.slug), ['no-stock']);
});

test('sidebar renders a non-indexable node as a label, never a link', () => {
  assert.match(SIDEBAR, /const navigable = isNavigable\(node\)/);
  assert.match(SIDEBAR, /\{navigable \? \(/);
  assert.match(
    SIDEBAR,
    /<span className="block w-full rounded px-2 py-1 text-sm font-medium text-gray-400">/,
    'a non-navigable category must render as plain text',
  );
});
