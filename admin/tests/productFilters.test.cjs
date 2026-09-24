const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const ts = require('typescript');

// Admin has no third-party test runner. Load pure TypeScript helpers through
// the already-installed compiler so these tests remain dependency-free.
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
  buildProductListApiParams,
  buildProductListPath,
} = require('../src/lib/productFilters.ts');
const {
  formatStockQuantity,
  STOCK_STATUS_LABELS,
} = require('../src/lib/format.ts');

function searchParams(path) {
  return new URL(path, 'http://admin.local').searchParams;
}

test('supplier is sent together with all other product filters', () => {
  const params = buildProductListApiParams({
    page: 2,
    perPage: 25,
    search: 'ноутбук',
    categoryId: '11',
    brandId: '4',
    supplierId: '7',
    status: 'PUBLISHED',
    stock: 'in_stock',
    noImage: true,
    noPrice: false,
    sort: 'name',
    order: 'asc',
  });

  assert.deepEqual(params, {
    page: 2,
    per_page: 25,
    search: 'ноутбук',
    category_id: '11',
    brand_id: '4',
    supplier_id: '7',
    status: 'PUBLISHED',
    stock: 'in_stock',
    no_image: true,
    no_price: undefined,
    sort: 'name',
    order: 'asc',
  });
});

test('supplier is omitted for the all-suppliers view', () => {
  const params = buildProductListApiParams({
    page: 1,
    perPage: 25,
    search: '',
    categoryId: '',
    brandId: '',
    supplierId: '',
    status: '',
    stock: '',
    noImage: false,
    noPrice: false,
    sort: '',
    order: 'desc',
  });

  assert.equal(params.supplier_id, undefined);
  assert.equal(params.order, undefined);
});

test('changing filters resets page but preserves supplier and sort state', () => {
  const path = buildProductListPath(
    'page=4&supplier_id=7&sort=name&order=asc',
    { category_id: '12' },
    true,
  );
  const params = searchParams(path);

  assert.equal(params.get('page'), null);
  assert.equal(params.get('category_id'), '12');
  assert.equal(params.get('supplier_id'), '7');
  assert.equal(params.get('sort'), 'name');
  assert.equal(params.get('order'), 'asc');
});

test('pagination and reset preserve or remove supplier exactly as requested', () => {
  const nextPage = searchParams(
    buildProductListPath('page=2&supplier_id=7', { page: 3 }),
  );
  assert.equal(nextPage.get('supplier_id'), '7');
  assert.equal(nextPage.get('page'), '3');

  const reset = searchParams(
    buildProductListPath(
      'page=3&supplier_id=7&search=item&sort=name&order=asc',
      { supplier_id: undefined, search: undefined },
      true,
    ),
  );
  assert.equal(reset.get('supplier_id'), null);
  assert.equal(reset.get('search'), null);
  assert.equal(reset.get('page'), null);
  assert.equal(reset.get('sort'), 'name');
  assert.equal(reset.get('order'), 'asc');
});

// ── Product stock presentation ───────────────────────────────────────────────

test('in_stock with unknown zero quantity hides the misleading 0 units label', () => {
  assert.equal(STOCK_STATUS_LABELS.in_stock, 'В наявності');
  assert.equal(formatStockQuantity('in_stock', 0), null);
});

test('in_stock with a known positive quantity displays that quantity', () => {
  assert.equal(STOCK_STATUS_LABELS.in_stock, 'В наявності');
  assert.equal(formatStockQuantity('in_stock', 5), '5 шт.');
});

test('out_of_stock keeps its existing status and positive quantity presentation', () => {
  assert.equal(STOCK_STATUS_LABELS.out_of_stock, 'Немає в наявності');
  assert.equal(formatStockQuantity('out_of_stock', 5), '5 шт.');
});
