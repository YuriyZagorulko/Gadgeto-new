const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

/**
 * Stage-aware import progress in the admin UI.
 *
 * THE BUG THIS PINS DOWN
 * ---------------------
 * Jobs #170 and #171 both spent their entire multi-hour content phase showing
 *
 *     36 002 / 36 962      97%
 *
 * because the importer republished the PRICE counters as the content pass's
 * progress and the admin rendered `processed / total` unconditionally. The
 * import was in fact advancing page by page.
 *
 * `resolveImportProgress` is the single place that decides what the UI may
 * show. While `stage === 'content'` it must never surface the price
 * `processed / total` pair, and it must never invent a percentage (the content
 * pass has no denominator). Finished jobs must render no live progress.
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

const {
  resolveImportProgress,
  isFailedImport,
  stageLabel,
} = require('../src/lib/importProgress.ts');

/** The exact job-171 shape captured while the content pass was running. */
const contentJob = (over = {}) => ({
  id: 171,
  status: 'RUNNING',
  current_stage: 'content',
  current_item: 'сторінка 42: збігів 19763, записано 15135',
  percent: 97,
  total_count: 36962,
  processed_count: 36002,
  progress: {
    stage: 'content',
    total: 0,
    processed: 0,
    created: 0,
    updated: 0,
    skipped: 0,
    failed: 0,
    message: 'сторінка 42: збігів 19763, записано 15135',
    content: {
      page: 42,
      pages_fetched: 42,
      wares_matched: 19763,
      attributes_written: 15135,
      products_updated: 32267,
    },
    price: { total: 36962, processed: 36002, updated: 36002 },
  },
  ...over,
});

// ── Test 1: price progress ─────────────────────────────────────────────────

test('price stage shows processed / total and an honest percentage', () => {
  const p = resolveImportProgress({
    status: 'RUNNING',
    current_stage: 'products',
    processed_count: 100,
    total_count: 200,
  });
  assert.equal(p.kind, 'price');
  assert.equal(p.processed, 100);
  assert.equal(p.total, 200);
  assert.equal(p.percent, 50);
});

test('price stage with no total invents no percentage', () => {
  const p = resolveImportProgress({
    status: 'RUNNING', current_stage: 'downloading', processed_count: 0, total_count: 0,
  });
  assert.equal(p.kind, 'price');
  assert.equal(p.percent, null);
});

// ── Test 2: content must NOT use the price counters ────────────────────────

test('content stage never surfaces the price processed/total pair', () => {
  const p = resolveImportProgress(contentJob());
  assert.equal(p.kind, 'content');
  const s = JSON.stringify(p);
  assert.ok(!s.includes('36002'), `price processed leaked: ${s}`);
  assert.ok(!s.includes('36962'), `price total leaked: ${s}`);
  assert.ok(!s.includes('processed'), `price shape leaked: ${s}`);
  assert.ok(!s.includes('total'), `price shape leaked: ${s}`);
});

test('content stage exposes its own real counters', () => {
  const p = resolveImportProgress(contentJob());
  assert.equal(p.page, 42);
  assert.equal(p.pagesFetched, 42);
  assert.equal(p.matched, 19763);
  assert.equal(p.attributesWritten, 15135);
});

test('content stage has no percentage field at all', () => {
  const p = resolveImportProgress(contentJob());
  assert.equal(p.kind, 'content');
  assert.equal('percent' in p, false);
});

test('content stage is immune to a stale API percent', () => {
  // percent: 97 is exactly what the buggy UI rendered all content long.
  const p = resolveImportProgress(contentJob({ percent: 97 }));
  assert.equal(p.kind, 'content');
  assert.equal('percent' in p, false);
});

// ── Test 3: the price -> content transition ────────────────────────────────

test('after transitioning to content the price pair is gone', () => {
  const priceView = resolveImportProgress({
    status: 'RUNNING', current_stage: 'products',
    processed_count: 36002, total_count: 36962, percent: 97,
  });
  assert.equal(priceView.kind, 'price');
  assert.equal(priceView.percent, 97);

  // Same job, one moment later, now in the content stage.
  const contentView = resolveImportProgress(contentJob({ progress: undefined }));
  assert.equal(contentView.kind, 'content');
  assert.ok(!JSON.stringify(contentView).includes('36962'));
});

// ── Test 4: content progress changes as pages advance ──────────────────────

test('content view changes page by page', () => {
  const views = [1, 2, 3].map((page) =>
    resolveImportProgress(contentJob({
      progress: {
        stage: 'content', total: 0, processed: 0,
        message: `сторінка ${page}`,
        content: {
          page, pages_fetched: page,
          wares_matched: page * 100, attributes_written: page * 90,
        },
      },
    })));
  assert.deepEqual(views.map((v) => v.page), [1, 2, 3]);
  assert.deepEqual(views.map((v) => v.matched), [100, 200, 300]);
  assert.deepEqual(views.map((v) => v.attributesWritten), [90, 180, 270]);
});

// ── Test 5: FAILED ─────────────────────────────────────────────────────────

test('a FAILED job renders no live progress', () => {
  const p = resolveImportProgress({ ...contentJob(), status: 'FAILED', current_stage: 'failed' });
  assert.equal(p.kind, 'idle');
  assert.equal(isFailedImport({ status: 'FAILED' }), true);
});

test('a FAILED job is never treated as running even with full counters', () => {
  const p = resolveImportProgress({
    status: 'FAILED', current_stage: 'failed',
    processed_count: 36002, total_count: 36962, percent: 97,
  });
  assert.equal(p.kind, 'idle');
});

test('other terminal statuses also render no live progress', () => {
  for (const status of ['SUCCEEDED', 'STALE', 'CANCELLED', 'ABORTED']) {
    assert.equal(
      resolveImportProgress({ status, processed_count: 36002, total_count: 36962 }).kind,
      'idle',
      status,
    );
  }
});

// ── Test 6: COMPLETED ──────────────────────────────────────────────────────

test('a COMPLETED job renders no live progress but keeps its counters', () => {
  const job = {
    status: 'SUCCEEDED', current_stage: 'completed',
    processed_count: 36002, updated_count: 36002, total_count: 36962,
  };
  assert.equal(resolveImportProgress(job).kind, 'idle');
  assert.equal(job.processed_count, 36002);
  assert.equal(job.updated_count, 36002);
});

// ── Test 7: legacy jobs ────────────────────────────────────────────────────

test('a legacy content job without a content block does not crash', () => {
  const p = resolveImportProgress({
    status: 'RUNNING',
    current_stage: 'content',
    current_item: 'сторінка 7: збігів 100, записано 90',
    total_count: 36962,
    processed_count: 36002,
    progress: {
      stage: 'content', total: 36962, processed: 36002,
      message: 'сторінка 7: збігів 100, записано 90',
    },
  });
  assert.equal(p.kind, 'content');
  assert.equal(p.page, null);
  assert.equal(p.matched, null);
  assert.equal(p.attributesWritten, null);
  assert.equal(p.message, 'сторінка 7: збігів 100, записано 90');
});

test('a legacy content job NEVER falls back to price processed/total', () => {
  const p = resolveImportProgress({
    status: 'RUNNING',
    current_stage: 'content',
    total_count: 36962,
    processed_count: 36002,
    progress: { stage: 'content', total: 36962, processed: 36002 },
  });
  assert.equal(p.kind, 'content');
  const s = JSON.stringify(p);
  assert.ok(!s.includes('36002'));
  assert.ok(!s.includes('36962'));
});

test('a job with no progress at all is handled safely', () => {
  assert.equal(resolveImportProgress({ status: 'RUNNING' }).kind, 'price');
  assert.equal(resolveImportProgress({ status: 'RUNNING' }).percent, null);
  assert.equal(resolveImportProgress({}).kind, 'idle');
  assert.equal(resolveImportProgress({ status: null }).kind, 'idle');
});

test('stage labels cover the content and failed stages', () => {
  assert.ok(stageLabel({ current_stage: 'content' }).length > 0);
  assert.equal(stageLabel({ current_stage: 'failed' }), 'Помилка');
});

// ── the components must not reintroduce a blind processed/total render ────

test('import UI pages route progress through the helper', () => {
  for (const rel of [
    'src/app/imports/history/page.tsx',
    'src/app/imports/[id]/page.tsx',
    'src/app/imports/suppliers/page.tsx',
  ]) {
    const src = fs.readFileSync(path.join(ROOT, rel), 'utf8');
    assert.ok(src.includes("from '@/lib/importProgress'"), rel);
    assert.ok(src.includes('resolveImportProgress('), rel);
  }
});

test('neither import page pairs processed_count with total_count any more', () => {
  for (const rel of ['src/app/imports/history/page.tsx', 'src/app/imports/[id]/page.tsx']) {
    const src = fs.readFileSync(path.join(ROOT, rel), 'utf8');
    assert.ok(!/processed_count[\s\S]{0,120}total_count/.test(src),
      `${rel} still pairs processed_count with total_count`);
  }
});

test('neither import page draws a green success bar for a finished job', () => {
  for (const rel of ['src/app/imports/history/page.tsx', 'src/app/imports/[id]/page.tsx']) {
    const src = fs.readFileSync(path.join(ROOT, rel), 'utf8');
    assert.ok(!src.includes('bg-green-500'), `${rel} still uses a green progress bar`);
  }
});

// ── supplier-data skips are a WARNING completion, not a failure ────────────

test('the report page surfaces the unpriced supplier skips', () => {
  const src = fs.readFileSync(
    path.join(ROOT, 'src/app/imports/[id]/page.tsx'), 'utf8');
  assert.ok(src.includes('skipped_unpriced'), 'report does not read skipped_unpriced');
  assert.ok(src.includes('data_errors'), 'report does not read data_errors');
  assert.ok(src.includes('Пропущено товарів без ціни'),
    'report does not label the unpriced skips');
});

test('a warning completion is never rendered as a failure', () => {
  const src = fs.readFileSync(
    path.join(ROOT, 'src/app/imports/[id]/page.tsx'), 'utf8');
  // The banner must switch to the "completed with warnings" wording instead of
  // claiming problems were found.
  assert.ok(src.includes("COMPLETED_WITH_WARNINGS"));
  assert.ok(src.includes('Імпорт завершено з попередженнями'));
});

test('unpriced skips are not counted as import errors in the UI', () => {
  const src = fs.readFileSync(
    path.join(ROOT, 'src/app/imports/[id]/page.tsx'), 'utf8');
  // The problem banner must trigger on skipped_unpriced, and the "Без ціни"
  // chip must be a warning tone rather than the red error tone.
  assert.ok(src.includes('report.skipped_unpriced > 0'));
  const line = src.split('\n').find((l) => l.includes("label: 'Без ціни'")) || '';
  assert.ok(line.includes('bg-yellow-100'), 'unpriced chip is not a warning tone');
  assert.ok(!line.includes('bg-red-100'), 'unpriced chip must not look like an error');
});

test('a finished unpriced job still renders no live progress', () => {
  // SUCCEEDED in the DB (the enum has no COMPLETED_WITH_WARNINGS) with 747
  // supplier skips must not resurrect an active progress bar.
  const p = resolveImportProgress({
    status: 'SUCCEEDED',
    current_stage: 'completed',
    processed_count: 36002,
    total_count: 36962,
    progress: { stage: 'content', total: 0, processed: 0 },
  });
  assert.equal(p.kind, 'idle');
});