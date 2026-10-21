'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { api, qs } from '@/lib/api';
import { formatDateTime, IMPORT_STATUS_LABELS, importStatusTone } from '@/lib/format';
import { resolveImportProgress, ContentProgressBlock } from '@/lib/importProgress';
import { PageHeader, Button, Table, Th, Td, Badge, LoadingState, ErrorState, useToast, ConfirmDialog } from '@/components/ui';

type Supplier = {
  id: number; code: string; name: string; enabled: boolean;
  products_count: number; categories_count: number; attributes_count: number;
  imports_count: number; last_import_at: string | null;
};
type Detail = Supplier & { config?: Record<string, unknown> | null };
type Job = {
  id: number; supplier_id: number; supplier_name: string | null;
  import_type: string; status: string;
  started_at: string | null; finished_at: string | null; created_at: string;
  stats?: Record<string, unknown> | null; error_details?: unknown;
};
type ImportLog = { id: number; level: string; message: string; item_ref: string | null; created_at: string };
type ImportProgress = {
  id: number; status: string; supplier_name: string | null; supplier_code: string | null;
  current_stage: string | null; current_item?: string | null; started_at: string | null; finished_at: string | null;
  total_count?: number; processed_count?: number; created_count?: number;
  updated_count?: number; failed_count?: number;
  progress?: {
    stage: string; total: number; processed: number; created: number; updated: number;
    skipped: number; failed: number; message: string;
    content?: Record<string, unknown>;
    price?: { total?: number; processed?: number; updated?: number };
  } | null;
  stats?: Record<string, unknown> | null;
  error_details?: { error: string } | null;
  logs: ImportLog[];
};

type SystemIntegration = {
  code: string;
  name: string;
  id: number | null;
  enabled: boolean;
  present_in_db: boolean;
};

const TYPE_LABELS: Record<string, string> = { full: 'Повний', prices: 'Ціни', stock: 'Залишки' };
const nf = new Intl.NumberFormat('uk-UA');

const normStatus = (s: string): string => (s || '').toLowerCase();

const LEVEL_COLORS: Record<string, string> = {
  INFO: 'text-gray-600',
  WARNING: 'text-yellow-700',
  ERROR: 'text-red-600',
  SUCCESS: 'text-green-600',
};

const LEVEL_BADGES: Record<string, string> = {
  INFO: '[INFO]',
  WARNING: '[WARN]',
  ERROR: '[ERROR]',
  SUCCESS: '[OK]',
};

function formatTime(ts: string): string {
  try { return new Date(ts).toLocaleTimeString('uk-UA', { hour: '2-digit', minute: '2-digit', second: '2-digit' }); }
  catch { return ''; }
}

export default function SuppliersPage() {
  const toast = useToast();
  const [integrations, setIntegrations] = useState<SystemIntegration[]>([]);
  const [integrationsLoading, setIntegrationsLoading] = useState(true);
  const [activeCode, setActiveCode] = useState('itlink');
  const [suppliers, setSuppliers] = useState<Record<string, Detail>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const [jobs, setJobs] = useState<Job[]>([]);
  const [jobsLoading, setJobsLoading] = useState(true);
  const [jobsTick, setJobsTick] = useState(0);

  const [runningAction, setRunningAction] = useState<string | null>(null);
  const [showToggleConfirm, setShowToggleConfirm] = useState(false);

  // Live import monitor
  const [activeJobId, setActiveJobId] = useState<number | null>(null);
  const [importProgress, setImportProgress] = useState<ImportProgress | null>(null);
  const [importPollTick, setImportPollTick] = useState(0);
  const [importStarted, setImportStarted] = useState(false);
  const consoleRef = useRef<HTMLDivElement>(null);
  const [autoScroll, setAutoScroll] = useState(true);

  const active = suppliers[activeCode];

  // Load system integrations once on mount (stable dep array — do not add activeCode here).
  useEffect(() => {
    let cancelled = false;
    setIntegrationsLoading(true);
    api.get<{ items: SystemIntegration[] }>('/suppliers/system-integrations')
      .then((d) => {
        if (cancelled) return;
        const items = d.items || [];
        setIntegrations(items);
        setActiveCode((cur) => {
          if (items.length && !items.some((x) => x.code === cur)) return items[0].code;
          return cur;
        });
      })
      .catch(() => { if (!cancelled) setIntegrations([]); })
      .finally(() => { if (!cancelled) setIntegrationsLoading(false); });
    return () => { cancelled = true; };
  }, []);

  const loadSupplier = useCallback(async (code: string) => {
    try {
      const list = await api.get<{ items: Supplier[] }>('/suppliers' + qs({ per_page: 100 }));
      const found = (list.items || []).find((s) => s.code === code);
      if (!found) throw new Error('Постачальника не знайдено. Зверніться до адміністратора.');
      const d = await api.get<Detail>(`/suppliers/${found.id}`);
      setSuppliers((prev) => ({ ...prev, [code]: d }));
      setError('');
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { loadSupplier(activeCode); }, [activeCode, loadSupplier]);

  const supplierId = active?.id;
  useEffect(() => {
    if (!supplierId) return;
    let cancelled = false;
    setJobsLoading(true);
    api.get<{ items: Job[] }>('/imports/jobs' + qs({ supplier_id: supplierId, per_page: 10 }))
      .then((d) => { if (!cancelled) setJobs(d.items || []); })
      .catch(() => { if (!cancelled) setJobs([]); })
      .finally(() => { if (!cancelled) setJobsLoading(false); });
    return () => { cancelled = true; };
  }, [supplierId, jobsTick]);

  const hasActiveJob = jobs.some((j) => ['queued', 'running'].includes(normStatus(j.status)));
  useEffect(() => {
    if (!hasActiveJob) return;
    const t = setInterval(() => setJobsTick((x) => x + 1), 4000);
    return () => clearInterval(t);
  }, [hasActiveJob]);

  // Poll import progress
  useEffect(() => {
    if (!activeJobId || !importStarted) return;
    let cancelled = false;
    api.get<ImportProgress>(`/imports/jobs/${activeJobId}/progress`)
      .then((d) => { if (!cancelled) setImportProgress(d); })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [activeJobId, importPollTick, importStarted]);

  // Auto-poll every 3s while running
  useEffect(() => {
    if (!importProgress || ['SUCCEEDED', 'FAILED', 'STALE', 'CANCELLED', 'ABORTED'].includes(importProgress.status)) {
      return;
    }
    const t = setInterval(() => setImportPollTick((x) => x + 1), 3000);
    return () => clearInterval(t);
  }, [importProgress]);

  // Auto-scroll console
  useEffect(() => {
    if (autoScroll && consoleRef.current) {
      consoleRef.current.scrollTop = consoleRef.current.scrollHeight;
    }
  }, [importProgress?.logs, autoScroll]);

  const startImport = async () => {
    if (!active) return;
    setRunningAction('full');
    try {
      const res = await api.post<{ ok: boolean; job_id: number; detail: string }>('/imports/start', {
        supplier_code: active.code,
        import_type: 'full',
      });
      toast.push('success', res.detail || 'Імпорт запущено');
      setActiveJobId(res.job_id);
      setImportStarted(true);
      setImportProgress(null);
      setImportPollTick((x) => x + 1);
    } catch (e: unknown) {
      toast.push('error', (e as Error).message);
    } finally {
      setRunningAction(null);
    }
  };

  const toggleSupplierEnabled = async () => {
    if (!active) return;
    // Open confirmation dialog instead of toggling immediately
    setShowToggleConfirm(true);
  };

  const confirmToggleSupplierEnabled = async () => {
    if (!active) return;
    setShowToggleConfirm(false);
    const newEnabled = !active.enabled;
    try {
      await api.put(`/suppliers/${active.id}/enabled`, { enabled: newEnabled });
      // Reload the supplier to refresh the state
      setSuppliers((prev) => ({
        ...prev,
        [active.code]: { ...prev[active.code], enabled: newEnabled },
      }));
      toast.push('success', newEnabled ? 'Постачальника увімкнено' : 'Постачальника вимкнено');
    } catch (e: unknown) {
      toast.push('error', (e as Error).message);
    }
  };

  const progress = importProgress?.progress;
  const isRunning = importProgress?.status === 'RUNNING' || importProgress?.status === 'QUEUED';
  const isDone = importProgress?.status === 'SUCCEEDED';
  const isFailed = importProgress?.status === 'FAILED';
  const isTerminal = !isRunning && !!importProgress?.status;
  const liveProg = importProgress
    ? resolveImportProgress({
        status: (importProgress.status || '').toLowerCase(),
        current_stage: importProgress.current_stage,
        current_item: importProgress.current_item,
        total_count: importProgress.total_count,
        processed_count: importProgress.processed_count,
        progress: importProgress.progress,
      })
    : null;
  const priceSnap = importProgress?.progress?.price;
  const priceProcessed = (liveProg?.kind === 'content' ? priceSnap?.processed : undefined)
    ?? importProgress?.processed_count
    ?? 0;
  const priceTotal = (liveProg?.kind === 'content' ? priceSnap?.total : undefined)
    ?? importProgress?.total_count
    ?? 0;
  const content = importProgress?.stats?.content as ContentProgressBlock | undefined;

  const logLines = importProgress?.logs || [];

  return (
    <div>
      <PageHeader title="Постачальники" />
      <p className="text-xs text-gray-400 mb-4">
        Постачальники — фіксовані системні інтеграції, визначені в коді. Створення та видалення непередбачені.
      </p>

      <div className="flex gap-1 mb-4 border-b border-gray-200 flex-wrap">
        {integrationsLoading && <span className="text-sm text-gray-400 px-2 py-2">Завантаження інтеграцій...</span>}
        {!integrationsLoading && integrations.map((s) => (
          <button key={s.code} onClick={() => { setActiveCode(s.code); setActiveJobId(null); setImportProgress(null); setImportStarted(false); }}
            className={`px-4 py-2 text-sm font-medium border-b-2 -mb-px transition ${
              activeCode === s.code ? 'border-blue-600 text-blue-600' : 'border-transparent text-gray-500 hover:text-gray-800'
            }`}
            title={s.present_in_db ? undefined : 'Запис у БД відсутній — застосуйте міграції'}
          >
            {s.name}
            {!s.present_in_db && <span className="ml-1 text-amber-600">*</span>}
          </button>
        ))}
      </div>

      {error && <ErrorState message={error} onRetry={() => { setLoading(true); loadSupplier(activeCode); }} />}
      {!error && loading && !active && <LoadingState label="Завантаження постачальника..." />}
      {!error && !loading && active && (
        <>
        <div className="space-y-6">
          {/* Info card */}
          <div className="bg-white border border-gray-200 rounded-lg p-5">
            <div className="flex items-center justify-between gap-3 flex-wrap mb-3">
              <h3 className="font-semibold text-gray-900">{active.name}</h3>
              <div className="flex items-center gap-2">
                <button type="button" onClick={toggleSupplierEnabled}
                  className={`inline-flex items-center gap-1.5 px-3 py-1 text-sm font-medium rounded-full border transition ${
                    active.enabled
                      ? 'bg-green-50 text-green-700 border-green-200 hover:bg-green-100'
                      : 'bg-gray-50 text-gray-500 border-gray-200 hover:bg-gray-100'
                  }`}
                  title={active.enabled ? 'Натисніть щоб вимкнути' : 'Натисніть щоб увімкнути'}
                >
                  <span className={`w-2 h-2 rounded-full ${active.enabled ? 'bg-green-500' : 'bg-gray-300'}`} />
                  {active.enabled ? 'Увімкнено' : 'Вимкнений'}
                </button>
                <Badge tone="blue">Системна інтеграція</Badge>
              </div>
            </div>
            <div className="grid grid-cols-2 md:grid-cols-5 gap-3 text-sm">
              <div><span className="text-gray-500">Код:</span> <span className="font-mono text-xs">{active.code}</span></div>
              <div><span className="text-gray-500">Товарів:</span> {active.products_count}</div>
              <div><span className="text-gray-500">Категорій:</span> {active.categories_count}</div>
              <div><span className="text-gray-500">Атрибутів:</span> {active.attributes_count}</div>
              <div><span className="text-gray-500">Останній імпорт:</span> {formatDateTime(active.last_import_at)}</div>
            </div>
          </div>

          {/* Import actions */}
          <section>
            <h3 className="text-sm font-semibold text-gray-500 uppercase tracking-wide mb-2">Імпорт</h3>
            <div className="bg-white border border-gray-200 rounded-lg p-4 flex flex-wrap gap-2 items-center">
              <Button
                loading={runningAction === 'full'}
                disabled={runningAction !== null || isRunning}
                onClick={startImport}
              >
                Імпортувати товари
              </Button>
              {isRunning && (
                <span className="text-xs text-blue-700 bg-blue-50 border border-blue-200 rounded px-2 py-1">
                  Імпорт виконується...
                </span>
              )}
              {!active.enabled && (
                <span className="text-xs text-yellow-700 bg-yellow-50 border border-yellow-100 rounded px-2 py-1">
                  Постачальника вимкнено — усі товари будуть позначені як немає в наявності.
                </span>
              )}
            </div>
          </section>

          {/* Live import monitor */}
          {importStarted && importProgress && (
            <section>
              <div className={`border rounded-lg p-5 ${
                isRunning ? 'bg-blue-50 border-blue-200' :
                isDone ? 'bg-green-50 border-green-200' :
                isFailed ? 'bg-red-50 border-red-200' : 'bg-white border-gray-200'
              }`}>
                {/* Header */}
                <div className="flex items-center gap-2 mb-4">
                  <h3 className="font-semibold text-gray-900">
                    {active.name} — Імпорт товарів
                  </h3>
                  {isRunning && <Badge tone="blue">Виконується</Badge>}
                  {isDone && <Badge tone="green">Завершено</Badge>}
                  {isFailed && <Badge tone="red">Помилка</Badge>}
                </div>

                {/* Price pass progress (content pass uses separate counters). */}
                {isRunning && liveProg?.kind === 'price' && liveProg.total > 0 && (
                  <div className="mb-4">
                    <div className="flex justify-between text-xs text-gray-500 mb-1">
                      <span>Ціни: {nf.format(liveProg.processed)} / {nf.format(liveProg.total)}</span>
                      {liveProg.percent != null && <span>{liveProg.percent}%</span>}
                    </div>
                    <div className="w-full bg-gray-200 rounded-full h-3">
                      <div
                        className="h-3 rounded-full transition-all duration-500 bg-blue-500"
                        style={{ width: `${liveProg.percent ?? 0}%` }}
                      />
                    </div>
                  </div>
                )}

                {isRunning && liveProg?.kind === 'content' && (
                  <div className="mb-4 rounded-lg border border-blue-200 bg-blue-50 p-3 text-sm">
                    <div className="font-medium text-blue-800">Контент-імпорт (характеристики)</div>
                    <div className="text-xs text-blue-700 mt-1 space-y-0.5">
                      {liveProg.page != null && <div>сторінка {nf.format(liveProg.page)}</div>}
                      {liveProg.pagesFetched != null && (
                        <div>оброблено сторінок: {nf.format(liveProg.pagesFetched)}</div>
                      )}
                      {liveProg.matched != null && (
                        <div>знайдено в каталозі: {nf.format(liveProg.matched)}</div>
                      )}
                      {liveProg.attributesWritten != null && (
                        <div>записано атрибутів: {nf.format(liveProg.attributesWritten)}</div>
                      )}
                    </div>
                  </div>
                )}

                {/* Counters: job columns hold the price-pass totals after completion. */}
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4 text-sm">
                  <div>
                    <span className="text-gray-500">Оброблено (ціни):</span>
                    <span className="font-medium ml-1">
                      {nf.format(priceProcessed)}
                      {priceTotal > 0 && <> / {nf.format(priceTotal)}</>}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">Створено:</span>
                    <span className="font-medium ml-1 text-green-700">{nf.format(importProgress.created_count ?? 0)}</span>
                  </div>
                  <div>
                    <span className="text-gray-500">Оновлено:</span>
                    <span className="font-medium ml-1 text-blue-700">{nf.format(importProgress.updated_count ?? 0)}</span>
                  </div>
                  <div>
                    <span className="text-gray-500">Помилок:</span>
                    <span className="font-medium ml-1 text-red-700">{nf.format(importProgress.failed_count ?? 0)}</span>
                  </div>
                </div>

                {/* Stage */}
                {progress?.message && (
                  <p className="text-xs text-gray-600 mb-3">{progress.message}</p>
                )}

                {/* Failure reason */}
                {isFailed && importProgress.error_details && (
                  <div className="mb-3 p-3 bg-red-50 border border-red-200 rounded text-sm text-red-700">
                    <strong>Причина:</strong><br />
                    {importProgress.error_details.error}
                  </div>
                )}

                {isDone && content && (
                  <div className="mb-3 p-3 bg-green-50 border border-green-200 rounded text-sm text-green-900">
                    <strong>Контент-імпорт:</strong>{' '}
                    товарів оновлено {nf.format(Number(content?.products_updated) || 0)},{' '}
                    атрибутів записано {nf.format(Number(content?.attributes_written) || 0)}
                  </div>
                )}

                {/* Link to full report on terminal state */}
                {isTerminal && importProgress && (
                  <div className="mt-3">
                    <Link
                      href={`/imports/${importProgress.id}`}
                      className="inline-flex items-center gap-2 px-4 py-2 text-sm font-medium rounded-md transition bg-blue-600 text-white hover:bg-blue-700"
                    >
                      📋 Переглянути повний звіт
                    </Link>
                  </div>
                )}
              </div>

              {/* Console log panel */}
              <div className="mt-3 border border-gray-200 rounded-lg bg-white">
                <div className="flex items-center justify-between px-4 py-2 border-b border-gray-200 text-xs text-gray-500">
                  <span>Консоль імпорту</span>
                  <button
                    type="button"
                    onClick={() => setAutoScroll(!autoScroll)}
                    className={`text-xs underline ${autoScroll ? 'text-blue-600' : 'text-gray-400'}`}
                  >
                    {autoScroll ? 'Автопрокрутка: Увімкн.' : 'Автопрокрутка: Вимкн.'}
                  </button>
                </div>
                <div
                  ref={consoleRef}
                  className="overflow-y-auto max-h-80 p-3 font-mono text-xs leading-5"
                  onScroll={(e) => {
                    const el = e.currentTarget;
                    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
                    setAutoScroll(atBottom);
                  }}
                >
                  {logLines.length === 0 && importStarted && (
                    <p className="text-gray-400">Очікування логів...</p>
                  )}
                  {logLines.map((log) => (
                    <div key={log.id} className={`${LEVEL_COLORS[log.level] || 'text-gray-600'}`}>
                      <span className="text-gray-400">[{formatTime(log.created_at)}]</span>{' '}
                      <span className="font-medium">{LEVEL_BADGES[log.level] || log.level}</span>{' '}
                      <span>{log.message}</span>
                    </div>
                  ))}
                </div>
              </div>
            </section>
          )}

          {/* Recent imports */}
          <section>
            <h3 className="text-sm font-semibold text-gray-500 uppercase tracking-wide mb-2">
              Останні імпорти
            </h3>
            {jobsLoading && !jobs.length ? (
              <LoadingState label="Завантаження імпортів..." />
            ) : jobs.length === 0 ? (
              <p className="text-xs text-gray-400">Імпортів для цього постачальника ще не було.</p>
            ) : (
              <Table head={<tr><Th>#</Th><Th>Тип</Th><Th>Статус</Th><Th>Створено</Th><Th>Завершено</Th><Th>Звіт</Th></tr>}>
                {jobs.map((j) => {
                  const status = normStatus(j.status);
                  return (
                    <tr key={j.id} className="hover:bg-gray-50">
                      <Td className="font-mono text-xs">{j.id}</Td>
                      <Td className="text-sm">{TYPE_LABELS[j.import_type] || j.import_type}</Td>
                      <Td>
                        <Badge tone={importStatusTone(status)}>
                          {IMPORT_STATUS_LABELS[status] || j.status}
                        </Badge>
                      </Td>
                      <Td className="whitespace-nowrap text-xs text-gray-500">{formatDateTime(j.created_at)}</Td>
                      <Td className="whitespace-nowrap text-xs text-gray-500">{formatDateTime(j.finished_at)}</Td>
                      <Td>
                        <Link href={`/imports/${j.id}`} className="text-blue-600 hover:underline text-sm whitespace-nowrap">
                          📋 Звіт
                        </Link>
                      </Td>
                    </tr>
                  );
                })}
              </Table>
            )}
          </section>
        </div>
<ConfirmDialog
        open={showToggleConfirm}
        title={active?.enabled ? 'Вимкнути постачальника' : 'Увімкнути постачальника'}
        message={
          active?.enabled
            ? `При вимкненні постачальника "${active?.name}" усі його товари при наступному імпорті будуть позначені як "немає в наявності". Продовжити?`
            : `Увімкнути постачальника "${active?.name}"? Товари імпортуватимуться зі звичайним статусом наявності.`
        }
        confirmLabel={active?.enabled ? 'Вимкнути' : 'Увімкнути'}
        danger={active?.enabled}
        onConfirm={confirmToggleSupplierEnabled}
        onCancel={() => setShowToggleConfirm(false)}
      />
      </>
      )}
    </div>
  );
}
