const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

/**
 * Tests for the admin order detail page: payment method labels and the
 * city-name display.
 *
 * The pure label helpers are unit-tested directly; the order detail page is
 * asserted by static inspection, because the admin has no React testing
 * library.
 */

const ROOT = path.join(__dirname, '..');
require.extensions['.ts'] = (module, filename) => {
  const source = fs.readFileSync(filename, 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    fileName: filename,
  });
  module._compile(outputText, filename);
};

const {
  PAYMENT_METHOD_LABELS,
  PAYMENT_METHOD_UNKNOWN,
  paymentMethodLabel,
  paymentMethodNote,
} = require('../src/lib/format.ts');

// ── Payment method labels ──

test('every known payment method has its own Ukrainian label', () => {
  for (const method of Object.keys(PAYMENT_METHOD_LABELS)) {
    assert.equal(paymentMethodLabel(method), PAYMENT_METHOD_LABELS[method]);
    assert.notEqual(paymentMethodLabel(method), PAYMENT_METHOD_UNKNOWN);
  }
});

test('cod / liqpay / bank_transfer are all mapped', () => {
  assert.ok(PAYMENT_METHOD_LABELS.cod);
  assert.ok(PAYMENT_METHOD_LABELS.liqpay);
  assert.ok(PAYMENT_METHOD_LABELS.bank_transfer);
});

test('unknown or missing payment method falls back to the placeholder', () => {
  assert.equal(paymentMethodLabel(undefined), PAYMENT_METHOD_UNKNOWN);
  assert.equal(paymentMethodLabel(null), PAYMENT_METHOD_UNKNOWN);
  assert.equal(paymentMethodLabel(''), PAYMENT_METHOD_UNKNOWN);
  assert.equal(paymentMethodLabel('sbp'), PAYMENT_METHOD_UNKNOWN);
});

test('payment method note is only shown for cash on delivery', () => {
  assert.ok(paymentMethodNote('cod'));
  assert.equal(paymentMethodNote('liqpay'), null);
  assert.equal(paymentMethodNote('bank_transfer'), null);
  assert.equal(paymentMethodNote(null), null);
});

// ── Static wiring: order detail page ──

const detailPage = fs.readFileSync(
  path.join(ROOT, 'src/app/orders/[id]/page.tsx'),
  'utf8',
);

test('order detail page renders the payment method label and note', () => {
  assert.match(detailPage, /paymentMethodLabel\(o\.payment_method\)/);
  assert.match(detailPage, /paymentMethodNote\(o\.payment_method\)/);
});

test('order detail page shows settlement label with legacy fallback and NP ref', () => {
  assert.match(detailPage, /settlementLabel\(o\.city_name, o\.city_ref, o\.area_name\)/);
  assert.match(detailPage, /copyableRef\('Nova Poshta місто \(ref\)', o\.city_ref\)/);
  assert.match(detailPage, /Назва населеного пункту не збережена/);
});

test('order detail links each line item to the admin product page by id', () => {
  assert.match(detailPage, /href=\{\`\/products\/\$\{i\.product_id\}\`\}/);
  assert.doesNotMatch(detailPage, /href=\{\`\/products\`\}/);
});
