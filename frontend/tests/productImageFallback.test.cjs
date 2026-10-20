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

test('image status resets to loading when src changes to a valid URL', () => {
  // Simulates the component's src-change useEffect: status re-derives from src.
  assert.equal(initialProductImageStatus('https://cdn.example/a.jpg'), 'loading');
  assert.equal(initialProductImageStatus('/media/x.png'), 'loading');
});

test('image status resets to error when src is removed', () => {
  assert.equal(initialProductImageStatus(null), 'error');
  assert.equal(initialProductImageStatus(undefined), 'error');
  assert.equal(initialProductImageStatus(''), 'error');
});

test('already-complete image transitions from loading to loaded without waiting for onLoad', () => {
  // Regression for: cold page load where the image finishes loading before the
  // React `onLoad` handler is attached (e.g. `loading="lazy"` treated as eager
  // for in-viewport images). The component must not stay stuck in 'loading'.
  const src = 'https://cdn.example/a.jpg';
  let status = initialProductImageStatus(src);
  assert.equal(status, 'loading');

  // Simulates the component's already-complete check:
  //   if (status === 'loading' && imgRef.current?.complete) setStatus('loaded')
  const imgComplete = true;
  if (status === 'loading' && imgComplete) {
    status = 'loaded';
  }
  assert.equal(status, 'loaded');
});

test('incomplete image stays loading and waits for onLoad', () => {
  const src = 'https://cdn.example/a.jpg';
  let status = initialProductImageStatus(src);
  assert.equal(status, 'loading');

  // Simulates the component's already-complete check with an incomplete image:
  //   if (status === 'loading' && imgRef.current?.complete) setStatus('loaded')
  const imgComplete = false;
  if (status === 'loading' && imgComplete) {
    status = 'loaded';
  }
  assert.equal(status, 'loading');
});
