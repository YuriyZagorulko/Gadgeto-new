const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

/**
 * Semantic import/export job status in the admin UI.
 *
 * THE BUG THIS PINS DOWN
 * ----------------------
 * `POST /imports/run-all` creates one import_jobs row per supplier up-front and
 * runs them one at a time, and the Celery worker is `--concurrency=1`. A job
 * therefore waits in QUEUED with started_at / heartbeat_at / last_activity_at
 * all NULL. The backend reconciler used to fall back to `updated_at` for rows
 * without a heartbeat, so after 10 minutes of *waiting* job #176 (YUGCONTRACT)
 * was rewritten to STALE and the UI showed «Зависло».
 *
 * Contract:
 *   queued   -> «Очікує черги»  (never «Зависло»)
 *   running  -> «Виконується»
 *   stale    -> «Зависло»       (only reached by a job that STARTED)
 *   succeeded-> «Завершено», failed -> «Помилка», cancelled -> «Скасовано»
 *
 * Dependency-free convention (node --test + installed typescript compiler);
 * the admin has no React testing library.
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

const { IMPORT_STATUS_LABELS, importStatusTone } = require('../src/lib/format.ts');

const read = (...p) => fs.readFileSync(path.join(ROOT, ...p), 'utf8');

test('every required job state has its Ukrainian label', () => {
  assert.equal(IMPORT_STATUS_LABELS.queued, 'Очікує черги');
  assert.equal(IMPORT_STATUS_LABELS.running, 'Виконується');
  assert.equal(IMPORT_STATUS_LABELS.succeeded, 'Завершено');
  assert.equal(IMPORT_STATUS_LABELS.failed, 'Помилка');
  assert.equal(IMPORT_STATUS_LABELS.cancelled, 'Скасовано');
  assert.equal(IMPORT_STATUS_LABELS.stale, 'Зависло');
});

test('queued, running and stuck are visually distinct badges', () => {
  const queued = importStatusTone('queued');
  const running = importStatusTone('running');
  const stuck = importStatusTone('stale');
  assert.notEqual(queued, running, 'waiting must not look like working');
  assert.notEqual(queued, stuck, 'waiting must not look like stuck');
  assert.notEqual(running, stuck);
});

test('the stale reconciler can no longer match a queued job', () => {
  const src = read('..', 'backend', 'app', 'imports', 'job_health.py');
  // Only jobs the worker took may go stale, and only once they started.
  assert.ok(src.includes("(status = 'RUNNING' AND started_at IS NOT NULL AND ("),
    '_stale_where() must require RUNNING + a non-null started_at');
  assert.ok(!src.includes("status IN ('QUEUED','RUNNING')"),
    'QUEUED rows must never be rewritten to STALE');
});

test('a queued job never gets a heartbeat, which is why age is not a signal', () => {
  // refresh_heartbeat only touches RUNNING rows and both writers set
  // status/started_at/heartbeat in a single UPDATE, so `no heartbeat` on a
  // QUEUED row means "not started yet", not "hung".
  const src = read('..', 'backend', 'app', 'imports', 'job_health.py');
  assert.ok(src.includes("WHERE id=%s AND status='RUNNING'"));
  const svc = read('..', 'backend', 'app', 'imports', 'importer_service.py');
  assert.ok(svc.includes("status='RUNNING', started_at=COALESCE(started_at, NOW())"));
});

test('the import history page explains a waiting job instead of hiding it', () => {
  const src = read('src', 'app', 'imports', 'history', 'page.tsx');
  assert.ok(src.includes("ns === 'queued'"), 'no dedicated queued block');
  assert.ok(src.includes('Очікує виконання'));
  // No heartbeat/activity yet must not be rendered as "no activity for ages".
  assert.ok(src.includes('Остання активність: Очікує запуску'));
  // A queued job must not pretend to have progress.
  assert.ok(src.includes("isActive && ns !== 'queued' && prog.kind === 'price'"));
});

test('the detail modal does not show a price bar for a queued job', () => {
  const src = read('src', 'app', 'imports', 'history', 'page.tsx');
  const queuedDetail = src.split('function JobDetailView')[1] || '';
  assert.ok(queuedDetail.includes("isActive && ns === 'queued'"));
  assert.ok(queuedDetail.includes('Очікує виконання'));
  assert.ok(queuedDetail.includes("ns === 'queued' ? 'Очікує запуску'"));
});

test('channel export history uses the same queued wording', () => {
  const pages = [
    ['src', 'app', 'export', 'rozetka', 'history', 'page.tsx'],
    ['src', 'app', 'export', 'prom', 'history', 'page.tsx'],
    ['src', 'app', 'export', 'rozetka', 'history', '[runId]', 'page.tsx'],
    ['src', 'app', 'export', 'prom', 'history', '[runId]', 'page.tsx'],
    ['src', 'app', 'export', 'google', 'history', 'page.tsx'],
    ['src', 'app', 'export', 'rozetka', 'taxonomy', 'page.tsx'],
    ['src', 'app', 'export', 'rozetka', 'taxonomy', 'runs', '[runId]', 'page.tsx'],
    ['src', 'app', 'export', 'prom', 'taxonomy', 'page.tsx'],
    ['src', 'app', 'export', 'prom', 'taxonomy', 'runs', '[runId]', 'page.tsx'],
  ];
  for (const p of pages) {
    const src = read(...p);
    assert.ok(src.includes("'Очікує черги'"), `${p.join('/')} must say Очікує черги`);
    assert.ok(!src.includes("'У черзі'"), `${p.join('/')} still has the old wording`);
  }
});
