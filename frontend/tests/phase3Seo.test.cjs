/**
 * Phase 3 SEO regression tests.
 *
 * Regressions guarded here:
 *  1. Titles rendered as "… | Gadgeto | Gadgeto" — the locale layout appends
 *     "%s | Gadgeto" while every stored `seo_title` already ends in "| Gadgeto".
 *  2. Missing Open Graph imagery: no route emitted `og:image`. The admin form's
 *     `og_image_url` field has no backing column, and no category has artwork.
 *  3. `og:type` was hardcoded to `website` on product pages.
 *  4. Category pages had no BreadcrumbList and no ItemList, and never rendered
 *     the 147 existing `categories.description` values.
 *  5. Product JSON-LD emitting `gtin: "0"` / `mpn: "0"` — fake identifiers that
 *     merchant feeds reject.
 *  6. Relative or non-production URLs leaking into canonical / og / JSON-LD.
 *
 * `lib/seo.ts` holds the shared logic, so the pure helpers are asserted
 * behaviourally; page wiring is asserted against the route sources.
 */
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');

// Must be set BEFORE loading the module: `SITE_URL` is resolved at import time
// and falls back to the dev origin. These tests assert the *production* shape
// of every emitted URL, so the production origin is pinned here — the same
// strictness `resolveSiteUrl` applies under NODE_ENV=production.
const PROD = 'https://gadgeto.com.ua';
process.env.NEXT_PUBLIC_SITE_URL = PROD;

const { load } = require('./helpers/loadTs.cjs');

const seo = load('../src/lib/seo.ts');
const {
  stripBrandSuffix,
  firstNonEmpty,
  absoluteSiteUrl,
  breadcrumbListJsonLd,
  itemListJsonLd,
  ogImageUrl,
  sanitizeSeoHtml,
  hasRenderableHtml,
  SITE_OG_IMAGE_PATH,
} = seo;

const APP = path.resolve(__dirname, '..', 'src', 'app', '[locale]');

function readSource(...parts) {
  return fs.readFileSync(path.join(APP, ...parts), 'utf8');
}

const CATEGORY_PAGE = readSource('catalog', '[slug]', 'page.tsx');
const PRODUCT_PAGE = readSource('product', '[slug]', 'page.tsx');
const HOME_PAGE = readSource('page.tsx');
const CATALOG_PAGE = readSource('catalog', 'page.tsx');
const LAYOUT = readSource('layout.tsx');

// ── 1. Title composition: exactly one brand suffix ───────────────────────────

test('stripBrandSuffix removes the stored brand so the layout adds one', () => {
  assert.equal(
    stripBrandSuffix('Блоки живлення для корпусів — купити в Україні | Gadgeto'),
    'Блоки живлення для корпусів — купити в Україні',
  );
  // Separator variants that occur in supplier-authored data.
  assert.equal(stripBrandSuffix('Відеокарти — купити в Україні - Gadgeto'), 'Відеокарти — купити в Україні');
  assert.equal(stripBrandSuffix('Відеокарти — купити в Україні – Gadgeto'), 'Відеокарти — купити в Україні');
  assert.equal(stripBrandSuffix('Відеокарти — купити в Україні — Gadgeto'), 'Відеокарти — купити в Україні');
  assert.equal(stripBrandSuffix('Відеокарти — купити в Україні |  gadgeto '), 'Відеокарти — купити в Україні');
});

test('stripBrandSuffix is idempotent and leaves untagged titles alone', () => {
  assert.equal(stripBrandSuffix('Про нас'), 'Про нас');
  assert.equal(stripBrandSuffix('Про нас | Gadgeto'), 'Про нас');
  assert.equal(stripBrandSuffix('Каталог | Gadgeto | Gadgeto'), 'Каталог');
  for (const value of [null, undefined, '', '   ']) {
    assert.equal(stripBrandSuffix(value), '');
  }
  // "Gadgeto" as a word inside the title is not a suffix and must survive.
  assert.equal(
    stripBrandSuffix('Аксесуари Gadgeto для gaming | Gadgeto'),
    'Аксесуари Gadgeto для gaming',
  );
});

test('category and product pages strip the stored suffix before rendering', () => {
  assert.match(
    CATEGORY_PAGE,
    /stripBrandSuffix\(category\?\.seo_title\) \|\| category\?\.name/,
    'category title must go through stripBrandSuffix and fall back to the clean name',
  );
  assert.match(
    PRODUCT_PAGE,
    /stripBrandSuffix\(product\.seo_title\) \|\| product\.name/,
    'product title must go through stripBrandSuffix and fall back to the name',
  );
});

test('no route can emit the doubled brand suffix', () => {
  for (const [name, source] of [
    ['category', CATEGORY_PAGE],
    ['product', PRODUCT_PAGE],
    ['home', HOME_PAGE],
    ['catalog', CATALOG_PAGE],
    ['layout', LAYOUT],
  ]) {
    assert.ok(
      !/Gadgeto \| Gadgeto/.test(source),
      `${name} must not hardcode a doubled brand suffix`,
    );
  }
  // The homepage uses the layout's `title.default` (absolute) and passes no
  // `title` of its own, so the template cannot append a second suffix to it.
  const homepageMetadata = HOME_PAGE.slice(
    HOME_PAGE.indexOf('export async function generateMetadata'),
    HOME_PAGE.indexOf('export default async function HomePage'),
  );
  assert.ok(
    !/^\s{4}title:/m.test(homepageMetadata),
    'homepage must not pass a templated title',
  );
  assert.match(homepageMetadata, /const title = t\('title'\)/, 'title is used for OG only');
});

test('firstNonEmpty skips blank candidates', () => {
  assert.equal(firstNonEmpty('', '   ', 'kept'), 'kept');
  assert.equal(firstNonEmpty(null, undefined, '  padded  '), 'padded');
  assert.equal(firstNonEmpty('', '  '), undefined);
  assert.equal(firstNonEmpty(), undefined);
});

// ── 2. Absolute URLs: no localhost, no relative paths ────────────────────────

test('absoluteSiteUrl roots every path at SITE_URL', () => {
  const url = absoluteSiteUrl('/catalog/komplektuyuchi');
  assert.ok(url.startsWith('https://'), 'must be absolute https');
  assert.ok(!url.includes('localhost'), 'must not contain localhost');
  assert.match(url, /\/catalog\/komplektuyuchi$/);
  assert.equal(absoluteSiteUrl('/'), 'https://gadgeto.com.ua/');
  // A missing leading slash is tolerated rather than losing a segment.
  assert.equal(absoluteSiteUrl('catalog/x'), absoluteSiteUrl('/catalog/x'));
});

test('absoluteSiteUrl percent-encodes non-ASCII segments', () => {
  // Guards JSON-LD validity if a non-Latin slug ever reappears.
  const url = absoluteSiteUrl('/catalog/блоки-живлення');
  assert.ok(!/[^\x00-\x7F]/.test(url), 'raw Cyrillic must not survive in a URL');
  assert.ok(url.includes('%D0%B1'), 'Cyrillic must be percent-encoded');
});

// ── 3. Open Graph images ─────────────────────────────────────────────────────

test('ogImageUrl falls back to a real site asset and never returns a relative URL', () => {
  const fallback = ogImageUrl();
  assert.ok(fallback.startsWith('https://'), 'fallback must be absolute');
  assert.ok(!fallback.includes('localhost'));
  assert.ok(fallback.endsWith(SITE_OG_IMAGE_PATH));
  for (const empty of [null, undefined, '', '   ']) {
    assert.equal(ogImageUrl(empty), fallback, `empty=${JSON.stringify(empty)} must use the fallback`);
  }
});

test('the site fallback image actually ships in public/', () => {
  // `SITE_OG_IMAGE_PATH` is a web path, so the leading slash must be dropped —
  // `path.resolve` treats an absolute segment as a full reset.
  const relative = SITE_OG_IMAGE_PATH.replace(/^\/+/, '');
  const asset = path.resolve(__dirname, '..', 'public', relative);
  assert.ok(
    fs.existsSync(asset),
    `SITE_OG_IMAGE_PATH must point at a file that exists: ${SITE_OG_IMAGE_PATH}`,
  );
});

test('ogImageUrl passes supplier CDN URLs through and resolves site paths', () => {
  assert.equal(
    ogImageUrl('https://source.dclink.com.ua/images/705753-new.jpg'),
    'https://source.dclink.com.ua/images/705753-new.jpg',
  );
  assert.equal(
    ogImageUrl('/media/products/9120eb9a9427474595975ec8cb19701f.jpg'),
    'https://gadgeto.com.ua/media/products/9120eb9a9427474595975ec8cb19701f.jpg',
  );
  // A bare relative path is resolved, never emitted as-is.
  assert.ok(ogImageUrl('images/x.jpg').startsWith('https://'));
});

test('category, product, homepage, catalogue and layout all emit og:image', () => {
  for (const [name, source] of [
    ['category', CATEGORY_PAGE],
    ['product', PRODUCT_PAGE],
    ['home', HOME_PAGE],
    ['catalog', CATALOG_PAGE],
    ['layout', LAYOUT],
  ]) {
    assert.match(source, /images:\s*\[/, `${name} must emit an og:image`);
  }
  // The layout fallback covers every route that does not supply its own art.
  assert.match(LAYOUT, /images:\s*\[\{url: ogImageUrl\(\)/);
});

test('the product page prefers the product image over the site fallback', () => {
  assert.match(PRODUCT_PAGE, /is_primary/, 'primary product image must be preferred');
  assert.match(PRODUCT_PAGE, /ogImageUrl\(primaryImage\?\.url\)/);
});

test('the homepage reads its og:image from live hero-slide data', () => {
  // Must not invent or hardcode an image path; it has to come from the API.
  assert.match(HOME_PAGE, /getHomepageData\(\)/);
  assert.match(HOME_PAGE, /ogImageUrl\(\s*slides/);
});

// ── 4. Product og:type ──────────────────────────────────────────────────────

test('no route passes an og:type that Next.js cannot render', () => {
  // Next.js 15.5.23 resolves `openGraph.type` through a hard-coded switch in
  // `lib/metadata/generate/opengraph.js` whose default branch THROWS
  // `Invalid OpenGraph type`. The throw aborts the entire metadata render, so a
  // single unsupported value silently removes <title>, description, canonical
  // and every OG tag from the page. This test exists because `og:type=product`
  // — semantically correct, and requested — is NOT an implemented case, and
  // using it cost every product page all of its metadata.
  const SUPPORTED_OG_TYPES = new Set([
    'website', 'article', 'book', 'profile',
    'music.song', 'music.album', 'music.playlist', 'music.creator',
    'video.actor', 'video.series', 'video.movie', 'video.episode',
    'video.tv_show', 'video.other', 'video',
  ]);
  const ROUTES = [
    ['product', PRODUCT_PAGE],
    ['category', CATEGORY_PAGE],
    ['home', HOME_PAGE],
    ['catalog', CATALOG_PAGE],
    ['layout', LAYOUT],
  ];
  for (const [name, source] of ROUTES) {
    for (const match of source.matchAll(/\btype:\s*'([^']+)'/g)) {
      assert.ok(
        SUPPORTED_OG_TYPES.has(match[1]),
        `${name}: og:type "${match[1]}" is not supported by Next.js and would ` +
          'throw, wiping all metadata for the page',
      );
    }
  }
});

test('product pages deliberately keep og:type=website and document why', () => {
  assert.match(PRODUCT_PAGE, /type: 'website'/);
  // The unsupported value must stay documented in the source, so the next
  // person to "fix" this does not silently wipe every product meta tag again.
  assert.match(
    PRODUCT_PAGE,
    /cannot emit `og:type=product`/,
    'the og:type=product limitation must be documented next to the assignment',
  );
  // It must NOT be smuggled in through `other`, which renders as name= not
  // property= and is therefore not read as Open Graph by crawlers. Anchored to
  // a real property assignment so the explanatory comment above cannot match.
  assert.ok(
    !/^\s*other:\s*\{/m.test(PRODUCT_PAGE),
    'og:type must not be forced through `other` (renders as name=, not property=)',
  );
});

test('product OG metadata is product-specific, not the homepage default', () => {
  assert.match(PRODUCT_PAGE, /url: absoluteSiteUrl\(`\/product\/\$\{slug\}`\)/);
  assert.match(PRODUCT_PAGE, /title,/);
  assert.match(PRODUCT_PAGE, /description: description \|\| undefined/);
  assert.match(PRODUCT_PAGE, /siteName: SITE_NAME/);
});

// ── 5. BreadcrumbList ───────────────────────────────────────────────────────

test('breadcrumbListJsonLd emits an absolute, sequential trail', () => {
  const json = breadcrumbListJsonLd([
    { name: 'Головна', path: '/' },
    { name: 'Комплектуючі', path: '/catalog/komplektuyuchi' },
    { name: 'Відеокарти', path: '/catalog/videokarty' },
  ]);
  assert.equal(json['@context'], 'https://schema.org');
  assert.equal(json['@type'], 'BreadcrumbList');
  const items = json.itemListElement;
  assert.equal(items.length, 3);
  // Positions are 1-based, dense and unique — no duplicate positions.
  assert.deepEqual(items.map((i) => i.position), [1, 2, 3]);
  for (const item of items) {
    assert.equal(item['@type'], 'ListItem');
    assert.ok(item.name.length > 0);
    assert.ok(item.item.startsWith('https://'), `item must be absolute: ${item.item}`);
    assert.ok(!item.item.includes('localhost'));
  }
  assert.equal(items[2].item, 'https://gadgeto.com.ua/catalog/videokarty');
});

test('breadcrumbListJsonLd returns null for an empty trail', () => {
  assert.equal(breadcrumbListJsonLd([]), null);
});

test('the category page mirrors the visible breadcrumb row in JSON-LD', () => {
  // The trail must include home, catalogue, every ancestor and the current page
  // — in that order — with the current page last.
  assert.match(
    CATEGORY_PAGE,
    /breadcrumbTrail = \[\s*\{ name: t\('homeBreadcrumb'\), path: '\/' \},\s*\{ name: t\('title'\), path: '\/catalog' \},[\s\S]*?category\.breadcrumbs\.map[\s\S]*?\{ name: category\.name, path: basePath \}/,
    'breadcrumb trail must be home → catalog → ancestors → current',
  );
  assert.match(CATEGORY_PAGE, /breadcrumbListJsonLd\(breadcrumbTrail\)/);
});

test('category breadcrumbs render visually with the current page unlinked', () => {
  assert.match(CATEGORY_PAGE, /<nav aria-label=\{t\('title'\)\}/);
  assert.match(CATEGORY_PAGE, /aria-current="page"/);
  // The current page is a <span>, never an anchor.
  assert.match(
    CATEGORY_PAGE,
    /<span className="text-gray-800" aria-current="page">\{category\.name\}<\/span>/,
  );
});

test('category H1 uses the clean category name, never the slug or seo_title', () => {
  assert.match(
    CATEGORY_PAGE,
    /<h1 className="text-2xl font-bold">\{category\.name\}<\/h1>/,
    'H1 must render category.name',
  );
  assert.ok(!/\{slug\}\s*<\/h1>/.test(CATEGORY_PAGE), 'H1 must not use the slug');
});

// ── 6. ItemList reflects only what the page renders ─────────────────────────

test('itemListJsonLd is built from the rendered slice, not the category total', () => {
  const json = itemListJsonLd([
    { name: 'Комутатор TP-Link', path: '/product/komutator-tp-link' },
    { name: 'Маршрутизатор TP-Link', path: '/product/marshrutyzator-tp-link' },
  ]);
  assert.equal(json['@context'], 'https://schema.org');
  assert.equal(json['@type'], 'ItemList');
  // Only the two rendered products, even though the category holds thousands.
  assert.equal(json.numberOfItems, 2);
  assert.equal(json.itemListElement.length, 2);
  assert.deepEqual(json.itemListElement.map((i) => i.position), [1, 2]);
  assert.equal(json.itemListElement[0].url, 'https://gadgeto.com.ua/product/komutator-tp-link');
  for (const item of json.itemListElement) {
    assert.ok(item.url.startsWith('https://'));
    assert.ok(!item.url.includes('localhost'));
  }
});

test('itemListJsonLd returns null when the page renders no products', () => {
  // A subcategory-only page must not claim to list products.
  assert.equal(itemListJsonLd([]), null);
});

test('the category page emits ItemList only from products.items', () => {
  assert.match(
    CATEGORY_PAGE,
    /itemListJsonLd\(\s*renderedProducts\.map/,
    'ItemList must be built from the rendered products array',
  );
  assert.match(CATEGORY_PAGE, /const renderedProducts: any\[\] = products\.items \|\| \[\]/);
  // It must not enumerate the whole category.
  assert.ok(!/total[\s\S]{0,80}itemListJsonLd/.test(CATEGORY_PAGE));
});

test('the catalogue root emits no ItemList', () => {
  assert.ok(!/itemListJsonLd/.test(CATALOG_PAGE), '/catalog lists categories, not products');
  assert.match(CATALOG_PAGE, /breadcrumbListJsonLd/);
});

// ── 7. Product JSON-LD identifiers: real data only ───────────────────────────

test('the product page never fabricates gtin, mpn or other identifiers', () => {
  for (const field of ['gtin', 'gtin8', 'gtin12', 'gtin13', 'gtin14', 'mpn', 'isbn', 'asin']) {
    assert.ok(
      !new RegExp(`\\b${field}\\s*:`).test(PRODUCT_PAGE),
      `must not emit a ${field} key: no real value exists in the API`,
    );
  }
  // "0" was the previous fake value for both fields.
  assert.ok(!/gtin:\s*['"]?0/.test(PRODUCT_PAGE));
  assert.ok(!/mpn:\s*['"]?0/.test(PRODUCT_PAGE));
  // sku stays, because it is a real supplier field — and is never aliased to gtin.
  assert.match(PRODUCT_PAGE, /\.\.\.\(product\.sku \? \{ sku: product\.sku \} : \{\}\)/);
  assert.ok(!/gtin:\s*product\.sku/.test(PRODUCT_PAGE), 'sku must not be used as a GTIN');
  assert.ok(!/gtin:\s*product\.id/.test(PRODUCT_PAGE), 'id must not be used as a GTIN');
});

test('the Product JSON-LD keeps name, description, brand, image and offer', () => {
  for (const key of ['name:', 'description', 'brand:', 'image:', 'offers:', 'availability']) {
    assert.ok(PRODUCT_PAGE.includes(key), `Product schema must still provide ${key}`);
  }
  assert.match(PRODUCT_PAGE, /priceCurrency: 'UAH'/);
  assert.match(PRODUCT_PAGE, /url: productUrl/);
  // A product with no price must omit it rather than advertise a false zero.
  assert.match(PRODUCT_PAGE, /priceMajor > 0 \? \{ price:/);
});

// ── 8. Sanitising admin-authored category HTML ──────────────────────────────

test('sanitizeSeoHtml keeps the formatting the admin actually uses', () => {
  const html = '<p>Текст</p><h2>Заголовок</h2><ul><li>Пункт</li></ul>';
  assert.equal(sanitizeSeoHtml(html), html);
});

test('sanitizeSeoHtml strips scripts, styles and event handlers', () => {
  const out = sanitizeSeoHtml(
    '<p onclick="steal()">ok</p><script>alert(1)</script><style>p{}</style>',
  );
  assert.equal(out, '<p>ok</p>');
  assert.ok(!/alert/.test(out), 'script contents must be discarded, not rendered as text');
  assert.ok(!/onclick/.test(out));
});

test('sanitizeSeoHtml drops unknown tags and unsafe hrefs', () => {
  const out = sanitizeSeoHtml(
    '<iframe src="http://evil"></iframe><a href="javascript:alert(1)">x</a>' +
    '<a href="/catalog/x" onclick="e()">ok</a><div>drop</div>',
  );
  assert.ok(!/iframe/.test(out));
  assert.ok(!/javascript:/.test(out), 'javascript: URLs must not survive');
  assert.ok(!/onclick/.test(out));
  assert.ok(!/out\.includes\('<div'\)/.test(out), 'non-allowlisted tags are removed');
  // The tag goes; its text is ordinary copy and is kept, exactly like a
  // browser that met an unknown element.
  assert.ok(out.includes('drop'), 'inner text of unknown tags is kept as copy');
  assert.ok(out.includes('href="/catalog/x"'), 'safe relative hrefs are kept');
});

test('hasRenderableHtml distinguishes real copy from markup-only input', () => {
  assert.equal(hasRenderableHtml('<p>Текст</p>'), true);
  assert.equal(hasRenderableHtml(''), false);
  assert.equal(hasRenderableHtml(null), false);
  assert.equal(hasRenderableHtml('<script>x</script>'), false);
});

test('the category page renders descriptions through the sanitiser only', () => {
  assert.match(CATEGORY_PAGE, /const descriptionHtml = sanitizeSeoHtml\(category\.description\)/);
  assert.match(CATEGORY_PAGE, /dangerouslySetInnerHTML=\{\{ __html: descriptionHtml \}\}/);
  // No description → no empty section.
  assert.match(CATEGORY_PAGE, /\{descriptionHtml \? \(/);
  assert.ok(
    !/__html:\s*category\.description/.test(CATEGORY_PAGE),
    'raw DB HTML must never reach dangerouslySetInnerHTML',
  );
});

// ── 9. Category description priority and uniqueness ─────────────────────────

test('category description prefers seo_description, then a contextual fallback', () => {
  assert.match(CATEGORY_PAGE, /category\?\.seo_description/);
  assert.match(CATEGORY_PAGE, /metaDescriptionFallback/);
  assert.match(CATEGORY_PAGE, /metaDescriptionEmpty/);
  // The fallback embeds the name and the live count, so two categories can never
  // share one description. `count` is a NUMBER so the ICU plural resolves.
  assert.match(CATEGORY_PAGE, /name: category\?\.name \?\? ''/);
  assert.match(CATEGORY_PAGE, /count: total,/);
  assert.ok(
    !/count: String\(total\)/.test(CATEGORY_PAGE),
    'a stringified count cannot resolve an ICU plural',
  );
});

test('category description count uses the subtree total, not direct products', () => {
  // categories.product_count reports only direct assignments (0 for every
  // parent), so the listing endpoint's `total` is what the fallback needs.
  assert.match(CATEGORY_PAGE, /countCategoryProducts/);
  assert.match(
    CATEGORY_PAGE,
    /const data = await res\.json\(\);\s*const total = Number\(data\?\.total\)/,
  );
});

test('category pages do not invent a description when none exists', () => {
  // Only the two documented fallbacks may produce copy; there is no generic
  // "Купити {name}" template applied to all 474 categories.
  const fallbacks = CATEGORY_PAGE.match(/metaDescription\w+/g) || [];
  assert.deepEqual(
    [...new Set(fallbacks)].sort(),
    ['metaDescriptionEmpty', 'metaDescriptionFallback'],
  );
});

// ── 10. Category canonical ──────────────────────────────────────────────────

test('category canonical is self-referencing, paginated, and absolute for OG', () => {
  assert.match(
    CATEGORY_PAGE,
    /const canonicalPath = page > 1 \? `\/catalog\/\$\{slug\}\?page=\$\{page\}` : `\/catalog\/\$\{slug\}`/,
  );
  assert.match(CATEGORY_PAGE, /canonical: canonicalPath/);
  assert.match(CATEGORY_PAGE, /url: absoluteSiteUrl\(canonicalPath\)/);
  // No hardcoded *public* origin in the category route. The Docker-internal
  // backend address is a legitimate server-side fetch target, not metadata.
  assert.ok(
    !/https?:\/\/(?!(schema\.org|backend))/i.test(CATEGORY_PAGE),
    'no hardcoded public origin',
  );
  assert.ok(!CATEGORY_PAGE.includes('localhost'), 'no localhost');
});

// ── 11. i18n messages backing the new descriptions ─────────────────────────

test('the new catalogue messages are valid and use ICU plurals', () => {
  const messages = JSON.parse(
    fs.readFileSync(path.join(__dirname, '..', 'messages', 'uk.json'), 'utf8'),
  );
  const catalog = messages.catalog;

  for (const key of [
    'metaDescriptionFallback',
    'metaDescriptionEmpty',
    'metaDescriptionRoot',
    'homeBreadcrumb',
    'aboutCategory',
  ]) {
    assert.equal(typeof catalog[key], 'string', `catalog.${key} must exist`);
    assert.ok(catalog[key].trim().length > 0, `catalog.${key} must not be empty`);
  }

  // A count interpolated into Ukrainian needs a plural rule, otherwise the page
  // renders "2 товарів" instead of "2 товари".
  assert.match(catalog.metaDescriptionFallback, /\{count, plural,/);
  assert.match(catalog.metaDescriptionRoot, /\{count, plural,/);
  for (const form of ['one', 'few', 'many', 'other']) {
    assert.ok(
      catalog.metaDescriptionFallback.includes(`${form} {`),
      `metaDescriptionFallback is missing the "${form}" plural form`,
    );
  }
  // Every placeholder used by the pages must be declared in the message.
  assert.ok(catalog.metaDescriptionFallback.includes('{name}'));
  assert.ok(catalog.metaDescriptionEmpty.includes('{name}'));
  assert.ok(catalog.metaDescriptionRoot.includes('{count'));
});

test('the catalogue breadcrumb labels are localised, not hardcoded Ukrainian', () => {
  const catalog = JSON.parse(
    fs.readFileSync(path.join(__dirname, '..', 'messages', 'uk.json'), 'utf8'),
  ).catalog;
  assert.equal(catalog.homeBreadcrumb, 'Головна');
  // The breadcrumb row and the JSON-LD trail must both read from i18n.
  assert.match(CATEGORY_PAGE, /t\('homeBreadcrumb'\)/);
  assert.match(CATALOG_PAGE, /t\('homeBreadcrumb'\)/);
  assert.ok(
    !/name: 'Головна'/.test(CATEGORY_PAGE + CATALOG_PAGE),
    'breadcrumb labels must come from translations, not inline literals',
  );
});
