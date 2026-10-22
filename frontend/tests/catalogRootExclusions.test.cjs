const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { load } = require('./helpers/loadTs.cjs');

const {
  CATALOG_ROOT_EXCLUDED_SLUGS,
  filterCatalogRootCategories,
  isCatalogRootCategoryVisible,
} = load('../src/config/catalog.ts');

const CATALOG_PAGE = fs.readFileSync(
  path.join(__dirname, '..', 'src', 'app', '[locale]', 'catalog', 'page.tsx'),
  'utf8',
);

test('avtotovary is hidden from the catalogue root grid only', () => {
  assert.deepEqual(CATALOG_ROOT_EXCLUDED_SLUGS, ['avtotovary']);
  assert.equal(isCatalogRootCategoryVisible('avtotovary'), false);
  assert.equal(isCatalogRootCategoryVisible('instrumenty-y-avtotovari'), true);
});

test('filterCatalogRootCategories drops excluded roots and keeps children filtering separate', () => {
  const items = [
    { slug: 'avtotovary', parent_id: null },
    { slug: 'instrumenty-y-avtotovari', parent_id: null },
    { slug: 'gps-navihatory', parent_id: 208 },
  ];
  const roots = filterCatalogRootCategories(items);
  assert.deepEqual(roots.map((r) => r.slug), ['instrumenty-y-avtotovari']);
});

test('catalog page uses the shared root filter helper', () => {
  assert.match(CATALOG_PAGE, /filterCatalogRootCategories/);
});
