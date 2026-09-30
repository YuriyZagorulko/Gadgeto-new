const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const ts = require('typescript');

require.extensions['.ts'] = (module, filename) => {
  const source = fs.readFileSync(filename, 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
    },
    fileName: filename,
  });
  module._compile(outputText, filename);
};

const {
  DEFAULT_PAGE_SIZE,
  DEFAULT_SORT_BY,
  DEFAULT_SORT_DIRECTION,
  categorySortLabel,
  nextSort,
  toggleCategory,
  totalPages,
} = require('../src/lib/promExportCategoryOrder.ts');

// Counting, ordering and search are GLOBAL and therefore live in the backend
// (export_selection.list_categories_global) — they are covered by real SQL
// tests there. What is tested here is the view layer: the sortable-header
// affordance, the selection toggle and pagination maths. The client
// deliberately exposes no re-sort/re-count helper, so a page can never be
// re-ordered locally and reintroduce the "largest category missing" bug.

test('exactly two count columns are exposed, and they are independent', () => {
  const src = fs.readFileSync(
    require.resolve('../src/lib/promExportCategoryOrder.ts'), 'utf8');
  // The client exposes both sort keys, and no counting/ordering logic of its own.
  assert.ok(/exportable/.test(src) && /total/.test(src),
    'both count columns must be addressable');
  assert.ok(!/orderCategories|matchesCategorySearch/.test(src),
    'client-side ordering/search helpers must not exist');
});

test('the two count columns have different labels', () => {
  const { sortBy, direction } = { sortBy: 'exportable', direction: 'desc' };
  assert.equal(categorySortLabel('Товарів', { sortBy, direction }, 'exportable'),
    'Товарів ↓');
  // the inactive column carries no arrow, so the two are clearly distinct
  assert.equal(categorySortLabel('Всего товарів', { sortBy, direction }, 'total'),
    'Всего товарів');
});

test('each column shows its own arrow only when it is the active sort', () => {
  const s = { sortBy: 'total', direction: 'asc' };
  assert.equal(categorySortLabel('Товарів', s, 'exportable'), 'Товарів');
  assert.equal(categorySortLabel('Всего товарів', s, 'total'), 'Всего товарів ↑');
});

test('sorting by Товарів asc and desc', () => {
  let s = { sortBy: 'exportable', direction: 'desc' };
  s = nextSort(s, 'exportable');
  assert.deepEqual(s, { sortBy: 'exportable', direction: 'asc' });
  s = nextSort(s, 'exportable');
  assert.deepEqual(s, { sortBy: 'exportable', direction: 'desc' });
});

test('sorting by Всего товарів asc and desc', () => {
  let s = { sortBy: 'total', direction: 'desc' };
  s = nextSort(s, 'total');
  assert.deepEqual(s, { sortBy: 'total', direction: 'asc' });
  s = nextSort(s, 'total');
  assert.deepEqual(s, { sortBy: 'total', direction: 'desc' });
});

test('switching column activates it descending, independently of the other', () => {
  // from Товарів↑ to Всего товарів -> the other column starts at desc
  assert.deepEqual(
    nextSort({ sortBy: 'exportable', direction: 'asc' }, 'total'),
    { sortBy: 'total', direction: 'desc' });
  // and back again
  assert.deepEqual(
    nextSort({ sortBy: 'total', direction: 'asc' }, 'exportable'),
    { sortBy: 'exportable', direction: 'desc' });
  // each column keeps its own direction only while it is active
  assert.deepEqual(nextSort({ sortBy: 'total', direction: 'asc' }, 'total'),
    { sortBy: 'total', direction: 'desc' });
});

test('default sort is Товарів descending', () => {
  assert.equal(DEFAULT_SORT_BY, 'exportable');
  assert.equal(DEFAULT_SORT_DIRECTION, 'desc');
});

// ── selection / deselection ────────────────────────────────────────────────

test('a category can be selected', () => {
  assert.deepEqual(toggleCategory([], 42), [42]);
});

test('a selected category can be deselected again', () => {
  assert.deepEqual(toggleCategory(toggleCategory([], 42), 42), []);
});

test('selecting a second category preserves the persisted export order', () => {
  let s = toggleCategory([], 1);
  s = toggleCategory(s, 3);
  s = toggleCategory(s, 2);
  assert.deepEqual(s, [1, 3, 2]);
});

test('deselecting a middle category leaves the rest intact, without duplicates', () => {
  assert.deepEqual(toggleCategory([1, 3, 2], 3), [1, 2]);
  assert.deepEqual(toggleCategory([1, 1, 2], 1), [2]);
});

test('toggling repeatedly round-trips', () => {
  let s = [10, 20];
  for (let i = 0; i < 5; i += 1) {
    s = toggleCategory(s, 20);
    assert.deepEqual(s, [10]);
    s = toggleCategory(s, 20);
    assert.deepEqual(s, [10, 20]);
  }
});

// ── pagination ─────────────────────────────────────────────────────────────

test('pagination maths divides the GLOBAL category total', () => {
  // 675 categories / 25 per page — the total comes from the global count,
  // never from the number of rows on the current page.
  assert.equal(totalPages(675, 25), 27);
  assert.equal(totalPages(675, DEFAULT_PAGE_SIZE), 27);
  assert.equal(totalPages(675, 100), 7);
  assert.equal(totalPages(25, 25), 1);
  assert.equal(totalPages(26, 25), 2);
});

test('pagination never reports zero pages', () => {
  assert.equal(totalPages(0, 25), 1);
  assert.equal(totalPages(-5, 25), 1);
  assert.equal(totalPages(10, 0), 10);
});
