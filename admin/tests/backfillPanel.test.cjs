const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

/**
 * Historical order backfill UI tests.
 *
 * Follows the project's dependency-free convention (node --test + the
 * installed typescript compiler). Pure helpers are unit-tested directly;
 * component behaviour is asserted by static inspection, because the admin has
 * no React testing library.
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

const TODAY = new Date(2026, 8, 30); // 2026-09-30 local

const statusItem = (channel, run_id, status, extra = {}) => ({
  channel,
  channel_name: channel,
  run_id,
  status,
  active: status === 'QUEUED' || status === 'RUNNING',
  date_from: '2026-08-01',
  date_to: '2026-09-30',
  processed: 0,
  total: null,
  created: 0,
  updated: 0,
  skipped: 0,
  errors: 0,
  items: 0,
  unmapped_items: 0,
  orders_without_items: 0,
  current_operation: null,
  started_at: null,
  finished_at: null,
  ...extra,
});

const statusOf = (items, active) => ({ items, active, max_days: 365 });

/* ── Date range ─────────────────────────────────────────────────────────── */

test('the default range is the last 30 days ending today', () => {
  const r = A.defaultBackfillRange(TODAY);
  assert.equal(r.to, '2026-09-30');
  assert.equal(r.from, '2026-09-01');
  assert.equal(A.rangeLengthDays(r), 30);
});

test('a valid range passes validation', () => {
  const v = A.validateBackfillRange('2026-01-01', '2026-03-31', ['prom']);
  assert.deepEqual(v, { ok: true });
});

test('missing dates are rejected', () => {
  assert.equal(A.validateBackfillRange('', '2026-03-31', ['prom']).ok, false);
  assert.equal(A.validateBackfillRange('2026-01-01', '', ['prom']).ok, false);
});

test('from after to is rejected', () => {
  const v = A.validateBackfillRange('2026-05-01', '2026-01-01', ['prom']);
  assert.equal(v.ok, false);
  assert.ok(v.error.includes('пізнішою'));
});

test('an unparseable date is rejected', () => {
  assert.equal(A.validateBackfillRange('nope', '2026-01-01', ['prom']).ok, false);
});

test('the range is capped at the backend maximum', () => {
  const ok = A.validateBackfillRange('2025-01-01', '2025-12-31', ['prom']); // 365
  assert.deepEqual(ok, { ok: true });
  const tooLong = A.validateBackfillRange('2024-01-01', '2025-12-31', ['prom']); // 731
  assert.equal(tooLong.ok, false);
  assert.ok(tooLong.error.includes('365'));
});

test('a single-day range is valid (inclusive bounds)', () => {
  assert.deepEqual(
    A.validateBackfillRange('2026-05-05', '2026-05-05', ['prom']), { ok: true });
});

test('an empty channel selection is rejected', () => {
  const v = A.validateBackfillRange('2026-01-01', '2026-01-02', []);
  assert.equal(v.ok, false);
});

test('only the two marketplaces are offered', () => {
  assert.deepEqual(A.BACKFILL_CHANNELS, ['prom', 'rozetka']);
  assert.ok(!A.BACKFILL_CHANNELS.includes('website'),
    'website must never be backfillable');
});

/* ── Status reduction ───────────────────────────────────────────────────── */

test('an active run reduces to polling', () => {
  const s = statusOf([statusItem('prom', 1, 'RUNNING')], true);
  assert.equal(A.reduceBackfillState(s), 'polling');
});

test('no run at all reduces to idle', () => {
  const s = statusOf([statusItem('prom', null, null), statusItem('rozetka', null, null)], false);
  assert.equal(A.reduceBackfillState(s), 'idle');
});

test('all channels succeeded -> succeeded', () => {
  const s = statusOf([statusItem('prom', 1, 'SUCCEEDED'),
                      statusItem('rozetka', 2, 'SUCCEEDED')], false);
  assert.equal(A.reduceBackfillState(s), 'succeeded');
});

test('one channel PARTIAL -> partial, never a clean success', () => {
  const s = statusOf([statusItem('prom', 1, 'SUCCEEDED'),
                      statusItem('rozetka', 2, 'PARTIAL')], false);
  assert.equal(A.reduceBackfillState(s), 'partial');
});

test('one channel FAILED -> failed', () => {
  const s = statusOf([statusItem('prom', 1, 'SUCCEEDED'),
                      statusItem('rozetka', 2, 'FAILED')], false);
  assert.equal(A.reduceBackfillState(s), 'failed');
});

/* ── Progress percentage ────────────────────────────────────────────────── */

test('no percentage is invented when the marketplace gave no total', () => {
  assert.equal(A.backfillPercent(statusItem('prom', 1, 'RUNNING', { processed: 500, total: null })), null);
  assert.equal(A.backfillPercent(statusItem('prom', 1, 'RUNNING', { processed: 500, total: 0 })), null);
});

test('a real total yields a capped percentage', () => {
  assert.equal(A.backfillPercent(statusItem('prom', 1, 'RUNNING', { processed: 82, total: 100 })), 82);
  assert.equal(A.backfillPercent(statusItem('prom', 1, 'RUNNING', { processed: 150, total: 100 })), 100);
});

/* ── Outcome copy ───────────────────────────────────────────────────────── */

test('a successful import reports created and updated counts', () => {
  const s = statusOf([statusItem('prom', 1, 'SUCCEEDED', { created: 215, updated: 605 }),
                      statusItem('rozetka', 2, 'SUCCEEDED', { created: 120, updated: 390 })], false);
  const msg = A.describeBackfillOutcome(s, 'succeeded');
  assert.ok(msg.includes('335'), msg);   // 215 + 120
  assert.ok(msg.includes('995'), msg);   // 605 + 390
});

test('a partial import says so and reports the error count', () => {
  const s = statusOf([statusItem('prom', 1, 'PARTIAL', { errors: 4 })], false);
  const msg = A.describeBackfillOutcome(s, 'partial');
  assert.ok(msg.includes('частково'), msg);
  assert.ok(msg.includes('4'), msg);
});

/* ── Endpoints ──────────────────────────────────────────────────────────── */

test('the backfill endpoints are namespaced away from the normal sync', () => {
  assert.equal(A.BACKFILL_START_PATH, '/orders/backfill');
  assert.equal(A.BACKFILL_STATUS_PATH, '/orders/backfill/status');
  // No leading /admin: next.config.js supplies it.
  assert.ok(!A.BACKFILL_START_PATH.startsWith('/admin'));
  assert.notEqual(A.BACKFILL_START_PATH, A.SYNC_START_PATH);
});

test('the client maximum matches the backend constant', () => {
  assert.equal(A.BACKFILL_MAX_DAYS, 365);
});

/* ── Component behaviour (static) ───────────────────────────────────────── */

const PANEL = path.join(ROOT, 'src', 'components', 'analytics', 'BackfillPanel.tsx');
const panelSrc = fs.readFileSync(PANEL, 'utf8');
const sectionSrc = fs.readFileSync(
  path.join(ROOT, 'src', 'components', 'analytics', 'AnalyticsSection.tsx'), 'utf8');

test('the panel renders date inputs, channel checkboxes and a start button', () => {
  assert.ok(panelSrc.includes('type="date"'), 'needs date inputs');
  assert.ok(panelSrc.includes('Від'));
  assert.ok(panelSrc.includes('До'));
  assert.ok(panelSrc.includes('type="checkbox"'), 'needs channel checkboxes');
  assert.ok(panelSrc.includes('Запустити історичний імпорт'));
});

test('the backfill is never started automatically', () => {
  // An explicit user action only: no auto-start on mount or on filter change.
  const mountBlock = panelSrc.slice(
    panelSrc.indexOf('// Recover state on mount'),
    panelSrc.indexOf('const poll = useCallback('),
  );
  assert.ok(!/BACKFILL_START_PATH/.test(mountBlock),
    'the mount effect must only READ status, never start an import');
});

test('the start payload sends only the range and the channels', () => {
  const call = panelSrc.match(
    /\.post<BackfillStartResponse>\(\s*BACKFILL_START_PATH,\s*(\{[^}]*\})/);
  assert.ok(call, 'the panel must POST to the backfill endpoint');
  const body = call[1];
  assert.ok(body.includes('from') && body.includes('to') && body.includes('channels'));
  // Credentials must never be part of a browser request.
  assert.ok(!/token|password|secret|authorization/i.test(body));
});

test('polling is throttled, bounded and cleared on unmount', () => {
  assert.ok(panelSrc.includes('BACKFILL_POLL_INTERVAL_MS'), 'polling must be throttled');
  assert.ok(panelSrc.includes('setTimeout'));
  assert.ok(panelSrc.includes('clearTimeout'), 'the timer must be cleared');
  assert.ok(panelSrc.includes('useEffect(() => stopPolling'),
    'the timer must be cleared on unmount');
});

test('polling stops on a terminal state and refreshes analytics once', () => {
  const pollBlock = panelSrc.slice(
    panelSrc.indexOf('const poll = useCallback('),
    panelSrc.indexOf('const start = useCallback('),
  );
  assert.ok(pollBlock.includes('onImported()'),
    'a terminal state must refresh the analytics');
  assert.ok(!/onImported\(\)/.test(pollBlock.replace(/onImported\(\);/, '')),
    'analytics must be refreshed only once, at the end');
  assert.ok(pollBlock.includes("next === 'succeeded' || next === 'partial'"),
    'only SUCCEEDED/PARTIAL refetch; FAILED must not pretend data is fresh');
});

test('a duplicate start click is prevented while running', () => {
  const startBlock = panelSrc.slice(
    panelSrc.indexOf('const start = useCallback('),
    panelSrc.indexOf('const running ='),
  );
  assert.ok(/if \(state === 'starting' \|\| state === 'polling'\) return;/.test(startBlock),
    'the handler must bail out while an import is in flight');
  assert.ok(/disabled=\{running\}/.test(panelSrc), 'the button must be disabled');
});

test('a 409 attaches to the running import instead of starting another', () => {
  assert.ok(panelSrc.includes('виконується'), 'a busy response must be detected');
  assert.ok(/setState\('busy'\)/.test(panelSrc));
  assert.ok(panelSrc.includes('poll([])'), 'it must poll the existing run, not re-POST');
});

test('progress is recovered from the backend on mount', () => {
  assert.ok(panelSrc.includes('BACKFILL_STATUS_PATH'),
    'the panel must read status from the backend');
  assert.ok(/Recover state on mount/.test(panelSrc),
    'a page refresh must re-read the run from the server');
});

test('the analytics section listens for the backfill completion event', () => {
  assert.ok(sectionSrc.includes('gadgeto:analytics-refetch'),
    'AnalyticsSection must listen for the backfill completion signal');
  assert.ok(sectionSrc.includes("addEventListener('gadgeto:analytics-refetch'"));
  assert.ok(sectionSrc.includes("removeEventListener('gadgeto:analytics-refetch'"),
    'the listener must be removed on unmount');
});

test('the panel exposes no credentials or customer data', () => {
  for (const w of ['api_key', 'apikey', 'password', 'authorization', 'PROM_TOKEN']) {
    assert.ok(!panelSrc.includes(w), `the panel must not contain ${w}`);
  }
});
