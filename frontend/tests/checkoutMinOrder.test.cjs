/**
 * Tests for the minimum order amount storefront feature.
 *
 * Pure helpers (isBelowMinOrder / missingToMinOrderKop) are unit-tested
 * directly; the checkout page, API client and i18n are asserted by static
 * inspection, because the frontend has no React testing library.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { load } = require('./helpers/loadTs.cjs');

const { isBelowMinOrder, missingToMinOrderKop } = load('../src/lib/minOrder.ts');

// ── Pure helpers ──

test('minimum 0 disables the restriction at any subtotal', () => {
  assert.equal(isBelowMinOrder(0, 0), false);
  assert.equal(isBelowMinOrder(12345, 0), false);
});

test('below the minimum is detected', () => {
  assert.equal(isBelowMinOrder(49999, 50000), true);
  assert.equal(isBelowMinOrder(1, 50000), true);
});

test('exactly at the minimum is allowed', () => {
  assert.equal(isBelowMinOrder(50000, 50000), false);
});

test('above the minimum is allowed', () => {
  assert.equal(isBelowMinOrder(50001, 50000), false);
});

test('missing kopiykas computed only when below minimum', () => {
  assert.equal(missingToMinOrderKop(49999, 50000), 1);
  assert.equal(missingToMinOrderKop(50000, 50000), 0);
  assert.equal(missingToMinOrderKop(100, 0), 0);
});

// ── Static wiring: checkout page ──

const page = fs.readFileSync(
  path.join(__dirname, '../src/app/[locale]/checkout/page.tsx'),
  'utf8',
);

test('checkout page fetches the public shop config', () => {
  assert.match(page, /getShopConfig/);
  assert.match(page, /minOrderKop/);
});

test('checkout page warns and blocks submit below the minimum', () => {
  assert.match(page, /minOrderWarning/);
  assert.match(page, /disabled=\{submitting \|\| isBelowMinOrder\(subtotal, minOrderKop\)\}/);
});

test('shop config endpoint is exposed by the API client', () => {
  const api = fs.readFileSync(path.join(__dirname, '../src/lib/api.ts'), 'utf8');
  assert.match(api, /fetchAPI\("\/shop\/config"\)/);
});

// ── i18n ──

test('uk.json contains the min order warning message', () => {
  const messages = JSON.parse(
    fs.readFileSync(path.join(__dirname, '../messages/uk.json'), 'utf8'),
  );
  const warning = messages.checkout.minOrderWarning;
  assert.ok(warning, 'checkout.minOrderWarning must exist');
  assert.match(warning, /\{min\}/);
  assert.match(warning, /\{missing\}/);
});