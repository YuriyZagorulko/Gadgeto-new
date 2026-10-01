/**
 * Admin sales-analytics: shared types, period presets, parameter builders and
 * Ukrainian label maps.
 *
 * PURE LOGIC ONLY — no React, no fetch. Everything here is unit-testable with
 * the project's dependency-free `node --test` harness, and the components in
 * `src/components/analytics` stay declarative.
 *
 * API base note: the admin helper does `fetch('/api' + path)` and next.config.js
 * rewrites `/api/:path*` -> `/api/v1/admin/:path*`. So every path below starts
 * with `/analytics` and MUST NOT include `/admin` or `/api/v1` — a leading
 * `/admin` produces the doubled `/api/v1/admin/admin/...` 404.
 */

/* ------------------------------------------------------------------ */
/* Response types — mirror the FastAPI schemas exactly                 */
/* ------------------------------------------------------------------ */

/** `GET /analytics/summary` */
export type AnalyticsSummary = {
  orders: number;
  units: number;
  /** Gross revenue in kopiyky, from `SUM(order_items.total)`. */
  revenue: number;
  average_order_value: number;
  channels: Record<AnalyticsChannel, ChannelTotals>;
  period: { from: string | null; to: string | null; unbounded: boolean };
  channel_filter: AnalyticsChannel | null;
  /** Statuses the backend counts as completed sales. */
  sale_statuses: string[];
};

export type ChannelTotals = { orders: number; units: number; revenue: number };

/** `GET /analytics/channels` */
export type AnalyticsChannelRow = ChannelTotals & {
  channel: AnalyticsChannel;
  revenue_share: number;
};
export type AnalyticsChannelsResponse = {
  items: AnalyticsChannelRow[];
  total_revenue: number;
  period: AnalyticsSummary['period'];
};

/** `GET /analytics/sales-over-time` */
export type SalesPoint = {
  /** `YYYY-MM-DD` (the bucket start). */
  date: string;
  orders: number;
  units: number;
  revenue: number;
  /**
   * SALE-ORDER counts per channel, for the multi-line chart.
   *
   * These count ORDERS, never items or revenue: a DELIVERED marketplace order
   * with zero `order_items` still contributes 1. The API always emits all three
   * keys, so a channel with no sales in a bucket reads 0 rather than being
   * absent — that is what keeps the three lines stable and comparable.
   */
  website: number;
  rozetka: number;
  prom: number;
};

/** The three channels the chart draws, in a stable legend order. */
export const SALES_CHANNEL_KEYS = ['website', 'rozetka', 'prom'] as const;
export type SalesChannelKey = (typeof SALES_CHANNEL_KEYS)[number];

export const SALES_CHANNEL_LABELS: Record<SalesChannelKey, string> = {
  website: 'Сайт',
  rozetka: 'Rozetka',
  prom: 'Prom.ua',
};

/** Read one channel's value, defaulting a missing key to 0 (never NaN/undefined). */
export function salesSeriesValue(point: SalesPoint, key: SalesChannelKey): number {
  const v = point[key];
  return typeof v === 'number' && Number.isFinite(v) ? v : 0;
}

/** Shared Y-axis maximum across the three lines, so they are comparable. */
export function salesSeriesMax(points: SalesPoint[]): number {
  let max = 0;
  for (const p of points) {
    for (const key of SALES_CHANNEL_KEYS) {
      max = Math.max(max, salesSeriesValue(p, key));
    }
  }
  return max;
}
export type SalesOverTimeResponse = {
  items: SalesPoint[];
  group: TimeGrouping;
  zero_filled: boolean;
  buckets: number;
  period: AnalyticsSummary['period'];
  channel_filter: AnalyticsChannel | null;
};

/** `GET /analytics/products*` — one row per product. */
export type ProductSalesRow = {
  product_id: number;
  product_name: string;
  product_sku: string | null;
  orders: number;
  units: number;
  revenue: number;
  website_orders: number;
  website_units: number;
  website_revenue: number;
  prom_orders: number;
  prom_units: number;
  prom_revenue: number;
  rozetka_orders: number;
  rozetka_units: number;
  rozetka_revenue: number;
};

export type TopProductsResponse = {
  items: ProductSalesRow[];
  total: number;
  limit: number;
  period: AnalyticsSummary['period'];
  channel_filter: AnalyticsChannel | null;
};

/** `GET /analytics/products` (paginated grid) */
export type ProductSalesPage = {
  items: ProductSalesRow[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  sort: string;
  order: SortOrder;
  period: AnalyticsSummary['period'];
  channel_filter: AnalyticsChannel | null;
};

/** `GET /analytics/acquisition` — website-only first-touch traffic sources. */
export type AcquisitionRow = {
  source: string;
  orders: number;
  revenue: number;
  orders_share: number;
  revenue_share: number;
};
export type AcquisitionResponse = {
  items: AcquisitionRow[];
  attribution: 'first_touch';
  scope: 'website_only';
  total_orders: number;
  total_revenue: number;
  /** Marketplace sales, kept OUT of the traffic-source dimension. */
  marketplace: Array<{ channel: AnalyticsChannel; orders: number; revenue: number }>;
  period: AnalyticsSummary['period'];
};

/* ------------------------------------------------------------------ */
/* Channels, grouping, sorting                                        */
/* ------------------------------------------------------------------ */

export const ANALYTICS_CHANNELS = ['website', 'prom', 'rozetka'] as const;
export type AnalyticsChannel = (typeof ANALYTICS_CHANNELS)[number];

/** `''` means "all channels" — the parameter is then omitted entirely. */
export type ChannelFilter = AnalyticsChannel | '';

export const CHANNEL_LABELS: Record<AnalyticsChannel, string> = {
  website: 'Сайт',
  prom: 'Prom.ua',
  rozetka: 'Rozetka',
};

/** Only these three values exist server-side; never invent a grouping. */
export const TIME_GROUPINGS = ['day', 'week', 'month'] as const;
export type TimeGrouping = (typeof TIME_GROUPINGS)[number];

/** Must match the backend `PRODUCT_SORT_COLUMNS` whitelist exactly. */
export const PRODUCT_SORT_KEYS = [
  'name',
  'orders',
  'units',
  'revenue',
  'website_orders',
  'website_units',
  'website_revenue',
  'prom_orders',
  'prom_units',
  'prom_revenue',
  'rozetka_orders',
  'rozetka_units',
  'rozetka_revenue',
] as const;
export type ProductSortKey = (typeof PRODUCT_SORT_KEYS)[number];
export type SortOrder = 'asc' | 'desc';

export const PAGE_SIZE_OPTIONS = [20, 50, 100] as const;
export const DEFAULT_PAGE_SIZE = 20;

/** Backend caps `limit` at 100 and `page_size` at 200. */
export const MAX_TOP_LIMIT = 100;
export const DEFAULT_TOP_LIMIT = 10;

export function isProductSortKey(v: string | null | undefined): v is ProductSortKey {
  return !!v && (PRODUCT_SORT_KEYS as readonly string[]).includes(v);
}

/**
 * Column-header click. The FIRST activation of a column sorts descending
 * (revenue/units are "biggest first" metrics), then it toggles. The backend
 * appends `product_id` as a tiebreaker, so the frontend must never sort the
 * current page itself.
 */
export function toggleSort(
  currentKey: ProductSortKey | '',
  currentOrder: SortOrder,
  key: ProductSortKey,
): { sort: ProductSortKey; order: SortOrder } {
  if (currentKey !== key) {
    return { sort: key, order: key === 'name' ? 'asc' : 'desc' };
  }
  return { sort: key, order: currentOrder === 'desc' ? 'asc' : 'desc' };
}


/* ------------------------------------------------------------------ */
/* Period presets                                                      */
/* ------------------------------------------------------------------ */

export const PERIOD_PRESETS = [
  'today',
  'last7',
  'last30',
  'thisMonth',
  'all',
] as const;
export type PeriodPreset = (typeof PERIOD_PRESETS)[number];

export const PERIOD_LABELS: Record<PeriodPreset, string> = {
  today: 'Сьогодні',
  last7: '7 днів',
  last30: '30 днів',
  thisMonth: 'Цей місяць',
  all: 'Увесь період',
};

export type DateRange = { from?: string; to?: string };

/**
 * Format a Date as `YYYY-MM-DD` using its LOCAL calendar parts.
 *
 * Deliberately NOT `toISOString()`: that converts to UTC first, so in any
 * timezone east of UTC an evening date would be emitted as the NEXT day (and in
 * Kyiv, UTC+3, a user picking "сьогодні" after 21:00 would silently get
 * tomorrow's date). The backend compares these strings against the naive
 * `orders.created_at` column, so the shift would move orders across the range
 * boundary.
 */
export function toIsoDate(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** Local midnight `days` before `base` (avoids DST surprises by using setDate). */
function shiftDays(base: Date, days: number): Date {
  const d = new Date(base.getFullYear(), base.getMonth(), base.getDate());
  d.setDate(d.getDate() + days);
  return d;
}

/**
 * Resolve a preset into an inclusive `{from, to}` date range.
 *
 * The backend treats BOTH bounds as inclusive and a bare `to` date covers that
 * whole day, so the presets return plain date strings with no time component and
 * no manual +/-1 day correction. "Увесь період" returns an empty range, which
 * the API interprets as the full available history.
 */
export function resolvePeriod(preset: PeriodPreset, today: Date): DateRange {
  const base = new Date(today.getFullYear(), today.getMonth(), today.getDate());
  switch (preset) {
    case 'today':
      return { from: toIsoDate(base), to: toIsoDate(base) };
    case 'last7':
      return { from: toIsoDate(shiftDays(base, -6)), to: toIsoDate(base) };
    case 'last30':
      return { from: toIsoDate(shiftDays(base, -29)), to: toIsoDate(base) };
    case 'thisMonth':
      return { from: toIsoDate(new Date(base.getFullYear(), base.getMonth(), 1)), to: toIsoDate(base) };
    case 'all':
    default:
      return {};
  }
}

/** Whole days covered by a range. `null` when unbounded. */
export function rangeLengthDays(range: DateRange): number | null {
  if (!range.from || !range.to) return null;
  const a = new Date(`${range.from}T00:00:00`);
  const b = new Date(`${range.to}T00:00:00`);
  if (Number.isNaN(a.getTime()) || Number.isNaN(b.getTime())) return null;
  return Math.round((b.getTime() - a.getTime()) / 86_400_000) + 1;
}

/**
 * Pick a grouping the API actually supports for this span.
 *
 * A 30-day window at `day` granularity is 30 points (readable); a year at `day`
 * would be 365 unreadable bars, so it steps up to `week` and then `month`.
 * "Увесь період" is unbounded, so it stays on `month` to keep the series small.
 */
export function resolveGrouping(range: DateRange): TimeGrouping {
  const days = rangeLengthDays(range);
  if (days === null) return 'month';
  if (days <= 45) return 'day';
  if (days <= 240) return 'week';
  return 'month';
}


/* ------------------------------------------------------------------ */
/* Request parameter builders                                          */
/* ------------------------------------------------------------------ */

export type AnalyticsFilters = { range: DateRange; channel: ChannelFilter };

/** Empty strings/undefined are dropped by the shared `qs()` helper. */
function rangeParams(range: DateRange) {
  return { from: range.from, to: range.to };
}

/** `GET /analytics/summary` */
export function summaryParams(f: AnalyticsFilters) {
  return { ...rangeParams(f.range), channel: f.channel || undefined };
}

/** `GET /analytics/sales-over-time` */
export function salesOverTimeParams(f: AnalyticsFilters, group: TimeGrouping) {
  return { ...rangeParams(f.range), channel: f.channel || undefined, group };
}

/**
 * `GET /analytics/channels` — the endpoint does NOT accept a `channel` filter.
 * It always reports the full split, because the endpoint's whole purpose is the
 * comparison between channels. Sending a filter would be silently ignored, so we
 * do not send one and the UI shows the panel regardless of the channel selection.
 */
export function channelsParams(f: AnalyticsFilters) {
  return { ...rangeParams(f.range) };
}

/** `GET /analytics/products/top-by-units` and `.../top-by-revenue` */
export function topProductsParams(f: AnalyticsFilters, limit: number) {
  return {
    ...rangeParams(f.range),
    channel: f.channel || undefined,
    limit: clampLimit(limit),
  };
}

function clampLimit(limit: number): number {
  if (!Number.isFinite(limit)) return DEFAULT_TOP_LIMIT;
  return Math.min(MAX_TOP_LIMIT, Math.max(1, Math.floor(limit)));
}

export type ProductTableQuery = AnalyticsFilters & {
  search: string;
  sort: ProductSortKey | '';
  order: SortOrder;
  page: number;
  pageSize: number;
};

/**
 * `GET /analytics/products` — server-side search, sorting and pagination.
 * The endpoint uses `page_size` (not `per_page`) and clamps it to 200.
 */
export function productTableParams(q: ProductTableQuery) {
  return {
    ...rangeParams(q.range),
    channel: q.channel || undefined,
    search: q.search.trim() || undefined,
    sort: q.sort || undefined,
    order: q.sort ? q.order : undefined,
    page: Math.max(1, Math.floor(q.page) || 1),
    page_size: Math.min(200, Math.max(1, Math.floor(q.pageSize) || DEFAULT_PAGE_SIZE)),
  };
}

/**
 * `GET /analytics/acquisition` — website-only by design, and the endpoint takes
 * no `channel` parameter. Marketplace orders are reported separately in the
 * response's `marketplace` array, so filtering it by channel here would be
 * wrong: the panel must always show the website traffic breakdown.
 */
export function acquisitionParams(f: AnalyticsFilters) {
  return { ...rangeParams(f.range) };
}

/* ------------------------------------------------------------------ */
/* Dashboard URL state                                                 */
/* ------------------------------------------------------------------ */

export type DashboardQuery = {
  period: PeriodPreset;
  channel: ChannelFilter;
  page: number;
  pageSize: number;
  search: string;
  sort: ProductSortKey | '';
  order: SortOrder;
};

export const DEFAULT_DASHBOARD_QUERY: DashboardQuery = {
  period: 'last30',
  channel: '',
  page: 1,
  pageSize: DEFAULT_PAGE_SIZE,
  search: '',
  sort: '',
  order: 'desc',
};

function positiveInt(v: string | null, fallback: number): number {
  const n = v ? parseInt(v, 10) : NaN;
  return Number.isFinite(n) && n >= 1 ? n : fallback;
}

/** Parse the dashboard URL. Unknown values fall back to the defaults. */
export function parseDashboardQuery(params: URLSearchParams): DashboardQuery {
  const period = params.get('period');
  const channel = params.get('channel');
  const sort = params.get('sort');
  const pageSize = positiveInt(params.get('page_size'), DEFAULT_PAGE_SIZE);
  return {
    period: (PERIOD_PRESETS as readonly string[]).includes(period || '')
      ? (period as PeriodPreset)
      : DEFAULT_DASHBOARD_QUERY.period,
    channel: (ANALYTICS_CHANNELS as readonly string[]).includes(channel || '')
      ? (channel as AnalyticsChannel)
      : '',
    page: positiveInt(params.get('page'), 1),
    pageSize: (PAGE_SIZE_OPTIONS as readonly number[]).includes(pageSize)
      ? pageSize
      : DEFAULT_PAGE_SIZE,
    search: params.get('search') || '',
    sort: isProductSortKey(sort) ? sort : '',
    order: params.get('order') === 'asc' ? 'asc' : 'desc',
  };
}

/**
 * Update part of the dashboard URL, preserving everything else — the same
 * convention as `buildProductListPath`, so refresh / back / forward / sharing
 * all reproduce the same view. `resetPage` drops the page when a filter, the
 * search term or the sort changes, because a stale page can land past the end.
 */
/**
 * The analytics dashboard lives at `/dashboard/analytics`.
 *
 * `buildDashboardPath` used to emit a bare `/dashboard?...`, which was correct
 * when the analytics page WAS `/dashboard`.  After the section split,
 * `/dashboard` became a redirect to `/dashboard/info`, so every filter change
 * navigated the admin off the analytics page and onto «Інформація».  The
 * helper therefore has to name the route that actually hosts the UI.
 *
 * Deliberately a constant rather than a `usePathname()` lookup: this helper is
 * only used by the analytics section, so pinning it keeps the function pure and
 * unit-testable, and makes it impossible to accidentally emit a bare
 * `/dashboard` again.
 */
export const ANALYTICS_ROUTE = '/dashboard/analytics';

export function buildDashboardPath(
  currentQuery: string,
  updates: Record<string, string | number | undefined>,
  resetPage = false,
): string {
  const next = new URLSearchParams(currentQuery);
  for (const [key, value] of Object.entries(updates)) {
    if (value === undefined || value === '') next.delete(key);
    else next.set(key, String(value));
  }
  if (resetPage) next.delete('page');
  const query = next.toString();
  return query ? `${ANALYTICS_ROUTE}?${query}` : ANALYTICS_ROUTE;
}


/* ------------------------------------------------------------------ */
/* Presentation helpers                                                */
/* ------------------------------------------------------------------ */

/** The seven buckets the backend always returns, in its own order. */
export const ACQUISITION_SOURCE_ORDER = [
  'Google Ads',
  'Google Organic',
  'Direct',
  'Referral',
  'Social',
  'Other',
  'Unknown',
] as const;

/** Short Ukrainian captions. The API value is shown alongside where it differs. */
export const ACQUISITION_LABELS: Record<string, string> = {
  'Google Ads': 'Google Ads',
  'Google Organic': 'Google Organic',
  Direct: 'Прямі заходи',
  Referral: 'Переходи з інших сайтів',
  Social: 'Соцмережі',
  Other: 'Інше',
  Unknown: 'Невідомо',
};

export function acquisitionLabel(source: string): string {
  return ACQUISITION_LABELS[source] ?? source;
}

/** `0.4213 -> '42.1%'`. Guards against NaN/undefined producing "NaN%". */
export function formatShare(share: number | null | undefined): string {
  if (typeof share !== 'number' || !Number.isFinite(share) || share <= 0) return '0%';
  const pct = share * 100;
  const digits = pct >= 10 || Number.isInteger(pct) ? 0 : 1;
  return `${pct.toFixed(digits)}%`;
}

export function formatCount(n: number | null | undefined): string {
  if (typeof n !== 'number' || !Number.isFinite(n)) return '0';
  return n.toLocaleString('uk-UA');
}

/**
 * Compact per-channel cell for the product grid, e.g.
 * `12 зам. · 15 шт. · ₴24 500`. Returning an em dash for an all-zero channel
 * keeps the table readable without hiding the channel itself.
 */
export function formatChannelCell(
  orders: number,
  units: number,
  revenue: number,
  formatPrice: (minor: number) => string,
): string {
  if (!orders && !units && !revenue) return '—';
  const parts: string[] = [];
  if (orders) parts.push(`${formatCount(orders)} зам.`);
  if (units) parts.push(`${formatCount(units)} шт.`);
  if (revenue) parts.push(formatPrice(revenue));
  return parts.join(' · ') || '—';
}

/**
 * Human label for a `sales-over-time` bucket date.
 *
 * The year is always shown for `day` and `week` buckets: the uk-UA locale
 * omits it by default, which would make "05.09" ambiguous across years in a
 * long-range chart.
 */
export function formatBucketDate(iso: string, grouping: TimeGrouping): string {
  const d = new Date(`${iso}T00:00:00`);
  if (Number.isNaN(d.getTime())) return iso;
  if (grouping === 'month') {
    return d.toLocaleDateString('uk-UA', { month: 'long', year: 'numeric' });
  }
  if (grouping === 'week') {
    return d.toLocaleDateString('uk-UA', { day: '2-digit', month: '2-digit' });
  }
  return d.toLocaleDateString('uk-UA', { day: '2-digit', month: '2-digit', year: 'numeric' });
}

/** Whole-UAH axis label; the chart tooltip carries the precise value. */
export function formatAxisAmount(minor: number): string {
  const hryvnia = minor / 100;
  if (Math.abs(hryvnia) >= 1_000_000) return `${(hryvnia / 1_000_000).toFixed(1)} млн`;
  if (Math.abs(hryvnia) >= 1_000) return `${Math.round(hryvnia / 1_000)} тис.`;
  return String(Math.round(hryvnia));
}

/** What a bar's accessible name should read, so colour is never the only cue. */
export function describeRow(label: string, values: string[]): string {
  return `${label}: ${values.join(', ')}`;
}

/**
 * Proportional bar widths for a horizontal bar list. Always returns a number per
 * row (0 for zero values) so a channel with no sales renders an empty track
 * rather than a `NaN%` width.
 */
export function barWidths(values: number[]): number[] {
  const max = Math.max(0, ...values.map((v) => (Number.isFinite(v) ? v : 0)));
  if (max <= 0) return values.map(() => 0);
  return values.map((v) => (Number.isFinite(v) && v > 0 ? Math.round((v / max) * 100) : 0));
}

/* ------------------------------------------------------------------ */
/* Marketplace order sync (backs «Оновити статистику»)                */
/* ------------------------------------------------------------------ */

export type SyncChannel = 'prom' | 'rozetka';
export const SYNC_CHANNELS: SyncChannel[] = ['prom', 'rozetka'];

export type SyncRunState =
  | 'idle' | 'starting' | 'polling' | 'succeeded' | 'partial' | 'failed' | 'busy';

export type SyncChannelStatus = {
  channel: string;
  channel_name: string | null;
  run_id: number | null;
  status: string | null;
  active: boolean;
  created_count: number;
  updated_count: number;
  skipped_count: number;
  failed_count: number;
  current_operation: string | null;
  started_at: string | null;
  finished_at: string | null;
};

export type SyncStatusResponse = {
  items: SyncChannelStatus[];
  latest: SyncChannelStatus | null;
  active: boolean;
  terminal_statuses: string[];
};

export type SyncStartResponse = {
  ok: boolean;
  started: Array<{ channel: string; run_id: number }>;
  skipped: Array<{ channel: string; reason: string }>;
  detail: string;
};

/** Backend route paths. No leading `/admin` — next.config.js adds it. */
export const SYNC_START_PATH = '/orders/sync';
export const SYNC_STATUS_PATH = '/orders/sync/status';

export const SYNC_POLL_INTERVAL_MS = 2000;
export const SYNC_POLL_TIMEOUT_MS = 10 * 60 * 1000;

/** Terminal run states, mirroring the backend `terminal_statuses`. */
const TERMINAL = new Set(['SUCCEEDED', 'PARTIAL', 'FAILED']);

/** A 409 from the start endpoint means a sync is already in flight. */
export function isBusyError(err: unknown): boolean {
  const message = err instanceof Error ? err.message : String(err ?? '');
  return message.toLowerCase().includes('вже виконується');
}

/**
 * Reduce a status payload to the single state the button reacts to.
 *
 * `active` is computed server-side, so a stale RUNNING row left by a dead
 * worker is handled by the backend's own reconciliation rather than by a
 * client-side timer guess.
 */
export function reduceSyncState(
  status: SyncStatusResponse,
  startedRunIds: number[],
): SyncRunState {
  if (status.active) return 'polling';
  const relevant = status.items.filter(
    (i) => !startedRunIds.length || (i.run_id != null && startedRunIds.includes(i.run_id)),
  );
  const states = relevant.map((i) => (i.status ?? '').toUpperCase());
  // No run recorded at all -> nothing has happened yet.
  if (!states.some((s) => s)) return 'idle';
  if (states.some((s) => s === 'FAILED')) return 'failed';
  if (states.some((s) => s === 'PARTIAL')) return 'partial';
  if (states.every((s) => TERMINAL.has(s))) return 'succeeded';
  // QUEUED / RUNNING survived -> still in flight.
  return 'polling';
}


/** Human sentence for a finished sync, per channel, for the toast. */
export function describeSyncOutcome(
  status: SyncStatusResponse,
  state: SyncRunState,
  startedRunIds: number[],
): string {
  const rows = startedRunIds.length
    ? status.items.filter((i) => startedRunIds.includes(i.run_id ?? -1))
    : status.items;
  if (state === 'succeeded') {
    const created = rows.reduce((n, r) => n + (r.created_count || 0), 0);
    const updated = rows.reduce((n, r) => n + (r.updated_count || 0), 0);
    return `Синхронізацію завершено: ${created} нових, ${updated} оновлених замовлень`;
  }
  const failed = rows
    .filter((r) => (r.status || '').toUpperCase() === 'FAILED')
    .map((r) => r.channel);
  const name = failed.length ? failed.join(', ') : 'один із каналів';
  if (state === 'partial') {
    return `Синхронізація завершена частково. Помилка: ${name}`;
  }
  if (state === 'failed') {
    return `Синхронізація не вдалася: ${name}`;
  }
  return 'Синхронізація завершена';
}

/* ══════════════════════════════════════════════════════════════════════ */
/* Historical backfill (separate from the normal «Оновити статистику»)  */
/* ══════════════════════════════════════════════════════════════════════ */

export type BackfillChannel = 'prom' | 'rozetka';
export const BACKFILL_CHANNELS: BackfillChannel[] = ['prom', 'rozetka'];

export type BackfillRunState =
  | 'idle' | 'starting' | 'polling' | 'succeeded' | 'partial' | 'failed' | 'busy';

export type BackfillChannelStatus = {
  channel: string;
  channel_name: string | null;
  run_id: number | null;
  status: string | null;
  active: boolean;
  date_from: string | null;
  date_to: string | null;
  processed: number;
  /** Marketplace-reported total, or null when the API did not give one. */
  total: number | null;
  created: number;
  updated: number;
  skipped: number;
  errors: number;
  items: number;
  unmapped_items: number;
  orders_without_items: number;
  current_operation: string | null;
  started_at: string | null;
  finished_at: string | null;
};

export type BackfillStatusResponse = {
  items: BackfillChannelStatus[];
  active: boolean;
  max_days: number;
};

export type BackfillStartResponse = {
  ok: boolean;
  started: Array<{ channel: string; run_id: number }>;
  skipped: Array<{ channel: string; reason: string }>;
  date_from: string;
  date_to: string;
  detail: string;
};

export const BACKFILL_START_PATH = '/orders/backfill';
export const BACKFILL_STATUS_PATH = '/orders/backfill/status';
export const BACKFILL_POLL_INTERVAL_MS = 2000;
/** Mirrors the backend MAX_BACKFILL_DAYS; the server is still authoritative. */
export const BACKFILL_MAX_DAYS = 365;

const BACKFILL_TERMINAL = new Set(['SUCCEEDED', 'PARTIAL', 'FAILED']);

/** Default window: last 30 days up to today, matching the analytics preset. */
export function defaultBackfillRange(today: Date): { from: string; to: string } {
  const to = toIsoDate(today);
  const start = new Date(today.getFullYear(), today.getMonth(), today.getDate());
  start.setDate(start.getDate() - 29);
  return { from: toIsoDate(start), to };
}

export type BackfillValidation = { ok: true } | { ok: false; error: string };

/**
 * Client-side pre-check mirroring the server rules.
 *
 * This only saves a round-trip; the BACKEND re-validates everything and
 * returns 422 regardless, so this is UX, not a security boundary.
 */
export function validateBackfillRange(
  from: string,
  to: string,
  channels: string[],
  maxDays: number = BACKFILL_MAX_DAYS,
): BackfillValidation {
  if (!from) return { ok: false, error: 'Вкажіть початкову дату' };
  if (!to) return { ok: false, error: 'Вкажіть кінцеву дату' };
  const a = new Date(`${from}T00:00:00`);
  const b = new Date(`${to}T00:00:00`);
  if (Number.isNaN(a.getTime()) || Number.isNaN(b.getTime())) {
    return { ok: false, error: 'Некоректний формат дати' };
  }
  if (a > b) {
    return { ok: false, error: 'Початкова дата не може бути пізнішою за кінцеву' };
  }
  // Inclusive on both ends, matching the server's span calculation exactly.
  const days = Math.round((b.getTime() - a.getTime()) / 86_400_000) + 1;
  if (days > maxDays) {
    return { ok: false, error: `Максимальний період — ${maxDays} дн.` };
  }
  if (!channels.length) {
    return { ok: false, error: 'Виберіть хоча б один канал' };
  }
  return { ok: true };
}

/** Reduce the per-channel status payload to one run state. */
export function reduceBackfillState(status: BackfillStatusResponse): BackfillRunState {
  if (status.active) return 'polling';
  const started = status.items.filter((i) => i.run_id != null);
  if (!started.length) return 'idle';
  const states = started.map((i) => (i.status || '').toUpperCase());
  if (states.some((s) => s === 'FAILED')) return 'failed';
  if (states.some((s) => s === 'PARTIAL')) return 'partial';
  if (states.every((s) => BACKFILL_TERMINAL.has(s))) return 'succeeded';
  return 'polling';
}

/**
 * Percentage, or null when the marketplace gave no total.
 *
 * A null return means the UI must render "Оброблено: N" and must NOT invent a
 * denominator — a fabricated percentage is worse than no bar at all.
 */
export function backfillPercent(item: BackfillChannelStatus): number | null {
  if (typeof item.total !== 'number' || item.total <= 0) return null;
  return Math.min(100, Math.round((item.processed / item.total) * 100));
}

export function describeBackfillOutcome(
  status: BackfillStatusResponse,
  state: BackfillRunState,
): string {
  const rows = status.items.filter((i) => i.run_id != null);
  const created = rows.reduce((n, r) => n + r.created, 0);
  const updated = rows.reduce((n, r) => n + r.updated, 0);
  if (state === 'succeeded') {
    return `Імпорт завершено: ${created} нових, ${updated} оновлених замовлень`;
  }
  if (state === 'partial') {
    const errors = rows.reduce((n, r) => n + r.errors, 0);
    return `Імпорт завершено частково. Помилок: ${errors}`;
  }
  if (state === 'failed') return 'Імпорт не вдалося завершити';
  return 'Імпорт завершено';
}
