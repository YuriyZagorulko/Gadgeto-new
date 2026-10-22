const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const ROOT = path.resolve(__dirname, '..');
const IMAGES = path.join(ROOT, 'public', 'images', 'categories');
const CATALOG_PAGE = fs.readFileSync(
  path.join(ROOT, 'src', 'app', '[locale]', 'catalog', 'page.tsx'),
  'utf8',
);

const SLUGS = [
  'avtotovary',
  'audio-foto-video',
  'dzherela-zhyvlennya',
  'dim-dacha-ta-sad',
  'dozvillya-navchannya-rozvitok',
  'instrumenty-y-avtotovari',
  'inshe',
  'kompyutery',
  'krasa-ta-zdorovya',
  'merezheve-obladnannya',
  'ofisna-tekhnika',
  'sistema-bezpeki',
  'smart-gadzhety-ta-elektrotransport',
  'sport-turizm-aktivniy-vidpochinok',
  'tb-audio-ta-video',
  'televizory-ta-multimedia',
  'telefoniya',
  'teknika-dlya-domu',
  'teknika-dlya-kuchni',
  'tovari-dlya-ditey',
  'utsinka',
];

test('every root category has a WebP photo, not an SVG placeholder', () => {
  assert.equal(SLUGS.length, 21);
  for (const slug of SLUGS) {
    const webp = path.join(IMAGES, `${slug}.webp`);
    const svg = path.join(IMAGES, `${slug}.svg`);
    assert.equal(fs.existsSync(webp), true, `missing ${slug}.webp`);
    assert.ok(fs.statSync(webp).size > 4000, `${slug}.webp is too small`);
    assert.equal(fs.existsSync(svg), false, `${slug}.svg should have been replaced`);
  }
});

test('displayed catalogue roots exclude avtotovary but still ship its artwork file', () => {
  const { load } = require('./helpers/loadTs.cjs');
  const { filterCatalogRootCategories } = load('../src/config/catalog.ts');
  const roots = filterCatalogRootCategories(SLUGS.map((slug) => ({ slug, parent_id: null })));
  assert.equal(roots.length, 20);
  assert.ok(!roots.some((r) => r.slug === 'avtotovary'));
  assert.ok(roots.some((r) => r.slug === 'instrumenty-y-avtotovari'));
});

test('catalogue root cards render artwork with a fallback and keep counts', () => {
  assert.match(CATALOG_PAGE, /cat\.image/);
  assert.match(CATALOG_PAGE, /tProducts\('noImage'\)/);
  assert.match(CATALOG_PAGE, /in_stock_product_count/);
  assert.match(CATALOG_PAGE, /tProducts\('productsCount'/);
  assert.match(CATALOG_PAGE, /tProducts\('subcategoriesCount'/);
  assert.match(CATALOG_PAGE, /object-contain/);
});
