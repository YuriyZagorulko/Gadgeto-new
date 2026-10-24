/**
 * Tests for the sitemap index route handler (`app/sitemap.xml/route.ts`).
 *
 * Guards against regression of the production incident where `/sitemap.xml`
 * returned HTTP 404 although the route exists in source. Verifies:
 *  - valid XML sitemap index;
 *  - production HTTPS base URL (no localhost);
 *  - references only to real child sitemaps (pages, categories, products-N);
 *  - dynamic chunk count derived from backend total;
 *  - no duplicate URLs.
 */
const assert = require('node:assert/strict');
const test = require('node:test');

// ── Environment must be set BEFORE loading the module, because SITE_URL is
// ── resolved at module load time in src/lib/site.ts.
process.env.NEXT_PUBLIC_SITE_URL = 'https://gadgeto.com.ua';
process.env.NODE_ENV = 'production';
process.env.BACKEND_INTERNAL_URL = 'http://backend:8000';

// ── Mock fetch so the route handler does not need a live backend. ──
let lastFetchUrl = null;
let mockTotal = 86611;
global.fetch = async (url) => {
  lastFetchUrl = url.toString();
  return {
    ok: true,
    json: async () => ({ total: mockTotal }),
  };
};

const { load } = require('./helpers/loadTs.cjs');
const routeModule = load('../src/app/sitemap.xml/route.ts');

const { GET, revalidate } = routeModule;

test('sitemap index route exports GET handler', () => {
  assert.equal(typeof GET, 'function');
});

test('revalidate is set to 3600 seconds', () => {
  assert.equal(revalidate, 3600);
});

test('sitemap index returns HTTP 200 and valid XML', async () => {
  const res = await GET();
  assert.equal(res.status, 200);
  assert.equal(res.headers.get('content-type'), 'application/xml');
  const xml = await res.text();
  assert.ok(xml.startsWith('<?xml version="1.0" encoding="UTF-8"?>'));
  assert.ok(xml.includes('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'));
  assert.ok(xml.includes('</sitemapindex>'));
});

test('sitemap index references pages.xml and categories.xml', async () => {
  const res = await GET();
  const xml = await res.text();
  assert.ok(xml.includes('https://gadgeto.com.ua/sitemap/pages.xml'));
  assert.ok(xml.includes('https://gadgeto.com.ua/sitemap/categories.xml'));
});

test('sitemap index uses HTTPS production base URL, never localhost', async () => {
  const res = await GET();
  const xml = await res.text();
  assert.ok(xml.includes('https://gadgeto.com.ua/sitemap/'));
  assert.ok(!xml.includes('localhost'), 'no localhost URL in sitemap index');
  // Every <loc> URL must start with https:// (the xmlns attribute is exempt).
  const locUrls = xml.match(/<loc>(https?:\/\/[^<]+)<\/loc>/g);
  assert.ok(locUrls, 'sitemap index must contain <loc> entries');
  for (const loc of locUrls) {
    assert.ok(loc.startsWith('<loc>https://'), `URL must use HTTPS: ${loc}`);
  }
});

test('sitemap index product chunks match backend total (5000 per chunk)', async () => {
  mockTotal = 86611; // 17 full chunks + 1 partial = 18 chunks
  lastFetchUrl = null;
  const res = await GET();
  const xml = await res.text();

  // The index asked the backend for the total.
  assert.ok(lastFetchUrl.includes('/api/v1/sitemap/entries?offset=0&limit=1'));

  // 86611 / 5000 = 17.32 → ceil = 18 chunks.
  for (let i = 1; i <= 18; i += 1) {
    assert.ok(xml.includes(`https://gadgeto.com.ua/sitemap/products-${i}.xml`), `missing products-${i}.xml`);
  }
  // Chunk 19 does not exist.
  assert.ok(!xml.includes('https://gadgeto.com.ua/sitemap/products-19.xml'), 'products-19.xml must not be listed');
});

test('sitemap index falls back to a single product chunk when backend fails', async () => {
  mockTotal = 0;
  lastFetchUrl = null;
  // Make fetch throw to simulate backend unavailable.
  global.fetch = async () => {
    throw new Error('backend unreachable');
  };
  try {
    const res = await GET();
    const xml = await res.text();
    assert.equal(res.status, 200);
    // Should still list products-1.xml as the fallback chunk.
    assert.ok(xml.includes('https://gadgeto.com.ua/sitemap/products-1.xml'));
    assert.ok(!xml.includes('https://gadgeto.com.ua/sitemap/products-2.xml'));
  } finally {
    // Restore mock fetch.
    global.fetch = async (url) => {
      lastFetchUrl = url.toString();
      return {
        ok: true,
        json: async () => ({ total: mockTotal }),
      };
    };
  }
});

test('sitemap index has no duplicate URLs', async () => {
  mockTotal = 86611;
  const res = await GET();
  const xml = await res.text();
  const matches = xml.match(/<loc>([^<]+)<\/loc>/g);
  assert.ok(matches, 'sitemap index must contain <loc> entries');
  const urls = matches.map((m) => m.replace('<loc>', '').replace('</loc>', ''));
  const unique = [...new Set(urls)];
  assert.equal(urls.length, unique.length, `duplicate URLs found in sitemap index: ${urls.length} total vs ${unique.length} unique`);
});

test('sitemap index fetches from the backend sitemap entries endpoint', async () => {
  mockTotal = 100;
  lastFetchUrl = null;
  await GET();
  assert.ok(lastFetchUrl.includes('/api/v1/sitemap/entries'), 'must call /api/v1/sitemap/entries');
  assert.ok(lastFetchUrl.includes('offset=0'), 'must request offset=0');
  assert.ok(lastFetchUrl.includes('limit=1'), 'must request limit=1');
});