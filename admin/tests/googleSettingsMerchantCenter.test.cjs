const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

/**
 * Guards the Google Merchant Settings page UX contract.
 *
 * Products reach Merchant Center via the public URL feed (Scheduled fetch).
 * Gadgeto generates that file; it does not upload catalog rows through the
 * Content API. Optional Merchant API credentials only trigger
 * datasources.fetch on the existing URL data source — not a separate product
 * push and not OAuth through this admin UI.
 */
const ROOT = path.join(__dirname, '..');
const SETTINGS = path.join(ROOT, 'src', 'app', 'export', 'google', 'settings', 'page.tsx');
const OVERVIEW = path.join(ROOT, 'src', 'app', 'export', 'google', 'page.tsx');
const src = fs.readFileSync(SETTINGS, 'utf8');
const overview = fs.readFileSync(OVERVIEW, 'utf8');

test('exposes the public feed URL with copy and open actions', () => {
  assert.match(src, /status\.feed_url/, 'must render the public feed URL');
  assert.match(src, /navigator\.clipboard\.writeText\(status\.feed_url\)/, 'copy button');
  assert.match(src, /Копіювати URL/);
  assert.match(src, /target="_blank"/, 'open-in-new-tab link');
  assert.match(src, /Відкрити фід/);
  // The href must be the real feed URL, not a hard-coded domain.
  assert.doesNotMatch(src, /gadgeto\.com\.ua\/static\/exports/, 'no hard-coded feed URL');
});

test('offers a generate/export action using the single existing endpoint', () => {
  assert.match(src, /Згенерувати фід/);
  assert.match(src, /api\.post<GenerateResult>\('\/channels\/google\/generate-feed'\)/);
  // Must not invent a second generation route.
  const calls = [...src.matchAll(/api\.post(?:<[^>]*>)?\(\s*[`']([^`']+)/g)].map((m) => m[1]);
  const gen = calls.filter((c) => c.includes('generate'));
  assert.deepEqual(gen, ['/channels/google/generate-feed'], gen);
  // And it must be the same endpoint the Overview page uses.
  assert.match(overview, /'\/channels\/google\/generate-feed'/);
});

test('shows export result: status, exported, skipped, errors, warnings', () => {
  assert.match(src, /Остання генерація фіду/);
  assert.match(src, /Експортовано:/);
  assert.match(src, /Пропущено:/);
  assert.match(src, /Помилки:/);
  assert.match(src, /Попередження:/);
  assert.match(src, /run\.status/);
  // "last successful generation" must come from the API, not be invented.
  assert.match(src, /last_successful_export/);
  assert.match(src, /Остання успішна генерація/);
});

test('distinguishes "feed generated" from "Merchant Center connected"', () => {
  assert.match(src, /Файл фіду згенеровано/);
  assert.match(src, /merchant_center_connected/);
  assert.match(src, /Merchant API \(fetch URL-фіду\)/);
  assert.match(src, /Scheduled fetch за Feed URL/);
  assert.match(src, /datasources\.fetch/);
  // Must not imply OAuth UI login or Content API product upload.
  assert.doesNotMatch(src, /Підключено до Merchant Center/);
  assert.match(src, /не завантажує товари через Content API/);
  assert.match(src, /не надсилає товари в Google/);
});

test('explains the scheduled-fetch data source and that generate != upload', () => {
  assert.match(src, /Merchant Center/);
  assert.match(src, /Scheduled fetch/);
  assert.match(src, /Feed URL/);
  assert.match(src, /Джерело даних|джерело даних|Feeds/);
  assert.match(src, /перезаписує файл/);
});

test('status type declares the fields the page reads', () => {
  const type = src.slice(src.indexOf('type Status'), src.indexOf('type Preview'));
  for (const field of [
    'merchant_center_connected', 'last_successful_export', 'last_export',
    'feed_url', 'feed_exists', 'feed_size_bytes',
  ]) {
    assert.ok(type.includes(field), `Status type missing ${field}`);
  }
});
