const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const ts = require('typescript');

// Same dependency-free TypeScript loader as productFilters.test.cjs: the admin
// has no component test runner, so the pure payload builder is asserted instead
// of the JSX that calls it.
require.extensions['.ts'] = (module, filename) => {
  const source = fs.readFileSync(filename, 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    fileName: filename,
  });
  module._compile(outputText, filename);
};

const { buildGeneralPayload, formatAdminApiDetail } = require('../src/lib/productEditor.ts');

const BASE = {
  name: 'Телефон Samsung',
  sku: 'SM-001',
  slug: 'telefon-samsung',
  product_type: 'simple',
  status: 'PUBLISHED',
  short_description: 'short',
  description: 'long',
  brand_id: 4,
};

// ── The slug is displayed and sent ───────────────────────────────────────────

test('the stored slug is sent back in the general update request', () => {
  assert.equal(buildGeneralPayload(BASE).slug, 'telefon-samsung');
});

test('an edited slug is sent verbatim, not normalised in the browser', () => {
  // Normalisation is the backend's single source of truth, so the client must
  // not second-guess what the admin typed.
  const body = buildGeneralPayload({ ...BASE, slug: 'Новий Слаг' });
  assert.equal(body.slug, 'Новий Слаг');
});

test('saving without changing the slug produces the identical request', () => {
  assert.deepEqual(buildGeneralPayload(BASE), buildGeneralPayload({ ...BASE }));
});

// ── Empty / missing slug ─────────────────────────────────────────────────────

test('a cleared slug is sent as an empty string so the server can refuse it', () => {
  const body = buildGeneralPayload({ ...BASE, slug: '' });
  assert.equal(body.slug, '', 'must not be silently turned into "leave it alone"');
  assert.ok('slug' in body, 'the key must be present, otherwise the save is a no-op');
});

test('a missing slug is omitted so the stored value is preserved', () => {
  const body = buildGeneralPayload({ ...BASE, slug: undefined });
  assert.equal('slug' in body, false);
  const nulled = buildGeneralPayload({ ...BASE, slug: null });
  assert.equal('slug' in nulled, false);
});

// ── Nothing else about the request changes ───────────────────────────────────

test('the slug edit does not disturb the other general fields', () => {
  const before = buildGeneralPayload(BASE);
  const after = buildGeneralPayload({ ...BASE, slug: 'novyi-slug' });
  // Compare everything *except* the slug; only the slug is allowed to differ.
  const { slug: beforeSlug, ...beforeRest } = before;
  const { slug: afterSlug, ...afterRest } = after;
  assert.equal(beforeSlug, 'telefon-samsung');
  assert.equal(afterSlug, 'novyi-slug');
  assert.deepEqual(afterRest, beforeRest, 'only the slug may differ');
  assert.equal(after.name, 'Телефон Samsung', 'the product name must be untouched');
  assert.equal(after.sku, 'SM-001', 'the SKU must be untouched');
});

test('brand_id null is preserved as an explicit clear', () => {
  assert.equal(buildGeneralPayload({ ...BASE, brand_id: null }).brand_id, null);
  assert.equal(buildGeneralPayload({ ...BASE, brand_id: '' }).brand_id, '');
});

test('an empty product object still yields a usable body', () => {
  const body = buildGeneralPayload({});
  assert.equal('slug' in body, false);
  assert.equal(body.brand_id, null);
});

test('formatAdminApiDetail renders string and validation arrays', () => {
  assert.equal(formatAdminApiDetail('Slug зайнятий', 'x'), 'Slug зайнятий');
  assert.equal(
    formatAdminApiDetail([{ loc: ['body', 'slug'], msg: 'empty' }], 'x'),
    'body.slug: empty',
  );
  assert.equal(formatAdminApiDetail(undefined, 'HTTP 400'), 'HTTP 400');
});
