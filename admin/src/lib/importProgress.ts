/**
 * Stage-aware import progress.
 *
 * THE BUG THIS EXISTS TO PREVENT
 * ------------------------------
 * An ERC "full" import runs two phases:
 *   1. price   - walks the product feed, honest `processed / total`
 *   2. content - walks the supplier catalogue to resolve characteristics
 *
 * The content pass has no total: the supplier publishes characteristics as a
 * cursor and never says how many pages that is. The importer therefore
 * published the price counters as the content pass's own progress, and the
 * admin rendered `processed / total` unconditionally. For the whole
 * multi-hour content phase the UI showed a frozen
 *
 *     36 002 / 36 962   97%
 *
 * which reads as "stuck at 97%" when the import was in fact advancing through
 * page 42. Jobs #170 and #171 both displayed this.
 *
 * The rule enforced here: while `stage === 'content'` the price
 * `processed / total` pair is NOT a progress value and is never returned. The
 * content pass reports its own real counters instead, and - because it has no
 * denominator - no percentage is invented.
 */

export type ContentProgressBlock = {
  page?: number | null;
  pages_fetched?: number | null;
  wares_received?: number | null;
  wares_matched?: number | null;
  attributes_written?: number | null;
  products_updated?: number | null;
};

export type PriceProgressBlock = {
  total?: number | null;
  processed?: number | null;
  created?: number | null;
  updated?: number | null;
  skipped?: number | null;
  failed?: number | null;
};

export type ImportProgressPayload = {
  stage?: string | null;
  total?: number | null;
  processed?: number | null;
  created?: number | null;
  updated?: number | null;
  skipped?: number | null;
  failed?: number | null;
  message?: string | null;
  content?: ContentProgressBlock | null;
  price?: PriceProgressBlock | null;
};

/** The subset of an import job this module needs. */
export type ImportJobLike = {
  status?: string | null;
  current_stage?: string | null;
  current_item?: string | null;
  percent?: number | null;
  total_count?: number | null;
  processed_count?: number | null;
  progress?: ImportProgressPayload | null;
};

export type ImportProgress =
  /** A finished/failed job shows no live progress at all. */
  | { kind: 'idle' }
  /** The content pass: real counters, deliberately no percentage. */
  | {
      kind: 'content';
      page: number | null;
      pagesFetched: number | null;
      matched: number | null;
      attributesWritten: number | null;
      message: string | null;
    }
  /** The price pass: has a real denominator, so a percentage is honest. */
  | {
      kind: 'price';
      processed: number;
      total: number;
      percent: number | null;
      message: string | null;
    };

export const ACTIVE_IMPORT_STATUSES = ['queued', 'running'] as const;
export const CONTENT_STAGE = 'content';

export function isActiveImport(job: Pick<ImportJobLike, 'status'>): boolean {
  const s = (job.status || '').toLowerCase();
  return ACTIVE_IMPORT_STATUSES.indexOf(s as 'queued' | 'running') !== -1;
}

function num(v: unknown): number | null {
  return typeof v === 'number' && isFinite(v) ? v : null;
}

function currentStage(job: ImportJobLike): string {
  return String(job.progress?.stage || job.current_stage || '')
    .trim()
    .toLowerCase();
}

/**
 * Resolve what the UI should actually show for a job.
 *
 * Returns `kind: 'idle'` for any non-active job (SUCCEEDED / FAILED /
 * STALE / ...), so a finished import can never render an "active progress"
 * bar no matter what counters it still carries.
 */
export function resolveImportProgress(job: ImportJobLike): ImportProgress {
  if (!isActiveImport(job)) return { kind: 'idle' };

  const stage = currentStage(job);

  if (stage === CONTENT_STAGE) {
    const c = job.progress?.content || {};
    return {
      kind: 'content',
      page: num(c.page),
      pagesFetched: num(c.pages_fetched),
      matched: num(c.wares_matched),
      attributesWritten: num(c.attributes_written),
      message: job.progress?.message || job.current_item || null,
    };
  }

  const p = job.progress || {};
  const total = num(job.total_count) ?? num(p.total) ?? 0;
  const processed = num(job.processed_count) ?? num(p.processed) ?? 0;

  return {
    kind: 'price',
    processed,
    total,
    // A percentage is only honest when there is a real denominator. Otherwise
    // fall back to whatever the API computed, and never invent one.
    percent: total > 0 ? Math.min(100, Math.round((processed * 100) / total)) : num(job.percent),
    message: p.message || job.current_item || null,
  };
}

/** True when the job is finished but did not succeed. */
export function isFailedImport(job: Pick<ImportJobLike, 'status'>): boolean {
  return (job.status || '').toLowerCase() === 'failed';
}

/** Human label for the stage badge. */
export function stageLabel(job: ImportJobLike): string {
  const stage = currentStage(job);
  const map: Record<string, string> = {
    initializing: 'Ініціалізація імпорту',
    authenticating: 'Авторизація',
    downloading: 'Завантаження каталогу',
    parsing: 'Розбір каталогу',
    products: 'Обробка товарів',
    content: 'Контент-імпорт (характеристики)',
    finalizing: 'Завершення',
    completed: 'Завершено',
    failed: 'Помилка',
  };
  return map[stage] || job.current_stage || '—';
}