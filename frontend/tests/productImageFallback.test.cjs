const assert = require('node:assert/strict');
const test = require('node:test');

const { load } = require('./helpers/loadTs.cjs');
const {
  normalizeProductImageSrc,
  initialProductImageStatus,
} = load('../src/lib/productImageUrl.ts');

test('normalizeProductImageSrc rejects empty and whitespace URLs', () => {
  assert.equal(normalizeProductImageSrc(undefined), undefined);
  assert.equal(normalizeProductImageSrc(null), undefined);
  assert.equal(normalizeProductImageSrc(''), undefined);
  assert.equal(normalizeProductImageSrc('   '), undefined);
});

test('normalizeProductImageSrc keeps non-empty URLs trimmed', () => {
  assert.equal(normalizeProductImageSrc('https://cdn.example/a.jpg'), 'https://cdn.example/a.jpg');
  assert.equal(normalizeProductImageSrc('  /media/x.png  '), '/media/x.png');
});

test('initialProductImageStatus is error without a usable URL', () => {
  assert.equal(initialProductImageStatus(''), 'error');
  assert.equal(initialProductImageStatus('http://ok'), 'loading');
});
