const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

/**
 * Tests for the «Мінімальна сума замовлення» admin setting.
 *
 * The pure validation helper is unit-tested directly; the settings page is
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

const { MIN_ORDER_AMOUNT_KEY, validateMinOrderAmountInput } =
  require('../src/lib/minOrderAmount.ts');

// ── Pure validation ──

test('key constant matches the settings row key', () => {
  assert.equal(MIN_ORDER_AMOUNT_KEY, 'min_order_amount');
});

test('accepts zero and positive UAH amounts', () => {
  assert.equal(validateMinOrderAmountInput('0'), '0');
  assert.equal(validateMinOrderAmountInput('500'), '500');
  assert.equal(validateMinOrderAmountInput('499.99'), '499.99');
  assert.equal(validateMinOrderAmountInput(' 250 '), '250'); // trimmed
});

test('rejects empty, negative, non-numeric and >2-decimal values', () => {
  assert.equal(validateMinOrderAmountInput(''), null);
  assert.equal(validateMinOrderAmountInput('   '), null);
  assert.equal(validateMinOrderAmountInput('-5'), null);
  assert.equal(validateMinOrderAmountInput('abc'), null);
  assert.equal(validateMinOrderAmountInput('1.234'), null);
  assert.equal(validateMinOrderAmountInput('1.'), null);
});

test('rejects null/undefined input', () => {
  assert.equal(validateMinOrderAmountInput(null), null);
  assert.equal(validateMinOrderAmountInput(undefined), null);
});

// ── Static wiring: settings page ──

const page = fs.readFileSync(path.join(__dirname, '../src/app/settings/page.tsx'), 'utf8');

test('settings page uses the min order helper', () => {
  assert.match(page, /@\/lib\/minOrderAmount/);
  assert.match(page, /validateMinOrderAmountInput\(draft\)/);
});

test('settings page renders a numeric input for the min order amount', () => {
  assert.match(page, /type="number"/);
  assert.match(page, /Мінімальна сума замовлення/);
});