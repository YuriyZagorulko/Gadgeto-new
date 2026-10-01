'use client';

/**
 * «Аналітика продажів» — the read-only sales-analytics block of the
 * «Панель керування» page.
 *
 * It consumes ONLY the existing `/analytics/*` endpoints. Every section owns its
 * own loading/error/empty state and its own request, so one failing endpoint
 * (e.g. the product grid) never blanks the KPI cards or the chart.
 *
 * All aggregation, filtering, sorting and pagination happen server-side: the
 * browser only renders the rows the API returned, and never re-sorts or
 * re-filters a page client-side.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { api, qs } from '@/lib/api';
import { formatPrice } from '@/lib/format';
import { Button, Input, Select, Pagination, Table, Th, Td, useToast } from '@/components/ui';
import {
  Panel, PanelSkeleton, PanelError, PanelEmpty, KpiCards, SalesChart, BarList, FilterBar,
} from './parts';
import type { BarRow, KpiItem } from './parts';
import {
  CHANNEL_LABELS,
  DEFAULT_TOP_LIMIT,
  PAGE_SIZE_OPTIONS,
  acquisitionLabel,
  buildDashboardPath,
  channelsParams,
  formatChannelCell,
  formatCount,
  formatShare,
  parseDashboardQuery,
  productTableParams,
  resolveGrouping,
  resolvePeriod,
  salesOverTimeParams,
  summaryParams,
  toggleSort,
  topProductsParams,
  SYNC_CHANNELS,
  SYNC_POLL_INTERVAL_MS,
  SYNC_POLL_TIMEOUT_MS,
  SYNC_START_PATH,
  SYNC_STATUS_PATH,
  describeSyncOutcome,
  isBusyError,
  reduceSyncState,
} from '@/lib/analytics';
import type {
  AcquisitionResponse,
  AnalyticsChannelRow,
  AnalyticsFilters,
  AnalyticsSummary,
  ProductSalesPage,
  ProductSalesRow,
  ProductSortKey,
  SalesOverTimeResponse,
  SyncRunState,
  SyncStartResponse,
  SyncStatusResponse,
} from '@/lib/analytics';

type TopList = { items: ProductSalesRow[]; total: number };

export default function AnalyticsSection() {
  const router = useRouter();
  const sp = useSearchParams();
  const spString = sp.toString();

  const q = useMemo(() => parseDashboardQuery(new URLSearchParams(spString)), [spString]);

  const commit = useCallback(
    (updates: Record<string, string | number | undefined>, resetPage = false) => {
      router.push(buildDashboardPath(spString, updates, resetPage), { scroll: false });
    },
    [spString, router],
  );

  /* The range is derived from the preset, so the browser can never post a
     hand-edited date that disagrees with the picker. */
  const range = useMemo(() => resolvePeriod(q.period, new Date()), [q.period]);
  const filters: AnalyticsFilters = useMemo(
    () => ({ range, channel: q.channel }),
    [range, q.channel],
  );
  const group = useMemo(() => resolveGrouping(range), [range]);

  /* Per-section state: a failure stays contained inside its own panel. */
  const [summary, setSummary] = useState<AnalyticsSummary | null>(null);
  const [summaryErr, setSummaryErr] = useState('');
  const [series, setSeries] = useState<SalesOverTimeResponse | null>(null);
  const [seriesErr, setSeriesErr] = useState('');
  const [channels, setChannels] = useState<AnalyticsChannelRow[] | null>(null);
  const [channelsErr, setChannelsErr] = useState('');
  const [topUnits, setTopUnits] = useState<TopList | null>(null);
  const [topUnitsErr, setTopUnitsErr] = useState('');
  const [topRevenue, setTopRevenue] = useState<TopList | null>(null);
  const [topRevenueErr, setTopRevenueErr] = useState('');
  const [acq, setAcq] = useState<AcquisitionResponse | null>(null);
  const [acqErr, setAcqErr] = useState('');
  const [table, setTable] = useState<ProductSalesPage | null>(null);
  const [tableErr, setTableErr] = useState('');
  const [tableLoading, setTableLoading] = useState(true);

  const [searchDraft, setSearchDraft] = useState(q.search);
  const [tick, setTick] = useState(0);

  /* Keep the search box in sync when the URL changes (back / forward). */
  useEffect(() => { setSearchDraft(q.search); }, [q.search]);

  /* Debounce so typing does not fire a request per keystroke. */
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
  }, []);

  const onSearchChange = useCallback(
    (value: string) => {
      setSearchDraft(value);
      if (debounceRef.current) clearTimeout(debounceRef.current);
      debounceRef.current = setTimeout(() => {
        commit({ search: value.trim() || undefined }, true);
      }, 400);
    },
    [commit],
  );

  /* Global panels: issued in PARALLEL from one effect, because they all change
     together when the period or channel changes. */
  useEffect(() => {
    let cancelled = false;

    void api.get<AnalyticsSummary>('/analytics/summary' + qs(summaryParams(filters)))
      .then((d) => { if (!cancelled) { setSummary(d); setSummaryErr(''); } })
      .catch((e) => { if (!cancelled) setSummaryErr(e.message); });

    void api.get<SalesOverTimeResponse>(
      '/analytics/sales-over-time' + qs(salesOverTimeParams(filters, group)))
      .then((d) => { if (!cancelled) { setSeries(d); setSeriesErr(''); } })
      .catch((e) => { if (!cancelled) setSeriesErr(e.message); });

    void api.get<{ items: AnalyticsChannelRow[] }>(
      '/analytics/channels' + qs(channelsParams(filters)))
      .then((d) => { if (!cancelled) { setChannels(d.items || []); setChannelsErr(''); } })
      .catch((e) => { if (!cancelled) setChannelsErr(e.message); });

    /* The acquisition endpoint takes no `channel` parameter — it is website-only
       by design. Marketplace orders arrive in its own `marketplace` array. */
    void api.get<AcquisitionResponse>(
      '/analytics/acquisition' + qs(channelsParams(filters)))
      .then((d) => { if (!cancelled) { setAcq(d); setAcqErr(''); } })
      .catch((e) => { if (!cancelled) setAcqErr(e.message); });

    void api.get<TopList>(
      '/analytics/products/top-by-units' + qs(topProductsParams(filters, DEFAULT_TOP_LIMIT)))
      .then((d) => { if (!cancelled) { setTopUnits(d); setTopUnitsErr(''); } })
      .catch((e) => { if (!cancelled) setTopUnitsErr(e.message); });

    void api.get<TopList>(
      '/analytics/products/top-by-revenue' + qs(topProductsParams(filters, DEFAULT_TOP_LIMIT)))
      .then((d) => { if (!cancelled) { setTopRevenue(d); setTopRevenueErr(''); } })
      .catch((e) => { if (!cancelled) setTopRevenueErr(e.message); });

    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [range.from, range.to, q.channel, group, tick]);

  /* Product grid is separate: it carries its own search / sort / page state. */
  useEffect(() => {
    let cancelled = false;
    setTableLoading(true);
    api.get<ProductSalesPage>('/analytics/products' + qs(productTableParams({
      range, channel: q.channel, search: q.search,
      sort: q.sort, order: q.order, page: q.page, pageSize: q.pageSize,
    })))
      .then((d) => { if (!cancelled) { setTable(d); setTableErr(''); } })
      .catch((e) => { if (!cancelled) setTableErr(e.message); })
      .finally(() => { if (!cancelled) setTableLoading(false); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [range.from, range.to, q.channel, q.search, q.sort, q.order, q.page, q.pageSize, tick]);

  /** Re-reads every section. Existing data stays on screen while it runs. */
  const refresh = useCallback(() => setTick((t) => t + 1), []);

  // The historical-import panel below signals a terminal backfill through a
  // window event, so the analytics reload WITHOUT the two components having to
  // know about each other (and without a global state library).
  useEffect(() => {
    const onRefetch = () => refresh();
    window.addEventListener('gadgeto:analytics-refetch', onRefetch);
    return () => window.removeEventListener('gadgeto:analytics-refetch', onRefetch);
  }, [refresh]);

  const onSort = useCallback(
    (key: ProductSortKey) => {
      const next = toggleSort(q.sort, q.order, key);
      commit({ sort: next.sort, order: next.order }, true);
    },
    [q.sort, q.order, commit],
  );


  /* ── Derived view models ───────────────────────────────────────────── */

  const kpis: KpiItem[] = useMemo(() => {
    if (!summary) {
      return [
        { key: 'revenue', label: 'Виручка', value: '—' },
        { key: 'orders', label: 'Замовлення', value: '—' },
        { key: 'units', label: 'Продано одиниць', value: '—' },
        { key: 'aov', label: 'Середній чек', value: '—' },
      ];
    }
    return [
      { key: 'revenue', label: 'Виручка', value: formatPrice(summary.revenue), sub: 'Без урахування повернень' },
      { key: 'orders', label: 'Замовлення', value: formatCount(summary.orders) },
      { key: 'units', label: 'Продано одиниць', value: formatCount(summary.units) },
      { key: 'aov', label: 'Середній чек', value: formatPrice(summary.average_order_value) },
    ];
  }, [summary]);

  const channelRows: BarRow[] = useMemo(
    () => (channels || []).map((c) => ({
      key: c.channel,
      label: CHANNEL_LABELS[c.channel] ?? c.channel,
      valueText: formatPrice(c.revenue),
      magnitude: c.revenue,
      magnitudeText: `${formatPrice(c.revenue)}, ${formatCount(c.orders)} замовлень, ${formatCount(c.units)} одиниць`,
      trailing: `${formatShare(c.revenue_share)} · ${formatCount(c.orders)} зам.`,
    })),
    [channels],
  );

  const acqRows: BarRow[] = useMemo(
    () => (acq?.items || []).map((a) => ({
      key: a.source,
      label: acquisitionLabel(a.source),
      valueText: formatPrice(a.revenue),
      magnitude: a.revenue,
      magnitudeText: `${formatPrice(a.revenue)}, ${formatCount(a.orders)} замовлень`,
      trailing: `${formatShare(a.revenue_share)} · ${formatCount(a.orders)} зам.`,
    })),
    [acq],
  );

  const buildTopRows = (list: TopList | null): BarRow[] =>
    (list?.items || []).map((p) => ({
      key: String(p.product_id),
      label: p.product_name,
      valueText: formatPrice(p.revenue),
      magnitude: p.revenue,
      magnitudeText: `${p.revenue} копійок, ${formatCount(p.units)} одиниць, ${formatCount(p.orders)} замовлень`,
      trailing: `${formatCount(p.units)} шт. · ${formatCount(p.orders)} зам.`,
    }));

  return (
    <div>
      <FilterBar
        period={q.period}
        channel={q.channel}
        onPeriod={(p) => commit({ period: p }, true)}
        onChannel={(c) => commit({ channel: c || undefined }, true)}
      >
        <RefreshButton onSynced={refresh} />
      </FilterBar>

      <KpiCards
        items={kpis}
        loading={!summary && !summaryErr}
        error={summaryErr || undefined}
        onRetry={refresh}
      />

      <div className="mt-4">
        <Panel
          title="Продажі в часі"
          hint={`Кількість продажів за каналами · групування: ${
            group === 'day' ? 'по днях' : group === 'week' ? 'по тижнях' : 'по місяцях'
          }`}
        >
          {seriesErr ? (
            <PanelError message={seriesErr} onRetry={refresh} />
          ) : !series ? (
            <PanelSkeleton label="Завантаження продажів..." />
          ) : (
            <SalesChart points={series.items} grouping={group} />
          )}
        </Panel>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 mt-4">
        <Panel title="Продажі за каналами" hint="Фактичні значення, без рейтингу">
          {channelsErr ? (
            <PanelError message={channelsErr} onRetry={refresh} />
          ) : !channels ? (
            <PanelSkeleton label="Завантаження каналів..." />
          ) : (
            <BarList rows={channelRows} emptyTitle="Немає продажів за каналами" />
          )}
        </Panel>

        <Panel
          title="Джерела трафіку сайту"
          hint="Лише замовлення з сайту · перший дотик. Продажі на маркетплейсах — окремо."
        >
          {acqErr ? (
            <PanelError message={acqErr} onRetry={refresh} />
          ) : !acq ? (
            <PanelSkeleton label="Завантаження джерел..." />
          ) : (
            <>
              <BarList rows={acqRows} emptyTitle="Немає атрибуції за вибраний період" />
              {acq.marketplace.length > 0 && (
                <div className="mt-4 pt-3 border-t border-gray-100">
                  <div className="text-xs text-gray-500 mb-2">
                    Продажі на маркетплейсах (не трафік сайту)
                  </div>
                  <ul className="space-y-1 text-xs">
                    {acq.marketplace.map((m) => (
                      <li key={m.channel} className="flex justify-between">
                        <span className="text-gray-600">{CHANNEL_LABELS[m.channel] ?? m.channel}</span>
                        <span className="tabular-nums text-gray-900">
                          {formatPrice(m.revenue)} · {formatCount(m.orders)} зам.
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
        </Panel>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 mt-4">
        <TopPanel
          title="Топ товарів за кількістю"
          rows={buildTopRows(topUnits)}
          error={topUnitsErr}
          onRetry={refresh}
        />
        <TopPanel
          title="Топ товарів за виручкою"
          rows={buildTopRows(topRevenue)}
          error={topRevenueErr}
          onRetry={refresh}
        />
      </div>


      <div className="mt-4">
        <Panel
          title="Аналітика товарів"
          hint="Пошук, сортування та пагінація виконуються на сервері"
        >
          <div className="flex flex-wrap items-end gap-3 mb-3">
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-gray-600">Пошук</span>
              <Input
                value={searchDraft}
                onChange={(e) => onSearchChange(e.target.value)}
                placeholder="Назва або артикул"
                aria-label="Пошук товарів"
                className="min-w-[220px]"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-gray-600">На сторінці</span>
              <Select
                value={q.pageSize}
                onChange={(e) => commit({ page_size: Number(e.target.value) }, true)}
                aria-label="Кількість рядків на сторінці"
                className="min-w-[90px]"
              >
                {PAGE_SIZE_OPTIONS.map((n) => (
                  <option key={n} value={n}>{n}</option>
                ))}
              </Select>
            </label>
          </div>

          {tableErr ? (
            <PanelError message={tableErr} onRetry={refresh} />
          ) : (
            <>
              {tableLoading ? (
                <PanelSkeleton label="Завантаження таблиці..." />
              ) : !table || table.items.length === 0 ? (
                <PanelEmpty
                  title="Немає товарів за вибрані умови"
                  hint={q.search ? 'Спробуйте змінити пошуковий запит' : undefined}
                />
              ) : (
                <ProductSalesTable
                  rows={table.items}
                  sort={q.sort}
                  order={q.order}
                  onSort={onSort}
                />
              )}

              {table && table.total > 0 && (
                <div className="mt-3">
                  <Pagination
                    page={q.page}
                    pages={table.total_pages}
                    total={table.total}
                    onPage={(p) => commit({ page: p })}
                    onGoToPage={(p) => commit({ page: p })}
                    pageSize={q.pageSize}
                    onPageSizeChange={(n) => commit({ page_size: n }, true)}
                    pageSizeOptions={[...PAGE_SIZE_OPTIONS]}
                  />
                </div>
              )}
            </>
          )}
        </Panel>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Refresh: run the marketplace order sync, then refetch               */
/* ------------------------------------------------------------------ */

/**
 * «Оновити статистику» performs a REAL marketplace order synchronisation and
 * only then reloads the analytics.
 *
 * Flow (the orchestration point of the whole feature):
 *
 *   click -> POST /orders/sync            (starts the existing ORDERS engine)
 *        -> poll  GET /orders/sync/status  (reads the existing sync_runs rows)
 *        -> on a terminal state, refetch every analytics endpoint
 *
 * Design notes:
 *  * The analytics API is NEVER written to; this button only reads it, and only
 *    after the sync has finished.
 *  * `busy` guards double clicks, so a second POST cannot create a second job.
 *    The backend busy guard is the real protection; this just avoids the noise.
 *  * Polling is bounded by SYNC_POLL_TIMEOUT_MS, and the interval is cleared on
 *    unmount, so navigating away never leaks a timer.
 *  * PARTIAL is treated as a distinct, warned outcome — a partial sync must not
 *    be presented as a clean success.
 *  * Existing analytics stay on screen for the whole sync; the page is never
 *    blanked back to zero.
 */
function RefreshButton({ onSynced }: { onSynced: () => void }) {
  const toast = useToast();
  const [state, setState] = useState<SyncRunState>('idle');
  const [note, setNote] = useState('');
  const runIdsRef = useRef<number[]>([]);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const startedAtRef = useRef(0);

  const stopPolling = useCallback(() => {
    if (timerRef.current) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  useEffect(() => stopPolling, [stopPolling]);

  const finish = useCallback(
    (next: SyncRunState, message: string) => {
      stopPolling();
      setState(next);
      setNote(next === 'succeeded' ? '' : message);
      toast.push(next === 'succeeded' ? 'success' : 'error', message);
      // Always reload: a PARTIAL run still imported some orders, so the numbers
      // are genuinely different from what is on screen.
      onSynced();
    },
    [stopPolling, toast, onSynced],
  );

  const poll = useCallback(
    (runIds: number[]) => {
      if (Date.now() - startedAtRef.current > SYNC_POLL_TIMEOUT_MS) {
        finish('failed', 'Синхронізація триває надто довго. Перевірте журнал замовлень.');
        return;
      }
      api
        .get<SyncStatusResponse>(SYNC_STATUS_PATH)
        .then((status) => {
          const next = reduceSyncState(status, runIds);
          if (next === 'polling') {
            setState('polling');
            const op = status.items.find((i) => i.current_operation)?.current_operation;
            if (op) setNote(op);
            timerRef.current = setTimeout(() => poll(runIds), SYNC_POLL_INTERVAL_MS);
            return;
          }
          if (next === 'idle') {
            // The runs vanished (e.g. reconciled away) — stop rather than spin.
            finish('idle', 'Синхронізацію не знайдено');
            return;
          }
          finish(next, describeSyncOutcome(status, next, runIds));
        })
        .catch((e) => finish('failed', e.message));
    },
    [finish],
  );

  const start = useCallback(() => {
    if (state === 'starting' || state === 'polling') return; // no double click
    setState('starting');
    setNote('');
    startedAtRef.current = Date.now();
    api
      .post<SyncStartResponse>(SYNC_START_PATH, { channels: SYNC_CHANNELS })
      .then((res) => {
        const runIds = (res.started || []).map((r) => r.run_id);
        runIdsRef.current = runIds;
        setState('polling');
        poll(runIds);
      })
      .catch((e) => {
        if (isBusyError(e)) {
          // A sync is already running: attach to it instead of starting another.
          setState('busy');
          poll([]);
          return;
        }
        setState('failed');
        setNote(e.message);
        toast.push('error', e.message);
      });
  }, [state, poll, toast]);

  const running = state === 'starting' || state === 'polling';
  const label = state === 'starting'
    ? 'Запуск синхронізації...'
    : state === 'polling'
      ? 'Синхронізація...'
      : state === 'busy'
        ? 'Синхронізація...'
        : 'Оновити статистику';

  return (
    <div className="flex flex-col items-end gap-1">
      <Button
        variant="secondary"
        loading={running}
        disabled={running}
        onClick={start}
        title="Запускає синхронізацію замовлень з Prom.ua та Rozetka, потім оновлює показники"
      >
        {label}
      </Button>
      {note && (
        <span
          className={`text-xs ${state === 'failed' || state === 'partial' ? 'text-red-600' : 'text-gray-500'}`}
          role="status"
        >
          {note}
        </span>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Top products                                                        */
/* ------------------------------------------------------------------ */

function TopPanel({
  title,
  rows,
  error,
  onRetry,
}: {
  title: string;
  rows: BarRow[];
  error: string;
  onRetry: () => void;
}) {
  return (
    <Panel title={title} hint="Порядок визначається сервером">
      {error ? (
        <PanelError message={error} onRetry={onRetry} />
      ) : rows === null ? (
        <PanelSkeleton label="Завантаження..." />
      ) : (
        <BarList rows={rows} emptyTitle="Немає продажів за вибраний період" />
      )}
    </Panel>
  );
}


/* ------------------------------------------------------------------ */
/* Product sales grid                                                  */
/* ------------------------------------------------------------------ */

type Column = { key: ProductSortKey; label: string; align?: 'right' };

const COLUMNS: Column[] = [
  { key: 'name', label: 'Товар' },
  { key: 'orders', label: 'Замовлення', align: 'right' },
  { key: 'units', label: 'Продано', align: 'right' },
  { key: 'revenue', label: 'Виручка', align: 'right' },
  { key: 'website_revenue', label: 'Сайт' },
  { key: 'prom_revenue', label: 'Prom.ua' },
  { key: 'rozetka_revenue', label: 'Rozetka' },
];

/** Sortable header mirroring the existing products table (aria-sort + ↑/↓/↕). */
function SortableTh({
  label, sortKey, active, order, onSort, align = 'left',
}: {
  label: string;
  sortKey: ProductSortKey;
  active: boolean;
  order: 'asc' | 'desc';
  onSort: (k: ProductSortKey) => void;
  align?: 'left' | 'right';
}) {
  return (
    <th
      scope="col"
      aria-sort={active ? (order === 'asc' ? 'ascending' : 'descending') : 'none'}
      className={`px-3 py-2.5 font-medium ${align === 'right' ? 'text-right' : 'text-left'}`}
    >
      <button
        type="button"
        onClick={() => onSort(sortKey)}
        title={`Сортувати за «${label}»`}
        className={`inline-flex items-center gap-1 uppercase tracking-wide transition-colors ${
          active ? 'text-blue-600' : 'text-gray-500 hover:text-gray-900'
        }`}
      >
        <span>{label}</span>
        <span aria-hidden>{active ? (order === 'asc' ? '↑' : '↓') : '↕'}</span>
      </button>
    </th>
  );
}

/**
 * Detailed product grid.
 *
 * Every cell is rendered straight from the API row — the component never sorts,
 * filters or aggregates. The three channel columns collapse orders/units/
 * revenue into one compact line each ("12 зам. · 15 шт. · ₴24 500") so the
 * primary metrics stay readable instead of the table becoming 15 columns wide.
 */
function ProductSalesTable({
  rows,
  sort,
  order,
  onSort,
}: {
  rows: ProductSalesRow[];
  sort: ProductSortKey | '';
  order: 'asc' | 'desc';
  onSort: (k: ProductSortKey) => void;
}) {
  return (
    <Table
      tableClassName="min-w-[900px]"
      head={
        <tr>
          {COLUMNS.map((c) => (
            <SortableTh
              key={c.key}
              label={c.label}
              sortKey={c.key}
              active={sort === c.key}
              order={order}
              onSort={onSort}
              align={c.align}
            />
          ))}
        </tr>
      }
    >
      {rows.map((r) => (
        <tr key={r.product_id} className="hover:bg-gray-50">
          <Td>
            <div className="font-medium text-gray-900">{r.product_name}</div>
            {r.product_sku && <div className="text-xs text-gray-400">{r.product_sku}</div>}
          </Td>
          <Td className="text-right tabular-nums">{formatCount(r.orders)}</Td>
          <Td className="text-right tabular-nums">{formatCount(r.units)}</Td>
          <Td className="text-right tabular-nums font-medium">{formatPrice(r.revenue)}</Td>
          <Td className="text-xs text-gray-600">
            {formatChannelCell(r.website_orders, r.website_units, r.website_revenue, formatPrice)}
          </Td>
          <Td className="text-xs text-gray-600">
            {formatChannelCell(r.prom_orders, r.prom_units, r.prom_revenue, formatPrice)}
          </Td>
          <Td className="text-xs text-gray-600">
            {formatChannelCell(r.rozetka_orders, r.rozetka_units, r.rozetka_revenue, formatPrice)}
          </Td>
        </tr>
      ))}
    </Table>
  );
}
