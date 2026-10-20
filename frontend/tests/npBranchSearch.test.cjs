/**
 * Nova Poshta branch search rules on checkout (min query length, empty state).
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { load } = require('./helpers/loadTs.cjs');

const {
  NP_BRANCH_SEARCH_MIN_LENGTH,
  shouldRunBranchSearch,
  shouldShowBranchNotFound,
} = load('../src/lib/npBranchSearch.ts');

test('branch search minimum length is one character', () => {
  assert.equal(NP_BRANCH_SEARCH_MIN_LENGTH, 1);
});

test('shouldRunBranchSearch accepts one or more trimmed characters', () => {
  assert.equal(shouldRunBranchSearch(''), false);
  assert.equal(shouldRunBranchSearch('   '), false);
  assert.equal(shouldRunBranchSearch('1'), true);
  assert.equal(shouldRunBranchSearch(' 5 '), true);
  assert.equal(shouldRunBranchSearch('12'), true);
});

test('shouldShowBranchNotFound only after a non-empty search finishes empty', () => {
  assert.equal(shouldShowBranchNotFound('', false, 0), false);
  assert.equal(shouldShowBranchNotFound('1', true, 0), false);
  assert.equal(shouldShowBranchNotFound('1', false, 0), true);
  assert.equal(shouldShowBranchNotFound('1', false, 2), false);
});

const checkoutPage = fs.readFileSync(
  path.join(__dirname, '../src/app/[locale]/checkout/page.tsx'),
  'utf8',
);

test('checkout page wires branch search helper (not length < 2)', () => {
  assert.match(checkoutPage, /shouldRunBranchSearch\(query\)/);
  assert.match(checkoutPage, /shouldShowBranchNotFound\(branchInput/);
  assert.doesNotMatch(checkoutPage, /branchInput[\s\S]{0,200}query\.length < 2/);
});
