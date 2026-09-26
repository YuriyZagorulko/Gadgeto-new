/**
 * Tests for the public-origin configuration used by metadataBase, canonical,
 * og:url, Product `offers.url`, sitemap `<loc>` and JSON-LD.
 *
 * The regression these guard: `SITE_URL` previously defaulted to
 * `http://localhost:3000` in every environment, so a production deployment
 * that forgot the variable emitted canonicals pointing at an unreachable origin.
 */
const assert = require('node:assert/strict');
const test = require('node:test');
const { load } = require('./helpers/loadTs.cjs');

const { resolveSiteUrl, isLocalOrigin } = load('../src/lib/site.ts');

const PROD = 'https://gadgeto.com.ua';

// ── Production strictness ────────────────────────────────────────────────────

test('production rejects a missing NEXT_PUBLIC_SITE_URL instead of defaulting', () => {
  for (const raw of [undefined, null, '', '   ']) {
    const result = resolveSiteUrl(raw, true);
    assert.equal(result.ok, false, `raw=${JSON.stringify(raw)} must be rejected`);
    assert.match(result.reason, /NEXT_PUBLIC_SITE_URL is required in production/);
  }
});

test('production rejects a localhost origin', () => {
  for (const raw of [
    'http://localhost:3000',
    'http://127.0.0.1:3000',
    'http://0.0.0.0:3000',
    'http://[::1]:3000',
    'http://frontend:3000',
    'http://storefront.localhost',
  ]) {
    const result = resolveSiteUrl(raw, true);
    assert.equal(result.ok, false, `${raw} must be rejected in production`);
    assert.match(result.reason, /local host/);
  }
});

test('production accepts the real public origin and strips a trailing slash', () => {
  const result = resolveSiteUrl(`${PROD}/`, true);
  assert.equal(result.ok, true);
  assert.equal(result.value, PROD);
  assert.ok(!result.value.endsWith('/'), 'SITE_URL must never end with a slash');
});

test('production accepts a public origin without a trailing slash', () => {
  assert.equal(resolveSiteUrl(PROD, true).value, PROD);
});

test('production rejects a schemeless origin', () => {
  const result = resolveSiteUrl('gadgeto.com.ua', true);
  assert.equal(result.ok, false);
  assert.match(result.reason, /not an absolute URL/);
});

test('production rejects a non-http(s) scheme', () => {
  const result = resolveSiteUrl('ftp://gadgeto.com.ua', true);
  assert.equal(result.ok, false);
  assert.match(result.reason, /http: or https:/);
});

test('a sub-path deployment keeps its prefix but no trailing slash', () => {
  const result = resolveSiteUrl('https://example.com/shop/', true);
  assert.equal(result.ok, true);
  assert.equal(result.value, 'https://example.com/shop');
});

// ── Development keeps working with zero configuration ────────────────────────

test('development falls back to localhost when the variable is absent', () => {
  for (const raw of [undefined, null, '', '  ']) {
    const result = resolveSiteUrl(raw, false);
    assert.equal(result.ok, true);
    assert.equal(result.value, 'http://localhost:3000');
  }
});

test('development accepts an explicit localhost origin', () => {
  const result = resolveSiteUrl('http://localhost:3000', false);
  assert.equal(result.ok, true);
  assert.equal(result.value, 'http://localhost:3000');
});

test('development accepts a configured public origin too', () => {
  assert.equal(resolveSiteUrl(PROD, false).value, PROD);
});

// ── localhost must never reach a resolved production value ──────────────────

test('no production resolution can ever yield a localhost origin', () => {
  const candidates = [
    undefined,
    '',
    'http://localhost:3000',
    'http://localhost',
    'https://localhost:8443',
    'http://127.0.0.1',
    'http://127.0.0.1:9999',
    'http://[::1]:3000',
    'http://0.0.0.0:3000',
    'http://backend:8000',
    'http://shop.internal',
    'https://staging.localhost',
    'not-a-url',
    'ftp://gadgeto.com.ua',
  ];

  for (const raw of candidates) {
    const result = resolveSiteUrl(raw, true);
    assert.equal(result.ok, false, `${raw} must not resolve in production`);
    assert.ok(
      !String(result.ok && result.value).includes('localhost'),
      `${raw} must not produce a localhost value`,
    );
  }
});

// ── Host classification ─────────────────────────────────────────────────────

test('isLocalOrigin separates loopback, docker, private-TLD and public hosts', () => {
  for (const host of [
    'localhost',
    'LocalHost',
    '127.0.0.1',
    '0.0.0.0',
    '::1',
    'backend',
    'app.local',
    'shop.internal',
    'store.corp',
    'db.intranet',
  ]) {
    assert.equal(isLocalOrigin(host), true, `${host} should be local`);
  }
  for (const host of ['gadgeto.com.ua', 'www.gadgeto.com.ua', 'example.co.uk', '8.8.8.8']) {
    assert.equal(isLocalOrigin(host), false, `${host} should be public`);
  }
});

