/**
 * Guards the hardcoded category links in `config/homepage.ts`.
 *
 * These are the only place in the storefront where a category URL is written
 * by hand (the sidebar, popular-category rail and hero slides all read from
 * this file). After the Phase 2 slug migration they hold Latin slugs, and a
 * stale entry would silently point the homepage at a 404 — a defect invisible
 * until someone clicks it.
 *
 * Invariants checked here (static, no database needed):
 *   1. every href is `/catalog/{latin-slug}` — no Cyrillic, no percent
 *      encoding, no stray query or fragment;
 *   2. href is always derived from slug, never hand-written;
 *   3. no two entries share a slug or a categoryId.
 *
 * The slug↔id pairing against the database is checked separately by
 * `scripts/migration/migrate_category_slugs.py --dry-run`, which exits
 * non-zero on a duplicate final slug.
 */
const assert = require('node:assert/strict');
const test = require('node:test');
const { load } = require('./helpers/loadTs.cjs');

const {
  categoryPath,
  HOMEPAGE_CATEGORY_NAV,
  POPULAR_CATEGORIES,
  DEFAULT_HERO_SLIDES,
} = load('../src/config/homepage.ts');

const SLUG_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const ALL = [
  ...HOMEPAGE_CATEGORY_NAV.map((i) => ({ ...i, list: 'HOMEPAGE_CATEGORY_NAV' })),
  ...POPULAR_CATEGORIES.map((i) => ({ ...i, list: 'POPULAR_CATEGORIES' })),
];

// ── categoryPath ─────────────────────────────────────────────────────────────

test('categoryPath builds /catalog/{slug}', () => {
  assert.equal(categoryPath('navushnyky'), '/catalog/navushnyky');
  assert.equal(categoryPath('komplektuyuchi'), '/catalog/komplektuyuchi');
  assert.equal(categoryPath('audio-foto-video'), '/catalog/audio-foto-video');
});

test('categoryPath does not encode, redirect or decorate the slug', () => {
  const path = categoryPath('kompyutery');
  assert.ok(!path.includes('%'), 'must not percent-encode');
  assert.ok(!path.includes('?'), 'must not add query params');
  assert.ok(!path.includes('#'), 'must not add a fragment');
  assert.ok(!path.endsWith('/'), 'must not add a trailing slash');
  assert.equal(path, '/catalog/kompyutery');
});

// ── shape of every hardcoded link ────────────────────────────────────────────

test('every hardcoded category href is /catalog/{latin-slug}', () => {
  for (const item of ALL) {
    assert.match(
      item.href,
      /^\/catalog\/[a-z0-9]+(?:-[a-z0-9]+)*$/,
      `${item.list}: href must be /catalog/{latin-slug}, got ${item.href}`,
    );
  }
});

test('no hardcoded category href contains Cyrillic or percent-encoding', () => {
  for (const item of ALL) {
    assert.ok(
      !/[^\x00-\x7F]/.test(item.href),
      `${item.list}: Cyrillic in href ${item.href}`,
    );
    assert.ok(!item.href.includes('%D0'), `${item.list}: encoded Cyrillic in ${item.href}`);
  }
});

test('every hardcoded slug is a well-formed Latin slug', () => {
  for (const item of ALL) {
    assert.match(item.slug, SLUG_RE, `${item.list}: bad slug ${item.slug}`);
  }
});

test('href is always derived from slug, never hand-written', () => {
  for (const item of ALL) {
    assert.equal(item.href, categoryPath(item.slug), `${item.list}: href/slug mismatch`);
  }
});

test('every entry carries a categoryId and a labelKey', () => {
  for (const item of ALL) {
    assert.equal(typeof item.categoryId, 'number', `${item.list}: categoryId must be a number`);
    assert.ok(item.categoryId > 0, `${item.list}: categoryId must be positive`);
    assert.ok(item.labelKey, `${item.list}: labelKey missing`);
  }
});


// ── collisions ───────────────────────────────────────────────────────────────

test('no two hardcoded entries share a slug', () => {
  const seen = new Map();
  for (const item of ALL) {
    const key = `${item.list}:${item.categoryId}`;
    assert.ok(
      !seen.has(item.slug),
      `slug "${item.slug}" used twice (${seen.get(item.slug)} vs ${key})`,
    );
    seen.set(item.slug, key);
  }
});

test('no two hardcoded entries share a categoryId', () => {
  const seen = new Map();
  for (const item of ALL) {
    const key = `${item.list}:${item.slug}`;
    assert.ok(
      !seen.has(item.categoryId),
      `categoryId ${item.categoryId} used twice (${seen.get(item.categoryId)} vs ${key})`,
    );
    seen.set(item.categoryId, key);
  }
});

test('hero slide URLs are derived from slugs and are valid category URLs', () => {
  assert.ok(DEFAULT_HERO_SLIDES.length > 0);
  for (const slide of DEFAULT_HERO_SLIDES) {
    assert.match(
      slide.url,
      /^\/catalog\/[a-z0-9]+(?:-[a-z0-9]+)*$/,
      `hero slide url must be a Latin category URL, got ${slide.url}`,
    );
    assert.equal(slide.url, categoryPath(slide.slug));
  }
});

test('hero slides do not duplicate each other', () => {
  const slugs = DEFAULT_HERO_SLIDES.map((s) => s.slug);
  assert.equal(new Set(slugs).size, slugs.length);
});

// ── the specific slugs the Phase 2 migration produced ────────────────────────

test('known homepage categories use their migrated Latin slugs', () => {
  const expected = new Map([
    [4, 'kompyutery'],
    [129, 'telefoniya'],
    [83, 'merezheve-obladnannya'],
    [782, 'kamery-videosposterezhennya'],
    [233, 'audio-foto-video'],
    [232, 'dzherela-zhyvlennya'],
    [105, 'ofisna-tekhnika'],
    [2, 'inshe'],
    [238, 'tovari-dlya-ditey'],
    [5, 'komplektuyuchi'],
    [40, 'peryferiya'],
    [144, 'smartfony'],
    [142, 'planshety'],
    [94, 'marshrutyzatory-routery'],
    [810, 'navushnyky-ta-harnitury'],
    [110, 'bfp-ta-pryntery'],
    [135, 'zaryadni-prystroyi'],
  ]);

  for (const [id, slug] of expected) {
    const found = ALL.find((i) => i.categoryId === id);
    assert.ok(found, `categoryId ${id} missing from homepage config`);
    assert.equal(found.slug, slug, `categoryId ${id} must map to "${slug}"`);
  }
});

test('the previously corrupted Ukrainian slugs are gone from the config', () => {
  // These were the pre-migration values; a regression would restore one of them.
  const legacy = [
    'комп-ютери', 'телефонія', 'мережеве-обладнання', 'камери-вдеоспостереження',
    'офісна-техніка', 'інше', 'комплектуючі', 'периферія', 'смартфони',
    'планшети', 'маршрутизатори-роутери', 'навушники-та-гарнтури',
    'бфп-та-принтери', 'зарядні-пристрої',
  ];
  const allSlugs = [...ALL.map((i) => i.slug), ...DEFAULT_HERO_SLIDES.map((s) => s.slug)];
  for (const bad of legacy) {
    assert.ok(!allSlugs.includes(bad), `legacy Cyrillic slug "${bad}" still present`);
  }
});
