const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

/**
 * Admin sales-analytics dashboard tests.
 *
 * The admin has no third-party test runner and no React testing library, so
 * (following tests/productFilters.test.cjs) pure TypeScript helpers are loaded
 * through the already-installed `typescript` compiler. That keeps the suite
 * dependency-free while still covering the logic that decides what the browser
 * sends to the API.
 *
 * Component rendering is verified by static inspection instead: the endpoint
 * paths, the absence of client-side sorting/filtering and the absence of
 * marketplace credentials are all asserted against the real source files.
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

const A = require('../src/lib/analytics.ts');
const { formatPrice } = require('../src/lib/format.ts');

const TODAY = new Date(2026, 8, 30); // 2026-09-30, local

/* ── Date period selector ───────────────────────────────────────────── */

test('Сьогодні returns a single-day inclusive range', () => {
  assert.deepEqual(A.resolvePeriod('today', TODAY), { from: '2026-09-30', to: '2026-09-30' });
});

test('7 днів covers 7 calendar days ending today (no off-by-one)', () => {
  const r = A.resolvePeriod('last7', TODAY);
  assert.equal(r.from, '2026-09-24');
  assert.equal(r.to, '2026-09-30');
  assert.equal(A.rangeLengthDays(r), 7);
});

test('30 днів covers 30 calendar days ending today', () => {
  const r = A.resolvePeriod('last30', TODAY);
  assert.equal(r.from, '2026-09-01');
  assert.equal(r.to, '2026-09-30');
  assert.equal(A.rangeLengthDays(r), 30);
});

test('Цей місяць starts on the 1st and ends today', () => {
  const r = A.resolvePeriod('thisMonth', TODAY);
  assert.equal(r.from, '2026-09-01');
  assert.equal(r.to, '2026-09-30');
});

test('Увесь період sends NO from/to so the API returns full history', () => {
  const r = A.resolvePeriod('all', TODAY);
  assert.deepEqual(r, {});
  assert.equal(A.rangeLengthDays(r), null);
  const p = A.summaryParams({ range: r, channel: '' });
  assert.equal(p.from, undefined);
  assert.equal(p.to, undefined);
});

test('range crosses a month boundary correctly', () => {
  const r = A.resolvePeriod('last7', new Date(2026, 2, 3)); // 2026-03-03
  assert.equal(r.from, '2026-02-25');
  assert.equal(r.to, '2026-03-03');
});

test('range crosses a year boundary correctly', () => {
  const r = A.resolvePeriod('last7', new Date(2026, 0, 3)); // 2026-01-03
  assert.equal(r.from, '2025-12-28');
  assert.equal(r.to, '2026-01-03');
});

test('a leap year is handled by the date arithmetic', () => {
  const r = A.resolvePeriod('last7', new Date(2024, 2, 3)); // 2024-03-03
  assert.equal(r.from, '2024-02-26');
  assert.equal(r.to, '2024-03-03');
});

/* ── Timezone safety: the classic off-by-one-day bug ────────────────── */

test('toIsoDate uses LOCAL parts, not toISOString (UTC)', () => {
  // 23:30 local on 2026-09-30. East of UTC, toISOString() emits 2026-10-01
  // and silently moves the selected day.
  assert.equal(A.toIsoDate(new Date(2026, 8, 30, 23, 30)), '2026-09-30');
});

test('a date built from local midnight never shifts a day', () => {
  assert.equal(A.toIsoDate(new Date(2026, 8, 30, 0, 0, 0)), '2026-09-30');
});

test('single-digit month and day are zero-padded', () => {
  assert.equal(A.toIsoDate(new Date(2026, 0, 5)), '2026-01-05');
});

test('December to January rolls the year, not just the month', () => {
  assert.equal(A.toIsoDate(new Date(2027, 0, 1)), '2027-01-01');
});

/* ── Grouping selection ─────────────────────────────────────────────── */

test('short ranges group by day, long ranges step up to week then month', () => {
  assert.equal(A.resolveGrouping({ from: '2026-09-01', to: '2026-09-30' }), 'day');   // 30d
  assert.equal(A.resolveGrouping({ from: '2026-01-01', to: '2026-06-30' }), 'week');  // 181d
  assert.equal(A.resolveGrouping({ from: '2020-01-01', to: '2026-09-30' }), 'month'); // >240d
  assert.equal(A.resolveGrouping({}), 'month');                                      // unbounded
});

test('the day/week/month thresholds follow the documented boundaries', () => {
  // 45 days is the last day-granularity span.
  assert.equal(A.resolveGrouping({ from: '2026-08-01', to: '2026-09-14' }), 'day');
  // 46 days already steps up to weeks.
  assert.equal(A.resolveGrouping({ from: '2026-08-01', to: '2026-09-15' }), 'week');
});

test('every grouping the UI can pick is one the API actually supports', () => {
  const allowed = new Set(['day', 'week', 'month']);
  for (const r of [
    { from: '2026-09-30', to: '2026-09-30' },
    { from: '2026-01-01', to: '2026-09-30' },
    { from: '2015-01-01', to: '2026-09-30' },
    {},
  ]) {
    assert.ok(allowed.has(A.resolveGrouping(r)), `unsupported grouping for ${JSON.stringify(r)}`);
  }
});

/* ── Channel filter ─────────────────────────────────────────────────── */

test('the three channels the API defines are the three the UI offers', () => {
  assert.deepEqual([...A.ANALYTICS_CHANNELS], ['website', 'prom', 'rozetka']);
  assert.equal(A.CHANNEL_LABELS.website, 'Сайт');
  assert.equal(A.CHANNEL_LABELS.prom, 'Prom.ua');
  assert.equal(A.CHANNEL_LABELS.rozetka, 'Rozetka');
});

test('all-channels omits the channel parameter entirely', () => {
  assert.equal(A.summaryParams({ range: {}, channel: '' }).channel, undefined);
  assert.equal(A.topProductsParams({ range: {}, channel: '' }, 10).channel, undefined);
  assert.equal(A.productTableParams({
    range: {}, channel: '', search: '', sort: '', order: 'desc', page: 1, pageSize: 20,
  }).channel, undefined);
});

test('a selected channel is sent to every endpoint that supports it', () => {
  const f = { range: {}, channel: 'prom' };
  assert.equal(A.summaryParams(f).channel, 'prom');
  assert.equal(A.salesOverTimeParams(f, 'day').channel, 'prom');
  assert.equal(A.topProductsParams(f, 10).channel, 'prom');
  assert.equal(A.productTableParams({
    ...f, search: '', sort: 'revenue', order: 'desc', page: 1, pageSize: 20,
  }).channel, 'prom');
});

test('channels endpoint does NOT receive a channel filter', () => {
  // /channels exists to compare channels; filtering it defeats its purpose and
  // the API would ignore the parameter anyway.
  assert.equal(A.channelsParams({ range: {}, channel: 'prom' }).channel, undefined);
});

test('acquisition endpoint does NOT receive a channel filter', () => {
  // It is website-only by design; marketplace orders come back separately.
  assert.equal(A.acquisitionParams({ range: {}, channel: 'rozetka' }).channel, undefined);
});

/* ── Product table request shape ────────────────────────────────────── */

const baseQuery = {
  range: { from: '2026-09-01', to: '2026-09-30' },
  channel: '',
  search: '',
  sort: '',
  order: 'desc',
  page: 1,
  pageSize: 20,
};

test('product table sends the inclusive from/to range', () => {
  const p = A.productTableParams(baseQuery);
  assert.equal(p.from, '2026-09-01');
  assert.equal(p.to, '2026-09-30');
});

test('product table uses page_size (not per_page) and clamps it', () => {
  assert.equal(A.productTableParams(baseQuery).page_size, 20);
  assert.equal(A.productTableParams({ ...baseQuery, pageSize: 100 }).page_size, 100);
  // The backend rejects anything above 200.
  assert.equal(A.productTableParams({ ...baseQuery, pageSize: 5000 }).page_size, 200);
});

test('blank search is omitted rather than sent as an empty string', () => {
  assert.equal(A.productTableParams({ ...baseQuery, search: '   ' }).search, undefined);
  assert.equal(A.productTableParams({ ...baseQuery, search: ' lenovo ' }).search, 'lenovo');
});

test('order is only sent when a sort key is active', () => {
  assert.equal(A.productTableParams({ ...baseQuery, sort: '', order: 'desc' }).order, undefined);
  assert.equal(A.productTableParams({ ...baseQuery, sort: 'units', order: 'asc' }).order, 'asc');
});

test('page is always a positive integer', () => {
  assert.equal(A.productTableParams({ ...baseQuery, page: 0 }).page, 1);
  assert.equal(A.productTableParams({ ...baseQuery, page: -3 }).page, 1);
  assert.equal(A.productTableParams({ ...baseQuery, page: 4 }).page, 4);
});

test('top-products limit is clamped to the backend maximum of 100', () => {
  const f = { range: {}, channel: '' };
  assert.equal(A.topProductsParams(f, 10).limit, 10);
  assert.equal(A.topProductsParams(f, 5000).limit, 100);
  assert.equal(A.topProductsParams(f, 0).limit, 1);
});

test('default page size and top limit match the documented values', () => {
  assert.equal(A.DEFAULT_PAGE_SIZE, 20);
  assert.equal(A.DEFAULT_TOP_LIMIT, 10);
  assert.equal(A.MAX_TOP_LIMIT, 100);
});

/* ── Sorting ────────────────────────────────────────────────────────── */

test('clicking a new column sorts numbers descending, name ascending', () => {
  assert.deepEqual(A.toggleSort('', 'desc', 'revenue'), { sort: 'revenue', order: 'desc' });
  assert.deepEqual(A.toggleSort('', 'desc', 'units'), { sort: 'units', order: 'desc' });
  assert.deepEqual(A.toggleSort('', 'desc', 'name'), { sort: 'name', order: 'asc' });
});

test('clicking the active column toggles the direction', () => {
  assert.deepEqual(A.toggleSort('revenue', 'desc', 'revenue'), { sort: 'revenue', order: 'asc' });
  assert.deepEqual(A.toggleSort('revenue', 'asc', 'revenue'), { sort: 'revenue', order: 'desc' });
});

test('switching columns resets to that column default direction', () => {
  assert.deepEqual(A.toggleSort('name', 'asc', 'revenue'), { sort: 'revenue', order: 'desc' });
});

test('every sortable key is one the backend whitelist accepts', () => {
  const backend = new Set([
    'name', 'orders', 'units', 'revenue',
    'website_orders', 'website_units', 'website_revenue',
    'prom_orders', 'prom_units', 'prom_revenue',
    'rozetka_orders', 'rozetka_units', 'rozetka_revenue',
  ]);
  for (const k of A.PRODUCT_SORT_KEYS) {
    assert.ok(backend.has(k), `${k} is not a backend sort key`);
  }
  assert.equal(A.PRODUCT_SORT_KEYS.length, backend.size);
});

test('sort keys offered in the UI cover name, orders, units, revenue and channels', () => {
  for (const k of ['name', 'orders', 'units', 'revenue',
                   'website_revenue', 'prom_revenue', 'rozetka_revenue']) {
    assert.ok(A.isProductSortKey(k), `${k} must be sortable`);
  }
  assert.equal(A.isProductSortKey('price'), false);
  assert.equal(A.isProductSortKey(null), false);
  assert.equal(A.isProductSortKey(''), false);
});


/* ── URL state ──────────────────────────────────────────────────────── */

test('dashboard URL defaults are sane', () => {
  const q = A.parseDashboardQuery(new URLSearchParams(''));
  assert.equal(q.period, 'last30');
  assert.equal(q.channel, '');
  assert.equal(q.page, 1);
  assert.equal(q.pageSize, 20);
  assert.equal(q.sort, '');
  assert.equal(q.order, 'desc');
});

test('unknown or hostile URL values fall back to defaults', () => {
  const q = A.parseDashboardQuery(new URLSearchParams(
    'period=hack&channel=amazon&sort=price;drop&order=sideways&page=-9&page_size=9999',
  ));
  assert.equal(q.period, 'last30');
  assert.equal(q.channel, '');
  assert.equal(q.sort, '');
  assert.equal(q.order, 'desc');
  assert.equal(q.page, 1);
  assert.equal(q.pageSize, 20);
});

test('valid URL values are preserved', () => {
  const q = A.parseDashboardQuery(new URLSearchParams(
    'period=today&channel=rozetka&sort=units&order=asc&page=3&page_size=50&search=lenovo',
  ));
  assert.equal(q.period, 'today');
  assert.equal(q.channel, 'rozetka');
  assert.equal(q.sort, 'units');
  assert.equal(q.order, 'asc');
  assert.equal(q.page, 3);
  assert.equal(q.pageSize, 50);
  assert.equal(q.search, 'lenovo');
});

test('changing a filter resets the page but preserves the other state', () => {
  const p = new URL(A.buildDashboardPath(
    'period=last7&page=4&sort=units&order=asc&search=lenovo', { period: 'last30' }, true,
  ), 'http://admin.local').searchParams;
  assert.equal(p.get('page'), null, 'page must reset to 1');
  assert.equal(p.get('period'), 'last30');
  assert.equal(p.get('sort'), 'units');
  assert.equal(p.get('order'), 'asc');
  assert.equal(p.get('search'), 'lenovo');
});

test('paging preserves every filter', () => {
  const p = new URL(A.buildDashboardPath(
    'period=today&channel=prom&search=a', { page: 7 },
  ), 'http://admin.local').searchParams;
  assert.equal(p.get('page'), '7');
  assert.equal(p.get('period'), 'today');
  assert.equal(p.get('channel'), 'prom');
  assert.equal(p.get('search'), 'a');
});

test('clearing a filter removes it from the URL', () => {
  const p = new URL(A.buildDashboardPath(
    'channel=prom&search=abc', { channel: undefined, search: undefined },
  ), 'http://admin.local').searchParams;
  assert.equal(p.get('channel'), null);
  assert.equal(p.get('search'), null);
});

test('the analytics path targets /dashboard/analytics, never bare /dashboard', () => {
  // REGRESSION: the helper used to emit `/dashboard?...`, which is a redirect to
  // `/dashboard/info`. Every filter change therefore navigated the admin off the
  // analytics page. It must now name the route that actually hosts the UI.
  assert.equal(A.buildDashboardPath('', {}), '/dashboard/analytics');
  assert.equal(
    A.buildDashboardPath('period=today', {}),
    '/dashboard/analytics?period=today',
  );
});

test('selecting ANY period stays on the analytics route', () => {
  for (const preset of ['today', 'last7', 'last30', 'thisMonth', 'all']) {
    const path = A.buildDashboardPath('', { period: preset }, true);
    assert.ok(path.startsWith('/dashboard/analytics'),
      `selecting ${preset} left the analytics page: ${path}`);
    assert.ok(!path.startsWith('/dashboard?'),
      `selecting ${preset} navigated to the /dashboard redirect: ${path}`);
    const params = new URL(path, 'http://admin.local').searchParams;
    assert.equal(params.get('period'), preset);
  }
});

test('changing the channel also stays on the analytics route', () => {
  // The same helper drives the channel selector, so it had the same bug.
  for (const channel of ['prom', 'rozetka', 'website']) {
    const path = A.buildDashboardPath('period=last30', { channel }, true);
    assert.ok(path.startsWith('/dashboard/analytics'),
      `selecting channel ${channel} left the analytics page: ${path}`);
  }
  assert.equal(
    A.buildDashboardPath('period=last30', { channel: '' }, true),
    '/dashboard/analytics?period=last30',
  );
});

test('the emitted route is the one the analytics page is mounted on', () => {
  // Guards against the two drifting apart again.
  const analyticsPage = fs.readFileSync(ANALYTICS_PAGE, 'utf8');
  assert.ok(analyticsPage.includes('<AnalyticsSection'));
  assert.equal(A.ANALYTICS_ROUTE, '/dashboard/analytics');
});

/* ── Formatting ─────────────────────────────────────────────────────── */

test('zero and invalid shares render as 0%, never NaN%', () => {
  assert.equal(A.formatShare(0), '0%');
  assert.equal(A.formatShare(null), '0%');
  assert.equal(A.formatShare(undefined), '0%');
  assert.equal(A.formatShare(NaN), '0%');
  assert.equal(A.formatShare(-1), '0%', 'a negative share is not displayed as a percentage');
});

test('shares keep a decimal for small channels and round large ones', () => {
  // Below 10% the extra decimal keeps a small channel visible at all.
  assert.equal(A.formatShare(0.004), '0.4%');
  assert.equal(A.formatShare(0.075), '7.5%');
  // At or above 10% a whole percent is cleaner and matches the API's own
  // 4-decimal rounding (e.g. 0.4213 -> 42%).
  assert.equal(A.formatShare(0.4213), '42%');
  assert.equal(A.formatShare(0.25), '25%');
  assert.equal(A.formatShare(1), '100%');
});

test('counts format as Ukrainian numbers, zero stays 0', () => {
  assert.equal(A.formatCount(0), '0');
  assert.equal(A.formatCount(null), '0');
  // Intl uses a NARROW NO-BREAK SPACE (U+202F) as the uk-UA group separator,
  // so normalise before comparing.
  assert.equal(A.formatCount(1234).replace(/[\s  ]/g, ''), '1234');
});

test('a zero channel cell shows an em dash, not a fabricated zero', () => {
  assert.equal(A.formatChannelCell(0, 0, 0, formatPrice), '—');
});

test('a populated channel cell shows orders, units and revenue', () => {
  const cell = A.formatChannelCell(12, 15, 2450000, formatPrice);
  assert.ok(cell.includes('12 зам.'), cell);
  assert.ok(cell.includes('15 шт.'), cell);
  assert.ok(cell.includes(formatPrice(2450000)), cell);
});

test('a channel cell omits zero components', () => {
  assert.equal(A.formatChannelCell(3, 0, 0, formatPrice), '3 зам.');
});

test('acquisition sources have Ukrainian labels, Unknown included', () => {
  assert.equal(A.acquisitionLabel('Unknown'), 'Невідомо');
  assert.equal(A.acquisitionLabel('Direct'), 'Прямі заходи');
  assert.equal(A.acquisitionLabel('Google Ads'), 'Google Ads');
  // An unrecognised source is passed through, never dropped or invented.
  assert.equal(A.acquisitionLabel('Something New'), 'Something New');
});

test('bar widths are proportional and never NaN', () => {
  assert.deepEqual(A.barWidths([50, 25, 0]), [100, 50, 0]);
  assert.deepEqual(A.barWidths([0, 0, 0]), [0, 0, 0]);
  assert.deepEqual(A.barWidths([]), []);
  assert.deepEqual(A.barWidths([NaN, 10]), [0, 100]);
});

test('bucket dates render per grouping', () => {
  assert.equal(A.formatBucketDate('2026-09-05', 'day'), '05.09.2026');
  assert.equal(A.formatBucketDate('2026-09-05', 'week'), '05.09');
  assert.equal(A.formatBucketDate('2026-09-05', 'month'), 'вересень 2026 р.');
});

test('an unparseable bucket date degrades to the raw string', () => {
  assert.equal(A.formatBucketDate('not-a-date', 'day'), 'not-a-date');
});


/* ══════════════════════════════════════════════════════════════════════ */
/* Source-level guards (no React test runner is available)              */
/* ══════════════════════════════════════════════════════════════════════ */

const SECTION = path.join(ROOT, 'src', 'components', 'analytics', 'AnalyticsSection.tsx');
const PARTS = path.join(ROOT, 'src', 'components', 'analytics', 'parts.tsx');
const PAGE = path.join(ROOT, 'src', 'app', 'dashboard', 'page.tsx');
const INFO_PAGE = path.join(ROOT, 'src', 'app', 'dashboard', 'info', 'page.tsx');
const ANALYTICS_PAGE = path.join(ROOT, 'src', 'app', 'dashboard', 'analytics', 'page.tsx');
const INFO_COMPONENT = path.join(ROOT, 'src', 'components', 'dashboard', 'DashboardInfo.tsx');
const SUBNAV = path.join(ROOT, 'src', 'components', 'dashboard', 'DashboardSubNav.tsx');
const SHELL = path.join(ROOT, 'src', 'components', 'AppShell.tsx');
const sectionSrc = fs.readFileSync(SECTION, 'utf8');
const partsSrc = fs.readFileSync(PARTS, 'utf8');
const pageSrc = fs.readFileSync(PAGE, 'utf8');
const infoPageSrc = fs.readFileSync(INFO_PAGE, 'utf8');
const analyticsPageSrc = fs.readFileSync(ANALYTICS_PAGE, 'utf8');
const infoComponentSrc = fs.readFileSync(INFO_COMPONENT, 'utf8');
const subnavSrc = fs.readFileSync(SUBNAV, 'utf8');
const shellSrc = fs.readFileSync(SHELL, 'utf8');

test('the analytics components and BOTH subpages exist', () => {
  for (const f of [SECTION, PARTS, INFO_PAGE, ANALYTICS_PAGE, INFO_COMPONENT, SUBNAV]) {
    assert.ok(fs.existsSync(f), `${path.relative(ROOT, f)} is missing`);
  }
});

test('the analytics content lives on the statistics subpage only', () => {
  assert.ok(analyticsPageSrc.includes('<AnalyticsSection />'),
    'the analytics section must be on /dashboard/analytics');
  assert.ok(!infoPageSrc.includes('AnalyticsSection'),
    'the information page must NOT render analytics');
  assert.ok(!infoComponentSrc.includes('AnalyticsSection'),
    'the information component must NOT render analytics');
  assert.ok(!infoComponentSrc.includes('/analytics/'),
    'the information page must not link to or call the analytics API');
});

test('the information subpage keeps the pre-existing dashboard content', () => {
  // The original cards and tables must survive the move, unchanged.
  for (const fragment of [
    '<StatSection title="Товари"',
    '<StatSection title="Замовлення"',
    'Останні замовлення',
    'Останні імпорти',
    "api.get<Stats>('/dashboard/stats')",
  ]) {
    assert.ok(infoComponentSrc.includes(fragment), `the info page lost: ${fragment}`);
  }
  assert.ok(infoPageSrc.includes('<DashboardInfo />'));
  assert.ok(infoPageSrc.includes('<DashboardSubNav />'));
});

test('the statistics subpage renders the analytics inside Suspense', () => {
  // useSearchParams requires a Suspense boundary or the build fails.
  assert.ok(analyticsPageSrc.includes('<Suspense'));
  assert.ok(analyticsPageSrc.includes('<AnalyticsSection />'));
  assert.ok(analyticsPageSrc.includes('<DashboardSubNav />'));
});

test('the dashboard root redirects to the information subpage', () => {
  assert.ok(pageSrc.includes("redirect('/dashboard/info')"),
    '/dashboard must redirect to /dashboard/info');
  // The old content must NOT be duplicated at the section root.
  assert.ok(!pageSrc.includes('StatSection'));
  assert.ok(!pageSrc.includes('AnalyticsSection'));
});

test('Панель керування exposes Інформація and Статистика in the sidebar', () => {
  const group = shellSrc.slice(
    shellSrc.indexOf("label: 'Панель керування'"),
  );
  const block = group.slice(0, group.indexOf(']}'));
  assert.ok(block.includes("href: '/dashboard/info'"), 'sidebar must link to Інформація');
  assert.ok(block.includes("href: '/dashboard/analytics'"), 'sidebar must link to Статистика');
  assert.ok(block.includes("label: 'Інформація'"));
  assert.ok(block.includes("label: 'Статистика'"));
  // It is a parent GROUP, not a leaf page.
  assert.ok(block.includes('children:'), 'Панель керування must be a group');
});

test('the sub-navigation lists both children with exact-match active state', () => {
  assert.ok(subnavSrc.includes("label: 'Інформація'"));
  assert.ok(subnavSrc.includes("label: 'Статистика'"));
  assert.ok(subnavSrc.includes("href: '/dashboard/info'"));
  assert.ok(subnavSrc.includes("href: '/dashboard/analytics'"));
  // Exact match, so /dashboard/analytics never highlights Інформація.
  assert.ok(/pathname === item\.href/.test(subnavSrc),
    'sub-nav active state must use an exact match');
  assert.ok(subnavSrc.includes('aria-current'),
    'the active sub-nav item must expose aria-current');
});

test('all seven analytics endpoints are consumed', () => {
  for (const ep of [
    '/analytics/summary',
    '/analytics/sales-over-time',
    '/analytics/channels',
    '/analytics/products/top-by-units',
    '/analytics/products/top-by-revenue',
    '/analytics/products',
    '/analytics/acquisition',
  ]) {
    assert.ok(sectionSrc.includes(ep), `dashboard must call ${ep}`);
  }
});

test('no admin call passes a leading /admin (the double-prefix 404)', () => {
  const calls = [...sectionSrc.matchAll(/api\.(?:get|post|put|delete)(?:<[^>]*>)?\(\s*[`']([^`']+)/g)]
    .map((m) => m[1]);
  assert.ok(calls.length > 0, 'no api calls found');
  const offenders = calls.filter((c) => c.split('?')[0].startsWith('/admin/'));
  assert.deepEqual(offenders, [], 'api.*() must NOT include /admin — next.config.js adds it');
});

test('every analytics call rewrites to a registered backend route', () => {
  const REGISTERED = new Set([
    '/api/v1/admin/analytics/summary',
    '/api/v1/admin/analytics/sales-over-time',
    '/api/v1/admin/analytics/channels',
    '/api/v1/admin/analytics/products',
    '/api/v1/admin/analytics/products/top-by-units',
    '/api/v1/admin/analytics/products/top-by-revenue',
    '/api/v1/admin/analytics/acquisition',
  ]);
  const calls = [...sectionSrc.matchAll(/api\.get(?:<[^>]*>)?\(\s*[`']([^`']+)/g)]
    .map((m) => m[1].split('?')[0]);
  assert.ok(calls.length > 0, 'no api.get calls found');
  for (const call of calls) {
    const route = ('/api' + call).replace(/^\/api/, '/api/v1/admin');
    assert.ok(REGISTERED.has(route), `${call} rewrites to unregistered ${route}`);
  }
});

test('no marketplace credentials or direct marketplace calls reach the browser', () => {
  // Strip comments first: prose may legitimately mention "Prom.ua" or
  // "smoothing", but CODE must never contain a marketplace host or a secret.
  const code = (s) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  for (const f of [sectionSrc, partsSrc, pageSrc]) {
    // A marketplace host only counts when it looks like an actual URL/host.
    assert.ok(!/(?:https?:)?\/\/[a-z0-9.-]*prom\.ua/i.test(f), 'marketplace host must not appear');
    assert.ok(!/(?:https?:)?\/\/[a-z0-9.-]*rozetka\.com\.ua/i.test(f), 'marketplace host must not appear');
    assert.ok(!/api[_-]?key|apikey|client_secret|api[_-]?token/i.test(code(f)),
      'no credentials may be embedded in code');
  }
});

test('the UI never sorts or filters the current page in JavaScript', () => {
  assert.ok(!/\.sort\s*\(/.test(sectionSrc), 'no client-side .sort() on API rows');
  assert.ok(!/\.filter\s*\(/.test(sectionSrc), 'no client-side .filter() on API rows');
});

test('the frontend does not recompute revenue, units or the average order value', () => {
  assert.ok(!/reduce\s*\(/.test(sectionSrc), 'no client-side aggregation');
  assert.ok(sectionSrc.includes('summary.average_order_value'),
    'the AOV must come from the API, not be recomputed');
  assert.ok(sectionSrc.includes('summary.revenue'));
  assert.ok(sectionSrc.includes('summary.units'));
});

test('no metric the backend does not provide is displayed', () => {
  for (const w of ['ROAS', 'CAC', 'маржинальність', 'прибуток', 'кількість клієнтів']) {
    assert.ok(!sectionSrc.includes(w), `must not display "${w}" — the API has no such metric`);
  }
  // Gross revenue must not be relabelled as net or profit.
  assert.ok(!sectionSrc.includes('Чиста виручка'));
  // And the UI says so explicitly.
  assert.ok(sectionSrc.includes('Без урахування повернень'));
});

test('channels are never ranked or called best/worst', () => {
  for (const w of ['найкращ', 'найгірш', 'best', 'worst']) {
    assert.ok(!sectionSrc.toLowerCase().includes(w),
      `must not rank channels ("${w}") — reporting is factual only`);
  }
});


test('the acquisition panel is visually separate from channel sales', () => {
  assert.ok(sectionSrc.includes('Джерела трафіку сайту'));
  assert.ok(sectionSrc.includes('Лише замовлення з сайту'));
  assert.ok(sectionSrc.includes('Продажі на маркетплейсах (не трафік сайту)'));
});

test('search is debounced rather than fired on every keystroke', () => {
  assert.ok(sectionSrc.includes('debounceRef'), 'search must be debounced');
  assert.ok(/setTimeout\([\s\S]{0,200}400\)/.test(sectionSrc), 'expected a debounce interval');
});

test('each section renders its own loading, error and empty state', () => {
  for (const state of ['PanelSkeleton', 'PanelError', 'PanelEmpty']) {
    assert.ok(sectionSrc.includes(state), `${state} must be used`);
    assert.ok(partsSrc.includes(`export function ${state}`), `${state} must exist`);
  }
  // One failing endpoint must not blank the whole page.
  assert.ok(!/if \(error\) return <ErrorState/.test(sectionSrc),
    'the analytics section must not early-return the page on a single failure');
});

test('the dashboard stays light — no dark theme', () => {
  for (const f of [sectionSrc, partsSrc]) {
    assert.ok(!/\bdark:/.test(f), 'no dark-mode variants');
  }
  // Panels, cards and rows use a light surface. A dark chart TOOLTIP is
  // deliberate and conventional: it only appears on hover and improves
  // contrast against the light chart, so it is allowed.
  assert.ok(partsSrc.includes('bg-white'), 'panels must use a light surface');
  const tooltipDark = partsSrc.match(/bg-(?:gray-9|slate-9|black)[^"']*/g) || [];
  for (const cls of tooltipDark) {
    const line = partsSrc.split('\n').find((l) => l.includes(cls)) || '';
    assert.ok(line.includes('pointer-events-none'),
      `only a hover tooltip may be dark, found: ${cls.trim()}`);
  }
});

test('sortable headers expose aria-sort for assistive technology', () => {
  assert.ok(sectionSrc.includes('aria-sort='), 'product table headers need aria-sort');
  assert.ok(sectionSrc.includes("aria-sort={active ? (order === 'asc'"));
});

test('the chart has a non-visual text fallback', () => {
  assert.ok(partsSrc.includes('<table className="sr-only">'),
    'the chart needs a screen-reader data table');
  assert.ok(partsSrc.includes('aria-label='), 'chart needs an accessible name');
});

test('colour is not the only channel indicator (labels are always present)', () => {
  assert.ok(partsSrc.includes('r.label'), 'bar rows must print their label as text');
  assert.ok(partsSrc.includes('r.valueText'), 'bar rows must print their value as text');
});

test('the chart has no smoothing and a zero baseline', () => {
  // Bars, not a spline: a curve would imply values the data does not contain.
  // Comments are stripped so the rationale prose does not trip the check.
  const code = partsSrc.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  assert.ok(!/smooth|cubic|curve|monotone|bezier/i.test(code), 'no smoothing in chart code');
  // max is floored at 1 so an empty/zero series cannot divide by zero.
  // max is floored at 1 so an empty/zero series cannot divide by zero.
  assert.ok(/Math\.max\(1, dataMax\)/.test(partsSrc),
    'y-scale needs a zero baseline');
});

test('the refresh button never writes to the read-only analytics API', () => {
  assert.ok(sectionSrc.includes('Оновити статистику'));
  assert.ok(!/api\.post/.test(sectionSrc),
    'the analytics endpoints are read-only; the UI must not POST to them');
});

test('zero-data is an expected state with plain-language copy', () => {
  assert.ok(sectionSrc.includes('Немає продажів за вибраний період'));
  assert.ok(sectionSrc.includes('Немає товарів за вибрані умови'));
  assert.ok(partsSrc.includes('Немає продажів за вибраний період'));
});

test('no new runtime dependency was introduced', () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, 'package.json'), 'utf8'));
  assert.deepEqual(
    Object.keys(pkg.dependencies).sort(),
    ['axios', 'clsx', 'date-fns', 'next', 'react', 'react-dom', 'tailwind-merge', 'zod', 'zustand'],
    'no chart library or other dependency may be added',
  );
});

/* ══════════════════════════════════════════════════════════════════════ */
/* Hooks must stay inside a component                                    */
/* ══════════════════════════════════════════════════════════════════════ */

/**
 * Regression guard for "Invalid hook call ... at the last line of the file".
 *
 * A hook accidentally left at MODULE scope type-checks fine and still builds,
 * because `useState` is just a function call as far as the compiler and the
 * bundler are concerned — the failure only appears at runtime in the browser.
 * `tsc` and `next build` both passed while a stray `const [tick, setTick] =
 * useState(0);` sat after the final `}` of the module, so the defect has to be
 * caught structurally here instead.
 */
const HOOK_NAMES = new Set([
  'useState', 'useEffect', 'useMemo', 'useCallback', 'useRef', 'useContext',
  'useReducer', 'useLayoutEffect', 'useSyncExternalStore', 'useTransition',
  'useDeferredValue', 'useId', 'useToast',
]);

/** Line numbers of hook calls that are not inside any function body. */
function moduleLevelHookLines(file) {
  const sf = ts.createSourceFile(
    file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.ES2020, true, ts.ScriptKind.TSX,
  );
  const found = [];
  const entersFunction = (n) =>
    ts.isFunctionDeclaration(n) || ts.isFunctionExpression(n) ||
    ts.isArrowFunction(n) || ts.isMethodDeclaration(n) ||
    ts.isConstructorDeclaration(n) || ts.isGetAccessor(n) || ts.isSetAccessor(n);

  // `insideFn` is set as soon as we descend under any function node, so a hook
  // inside a component, a callback or a custom hook is correctly ignored.
  const walk = (n, insideFn) => {
    if (insideFn) return;
    if (
      ts.isCallExpression(n) && ts.isIdentifier(n.expression) &&
      HOOK_NAMES.has(n.expression.text)
    ) {
      found.push(sf.getLineAndCharacterOfPosition(n.getStart()).line + 1);
    }
    ts.forEachChild(n, (c) => walk(c, insideFn || entersFunction(c)));
  };

  for (const st of sf.statements) walk(st, entersFunction(st));
  return found;
}

const COMPONENT_FILES = [SECTION, PARTS, PAGE];

test('no hook is called at module scope (invalid hook call)', () => {
  for (const file of COMPONENT_FILES) {
    const lines = moduleLevelHookLines(file);
    assert.deepEqual(
      lines, [],
      `${path.relative(ROOT, file)} calls a hook outside a component at line(s) ${lines.join(', ')}`,
    );
  }
});

test('the refresh counter state is declared inside the component', () => {
  // The specific regression: a chunked edit stranded this at the file's end.
  const sf = ts.createSourceFile(
    SECTION, fs.readFileSync(SECTION, 'utf8'), ts.ScriptTarget.ES2020, true, ts.ScriptKind.TSX,
  );
  let inComponent = false;
  let tickDepth = null;
  for (const st of sf.statements) {
    if (ts.isFunctionDeclaration(st) && st.name && st.name.text === 'AnalyticsSection') {
      inComponent = true;
      const visit = (n) => {
        if (ts.isVariableDeclaration(n) && n.name.getText() === '[tick, setTick]') {
          const { line } = ts.createSourceFile(
            SECTION, fs.readFileSync(SECTION, 'utf8'), ts.ScriptTarget.ES2020, true,
          ).getLineAndCharacterOfPosition(n.getStart());
          tickDepth = { line: line + 1, insideFunction: true };
          return;
        }
        if (!tickDepth) ts.forEachChild(n, visit);
      };
      visit(st);
      break;
    }
  }
  assert.ok(inComponent, 'AnalyticsSection must be declared');
  assert.ok(tickDepth, 'the [tick, setTick] state must live inside AnalyticsSection');
});

test('every component file parses as valid TSX', () => {
  for (const file of COMPONENT_FILES) {
    const sf = ts.createSourceFile(
      file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.ES2020, true, ts.ScriptKind.TSX,
    );
    const diags = sf.parseDiagnostics || [];
    assert.deepEqual(
      diags.map((d) => d.messageText), [],
      `${path.relative(ROOT, file)} has parse errors`,
    );
  }
});

/* ══════════════════════════════════════════════════════════════════════ */
/* Real render smoke test                                                */
/* ══════════════════════════════════════════════════════════════════════ */

/**
 * Server-render the real components with the real React.
 *
 * The AST guard above proves no hook is at module scope, but this actually
 * EXECUTES the component: React's dispatcher is null outside a render, so a
 * misplaced hook fails here with "Cannot read properties of null (reading
 * 'useState')" — the Node-side equivalent of the browser's "Invalid hook call".
 * No new dependency: `react-dom/server` already ships with React.
 *
 * `next/navigation` and `next/link` are stubbed because the Next runtime is not
 * mounted; everything else (React, the component, the analytics lib) is real.
 */
function renderComponents() {
  const Module = require('node:module');
  const React = require('react');
  const { renderToString } = require('react-dom/server');

  // 1) Stub next/* before anything is required.
  const realLoad = Module._load;
  Module._load = function (request, parent, isMain) {
    if (request === 'next/navigation') {
      return {
        useSearchParams: () => new URLSearchParams('period=last30'),
        useRouter: () => ({ push() {}, replace() {} }),
        usePathname: () => '/dashboard',
      };
    }
    if (request === 'next/link') {
      return {
        __esModule: true,
        default: (p) => React.createElement('a', { href: p.href }, p.children),
      };
    }
    return realLoad.call(this, request, parent, isMain);
  };

  // 2) Resolve the '@/...' alias the way Next does.
  const origResolve = Module._resolveFilename;
  Module._resolveFilename = function (request, ...rest) {
    if (request.startsWith('@/')) {
      return origResolve.call(this, path.join(ROOT, 'src', request.slice(2)), ...rest);
    }
    return origResolve.call(this, request, ...rest);
  };

  // 3) Transpile TS/TSX on require, mirroring tests/productFilters.test.cjs.
  require.extensions['.tsx'] = (mod, filename) => {
    const { outputText } = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2020,
        jsx: ts.JsxEmit.ReactJSX,
        esModuleInterop: true,
      },
      fileName: filename,
    });
    mod._compile(outputText, filename);
  };

  try {
    const AnalyticsSection = require(SECTION).default;
    const InfoPage = require(INFO_PAGE).default;
    const AnalyticsPage = require(ANALYTICS_PAGE).default;
    return {
      section: renderToString(React.createElement(AnalyticsSection)),
      info: renderToString(React.createElement(InfoPage)),
      analytics: renderToString(React.createElement(AnalyticsPage)),
    };
  } finally {
    Module._load = realLoad;
    Module._resolveFilename = origResolve;
  }
}

test('AnalyticsSection renders without an invalid hook call', () => {
  const { section } = renderComponents();
  assert.ok(section.length > 0, 'the section must render some markup');
});

test('the rendered dashboard contains every analytics section', () => {
  const { section } = renderComponents();
  for (const heading of [
    'Оновити статистику',
    'Виручка',
    'Замовлення',
    'Продано одиниць',
    'Середній чек',
    'Продажі в часі',
    'Продажі за каналами',
    'Джерела трафіку сайту',
    'Топ товарів за кількістю',
    'Топ товарів за виручкою',
    'Аналітика товарів',
  ]) {
    assert.ok(section.includes(heading), `rendered output is missing "${heading}"`);
  }
});

test('the information subpage renders the OLD dashboard only', () => {
  const { info } = renderComponents();
  assert.ok(info.includes('Панель керування'), 'the section title must render');
  assert.ok(info.includes('Інформація'), 'the sub-nav must render');
  assert.ok(info.includes('Статистика'), 'both sub-nav children must render');
  // On the first server render the /dashboard/stats request has not resolved,
  // so the page legitimately shows its loading state. The old content itself is
  // asserted from source above; here we assert the page is the INFO one.
  assert.ok(
    info.includes('Завантаження статистики') || info.includes('Останні імпорти'),
    'the info page shows its own loading state, not an analytics panel',
  );
  // Analytics must NOT leak onto this page.
  for (const leak of ['Оновити статистику', 'Аналітика товарів', 'Продажі в часі']) {
    assert.ok(!info.includes(leak), `the information page must not show "${leak}"`);
  }
});

test('the statistics subpage renders the analytics only', () => {
  const { analytics } = renderComponents();
  for (const fragment of [
    'Оновити статистику',
    'Продажі в часі',
    'Продажі за каналами',
    'Джерела трафіку сайту',
    'Аналітика товарів',
  ]) {
    assert.ok(analytics.includes(fragment), `the statistics page is missing "${fragment}"`);
  }
  // The old dashboard must NOT leak onto this page.
  assert.ok(!analytics.includes('Останні імпорти'),
    'the statistics page must not show the old recent-imports table');
  assert.ok(!analytics.includes('Останні замовлення'),
    'the statistics page must not show the old recent-orders table');
});

/* ══════════════════════════════════════════════════════════════════════ */
/* «Оновити статистику» drives the marketplace order sync              */
/* ══════════════════════════════════════════════════════════════════════ */

const statusItem = (channel, run_id, status, extra = {}) => ({
  channel,
  channel_name: channel,
  run_id,
  status,
  active: status === 'QUEUED' || status === 'RUNNING',
  created_count: 0,
  updated_count: 0,
  skipped_count: 0,
  failed_count: 0,
  current_operation: null,
  started_at: null,
  finished_at: null,
  ...extra,
});

const statusOf = (items, active) => ({
  items, active, latest: null, terminal_statuses: ['FAILED', 'PARTIAL', 'SUCCEEDED'],
});

const startBody = () => sectionSrc.slice(
  sectionSrc.indexOf('const start = useCallback('),
  sectionSrc.indexOf('const running ='),
);
const finishBody = () => sectionSrc.slice(
  sectionSrc.indexOf('const finish = useCallback('),
  sectionSrc.indexOf('const poll = useCallback('),
);
const pollBody = () => sectionSrc.slice(
  sectionSrc.indexOf('const poll = useCallback('),
  sectionSrc.indexOf('const start = useCallback('),
);

test('the sync routes are the existing admin order-sync namespace', () => {
  assert.equal(A.SYNC_START_PATH, '/orders/sync');
  assert.equal(A.SYNC_STATUS_PATH, '/orders/sync/status');
  // No leading /admin: next.config.js adds it.
  assert.ok(!A.SYNC_START_PATH.startsWith('/admin'));
});

test('only the two marketplaces are ever synced', () => {
  assert.deepEqual(A.SYNC_CHANNELS, ['prom', 'rozetka']);
  assert.ok(!A.SYNC_CHANNELS.includes('website'),
    'website orders must never go through the marketplace sync');
});

test('the refresh button POSTs to the sync endpoint with both channels', () => {
  // The client is called as a promise chain (`api` then `.post<...>(...)`),
  // so the match must tolerate a newline between the two.
  const call = sectionSrc.match(
    /api\s*\.post<SyncStartResponse>\(\s*([^,]+?),\s*([^)]+?)\s*\)/,
  );
  assert.ok(call, 'the refresh button must POST to the sync endpoint');
  assert.ok(call[1].includes('SYNC_START_PATH'), 'the POST must target SYNC_START_PATH');
  assert.ok(call[2].includes('SYNC_CHANNELS'), 'the POST body must name both channels');
});

test('the analytics API is never written to', () => {
  // The button orchestrates; the analytics endpoints stay strictly read-only.
  const posts = [...sectionSrc.matchAll(/api\s*\.post(?:<[^>]*>)?\(\s*([^,\n)]+)/g)]
    .map((m) => m[1].trim());
  for (const p of posts) {
    assert.ok(!p.startsWith('/analytics'),
      `${p} must not be written to — the analytics API is read-only`);
  }
});

test('the button polls the status endpoint until a terminal state', () => {
  assert.ok(sectionSrc.includes('SYNC_STATUS_PATH'), 'polling must read the sync status');
  assert.ok(sectionSrc.includes('SYNC_POLL_INTERVAL_MS'), 'polling must be throttled');
  assert.ok(sectionSrc.includes('setTimeout'), 'polling must be scheduled');
  assert.ok(sectionSrc.includes('clearTimeout'), 'the poll timer must be cleared on unmount');
  assert.ok(sectionSrc.includes('stopPolling'));
});

test('polling is bounded so it cannot spin forever', () => {
  assert.ok(A.SYNC_POLL_TIMEOUT_MS > 0);
  assert.ok(sectionSrc.includes('SYNC_POLL_TIMEOUT_MS'),
    'a stuck sync must time out rather than poll indefinitely');
});

test('analytics are refetched only after the sync reaches a terminal state', () => {
  assert.ok(finishBody().includes('onSynced()'), 'finishing the sync must reload analytics');
  assert.ok(!pollBody().includes('onSynced()'),
    'analytics must not be reloaded on every poll tick');
});

test('a running sync disables the button and shows progress', () => {
  assert.ok(/disabled=\{running\}/.test(sectionSrc), 'the button must be disabled while running');
  assert.ok(/const running = state === 'starting' \|\| state === 'polling'/.test(sectionSrc));
  assert.ok(sectionSrc.includes('Синхронізація...'), 'a running state must be visible');
  assert.ok(sectionSrc.includes('Оновити статистику'), 'the idle label must stay «Оновити статистику»');
});

test('duplicate clicks cannot start a duplicate sync', () => {
  assert.ok(
    /if \(state === 'starting' \|\| state === 'polling'\) return;/.test(startBody()),
    'the handler must bail out while a sync is already in flight',
  );
});

test('the busy 409 attaches to the running sync instead of starting another', () => {
  assert.ok(sectionSrc.includes('isBusyError'), 'a 409 must be detected');
  assert.ok(A.isBusyError(new Error('Синхронізація вже виконується')));
  assert.ok(A.isBusyError(new Error('СИНХРОНІЗАЦІЯ ВЖЕ ВИКОНУЄТЬСЯ')),
    'the busy match must be case-insensitive');
  assert.ok(!A.isBusyError(new Error('Щось інше')));
  assert.ok(startBody().includes('poll([])'),
    'on 409 the UI must poll the existing run, not POST again');
});

test('sync state reduction distinguishes every required run state', () => {
  const ids = [1, 2];
  const both = (s, active) =>
    statusOf([statusItem('prom', 1, s), statusItem('rozetka', 2, s)], active);

  assert.equal(A.reduceSyncState(both('QUEUED', true), ids), 'polling');
  assert.equal(A.reduceSyncState(both('RUNNING', true), ids), 'polling');
  assert.equal(A.reduceSyncState(both('SUCCEEDED', false), ids), 'succeeded');
  assert.equal(
    A.reduceSyncState(statusOf([statusItem('prom', 1, 'SUCCEEDED'),
                               statusItem('rozetka', 2, 'FAILED')], false), ids),
    'failed',
  );
  assert.equal(
    A.reduceSyncState(statusOf([statusItem('prom', 1, 'SUCCEEDED'),
                               statusItem('rozetka', 2, 'PARTIAL')], false), ids),
    'partial',
  );
  assert.equal(
    A.reduceSyncState(statusOf([statusItem('prom', null, null),
                               statusItem('rozetka', null, null)], false), ids),
    'idle',
  );
});

test('only the runs this click started are judged', () => {
  // An older finished run must not mask the one currently being polled.
  const status = statusOf([
    statusItem('prom', 99, 'SUCCEEDED'),
    statusItem('rozetka', 100, 'RUNNING'),
  ], true);
  assert.equal(A.reduceSyncState(status, [100]), 'polling');
});

test('a failed run is surfaced with the failing channel named', () => {
  const status = statusOf([
    statusItem('prom', 1, 'SUCCEEDED', { created_count: 4, updated_count: 2 }),
    statusItem('rozetka', 2, 'FAILED'),
  ], false);
  assert.equal(A.reduceSyncState(status, [1, 2]), 'failed');
  const msg = A.describeSyncOutcome(status, 'failed', [1, 2]);
  assert.ok(msg.includes('rozetka'), msg);
  assert.ok(msg.includes('не вдалася'), msg);
});

test('a partial run is reported as partial, not as a clean success', () => {
  const status = statusOf([
    statusItem('prom', 1, 'PARTIAL'),
    statusItem('rozetka', 2, 'SUCCEEDED'),
  ], false);
  assert.equal(A.reduceSyncState(status, [1, 2]), 'partial');
  assert.ok(A.describeSyncOutcome(status, 'partial', [1, 2]).includes('частково'));
});

test('a successful run reports the imported counters', () => {
  const status = statusOf([
    statusItem('prom', 1, 'SUCCEEDED', { created_count: 3, updated_count: 5 }),
    statusItem('rozetka', 2, 'SUCCEEDED', { created_count: 1, updated_count: 0 }),
  ], false);
  assert.equal(A.reduceSyncState(status, [1, 2]), 'succeeded');
  const msg = A.describeSyncOutcome(status, 'succeeded', [1, 2]);
  assert.ok(msg.includes('4'), msg);   // 3 + 1 created
  assert.ok(msg.includes('5'), msg);   // 5 + 0 updated
});

test('historical backfill is a SEPARATE action from «Оновити статистику»', () => {
  // Backfill is now in scope, but it must stay a distinct operation: the
  // normal refresh must never kick off a historical pull.
  const section = fs.readFileSync(SECTION, 'utf8');
  assert.ok(!/BACKFILL_START_PATH|orders\/backfill/.test(section),
    'the «Оновити статистику» button must not call the backfill endpoint');
  assert.ok(section.includes('SYNC_START_PATH'),
    'the refresh button must use the normal sync endpoint');
  // The backfill lives in its own panel, mounted on the statistics page.
  const analyticsPage = fs.readFileSync(ANALYTICS_PAGE, 'utf8');
  assert.ok(analyticsPage.includes('<BackfillPanel'),
    'the backfill panel belongs on the statistics subpage');
  assert.ok(!infoPageSrc.includes('BackfillPanel'),
    'the backfill panel must not appear on the information subpage');
});


/* ══════════════════════════════════════════════════════════════════════ */
/* Sales chart: three channel lines from the API series                 */
/* ══════════════════════════════════════════════════════════════════════ */

const CHART = path.join(ROOT, 'src', 'components', 'analytics', 'parts.tsx');
const chartSrc = fs.readFileSync(CHART, 'utf8');

const seriesPoint = (over = {}) => ({
  date: '2026-09-01', orders: 0, units: 0, revenue: 0,
  website: 0, rozetka: 0, prom: 0, ...over,
});

test('the chart draws exactly the three sales channels', () => {
  assert.deepEqual([...A.SALES_CHANNEL_KEYS], ['website', 'rozetka', 'prom']);
  assert.equal(A.SALES_CHANNEL_LABELS.website, 'Сайт');
  assert.equal(A.SALES_CHANNEL_LABELS.rozetka, 'Rozetka');
  assert.equal(A.SALES_CHANNEL_LABELS.prom, 'Prom.ua');
});

test('a missing channel key reads 0, never undefined/NaN', () => {
  // Sparse responses must not produce gaps in a line.
  const point = seriesPoint({ rozetka: 3 });
  delete point.prom;
  delete point.website;
  assert.equal(A.salesSeriesValue(point, 'prom'), 0);
  assert.equal(A.salesSeriesValue(point, 'website'), 0);
  assert.equal(A.salesSeriesValue(point, 'rozetka'), 3);
});

test('the shared Y scale spans all three channels', () => {
  const points = [
    seriesPoint({ website: 2, rozetka: 7 }),
    seriesPoint({ website: 1, prom: 5 }),
  ];
  assert.equal(A.salesSeriesMax(points), 7, 'must use the max across ALL channels');
  assert.equal(A.salesSeriesMax([seriesPoint()]), 0);
});

test('the chart reads channel counts, never units or revenue', () => {
  // The whole point of the series is ORDERS; an order with zero items counts.
  const p = seriesPoint({ rozetka: 1, units: 0, revenue: 0, orders: 1 });
  assert.equal(A.salesSeriesValue(p, 'rozetka'), 1);
  assert.equal(A.salesSeriesMax([p]), 1);
  assert.equal(A.salesSeriesMax([seriesPoint({ units: 999, revenue: 999 })]), 0,
    'units/revenue must not influence the sales-count axis');
});

test('the chart renders one polyline per channel plus a legend', () => {
  assert.ok(chartSrc.includes('SALES_CHANNEL_KEYS.map((key) => {'),
    'one path per channel');
  assert.ok(chartSrc.includes('<ul className="flex flex-wrap items-center gap-x-4'), 'legend');
  for (const label of ['Сайт', 'Rozetka', 'Prom.ua']) {
    assert.ok(chartSrc.includes('SALES_CHANNEL_LABELS'), 'legend is driven by the labels');
  }
});

test('channels are distinguishable without colour alone', () => {
  // Each channel has its own dash pattern; colour is never the only cue.
  const styles = chartSrc.slice(
    chartSrc.indexOf('const CHANNEL_STYLES'),
    chartSrc.indexOf('// Geometry'),
  );
  for (const key of ['website', 'rozetka', 'prom']) {
    assert.ok(styles.includes(`${key}:`), `missing style for ${key}`);
  }
  const dashes = styles.match(/dash: '[^']*'/g) || [];
  assert.equal(dashes.length, 3, 'each channel needs its own dash pattern');
  assert.notEqual(dashes[0], dashes[1]);
  assert.notEqual(dashes[1], dashes[2]);
});

test('every bucket is plotted, including channels at zero', () => {
  // The polyline is built from `points` for EVERY channel with no filtering,
  // so a zero-valued channel still gets a point rather than being skipped.
  assert.ok(chartSrc.includes('.map((p, i) => `${i === 0 ? \'M\' : \'L\'}'),
    'a point per bucket per channel');
  assert.ok(chartSrc.includes('salesSeriesValue(p, key)'), 'value read per point');
  // Slice from the channel map to the start of the hover-target block, matching
  // on the JSX that follows rather than a comment (which is echoed earlier).
  const polyStart = chartSrc.indexOf('const d = points');
  const polyEnd = chartSrc.indexOf('{points.map((p, i) => (', polyStart);
  const polyline = chartSrc.slice(polyStart, polyEnd);
  assert.ok(!polyline.includes('.filter('), 'no bucket may be filtered out of a line');
  assert.ok(/const d = points\s*\.map/.test(polyline),
    'the line is built from every point, with no gap for a zero channel');
});

test('the chart keeps a zero baseline and no smoothing', () => {
  assert.ok(/Math\.max\(1, dataMax\)/.test(chartSrc),
    'a zero/all-empty series must not divide by zero');
  const chartCode = chartSrc.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '');
  assert.ok(!/smooth|curve|bezier|monotone/i.test(chartCode), 'no smoothing');
  assert.ok(chartSrc.includes("'M'") && chartSrc.includes("'L'"), 'straight segments only');
});

test('the chart is responsive, labelled and has a text fallback', () => {
  assert.ok(chartSrc.includes('viewBox=') && chartSrc.includes('w-full h-auto'),
    'responsive SVG');
  assert.ok(chartSrc.includes('role="img"'), 'accessible name for the chart');
  assert.ok(chartSrc.includes('<table className="sr-only">'), 'screen-reader data table');
  assert.ok(chartSrc.includes('role="status"'), 'hover detail is announced');
});

test('the period selector still drives the bucketing, with no frontend re-bucketing', () => {
  // The chart receives the API's own buckets; it must not build its own.
  const section = fs.readFileSync(SECTION, 'utf8');
  assert.ok(section.includes('<SalesChart points={series.items} grouping={group} />'),
    'the chart is fed the API buckets directly');
  assert.ok(chartSrc.indexOf('date_trunc') === -1, 'no SQL-style bucketing in the chart');
  assert.ok(chartSrc.indexOf('dateFrom') === -1, 'no independent date range logic');
});


/* ══════════════════════════════════════════════════════════════════════ */
/* Y-axis ticks — regression: duplicate React keys (console error)        */
/* ══════════════════════════════════════════════════════════════════════ */

const TS = require('typescript');

/** Pull the real `yAxis` out of the component source and run it. */
function loadYAxis() {
  const src = fs.readFileSync(CHART, 'utf8');
  const start = src.indexOf('function yAxis(');
  assert.ok(start !== -1, 'yAxis helper must exist');
  const fnSrc = src.slice(start, src.indexOf('\n}\n', start) + 2);
  const code = TS.transpileModule(fnSrc + '\nexports.yAxis = yAxis;', {
    compilerOptions: { module: TS.ModuleKind.CommonJS, target: TS.ScriptTarget.ES2020 },
  }).outputText;
  const mod = { exports: {} };
  new Function('exports', code)(mod.exports);
  return mod.exports.yAxis;
}

test('Y-axis tick values are always unique (React keys must be unique)', () => {
  const yAxis = loadYAxis();
  // A fixed 0/25/50/75/100% split collapses to duplicates once `max` is
  // small: max=1 -> [0,0,1,1,1], which produced "two children with the same
  // key" at runtime and stacked gridlines on top of each other.
  assert.deepEqual(yAxis(1).ticks, [0, 1]);
  for (let max = 0; max <= 300; max++) {
    const { ticks } = yAxis(max);
    assert.equal(new Set(ticks).size, ticks.length,
      `duplicate tick at max=${max}: ${ticks}`);
  }
});

test('Y-axis ticks are whole numbers, zero-based, increasing and cover the data', () => {
  const yAxis = loadYAxis();
  for (let max = 0; max <= 300; max++) {
    const { ticks, max: top } = yAxis(max);
    assert.equal(ticks[0], 0, `axis must start at 0 (max=${max})`);
    for (let i = 1; i < ticks.length; i++) {
      assert.ok(ticks[i] > ticks[i - 1], `ticks must increase at max=${max}`);
      assert.ok(Number.isInteger(ticks[i]), `tick must be a whole order count at max=${max}`);
    }
    assert.ok(top >= Math.max(1, max),
      `the top tick must cover the data at max=${max}, got ${top}`);
  }
});

test('the zero-max axis still renders without dividing by zero', () => {
  const yAxis = loadYAxis();
  // All three channels at zero is a real state (e.g. a quiet month, or Prom
  // before any orders are imported). The axis must not collapse to 0/0.
  assert.equal(yAxis(0).max, 1);
  assert.equal(A.salesSeriesMax([seriesPoint()]), 0);
});

test('the chart no longer derives ticks from a fractional split', () => {
  // Guards against reintroducing the duplicate-key bug.
  assert.ok(!chartSrc.includes('[0, 0.25, 0.5, 0.75, 1]'),
    'fractional tick split must not return duplicated rounded values');
  assert.ok(chartSrc.includes('const { ticks: yTicks, max } = yAxis('),
    'ticks must come from the deduplicating helper');
});
