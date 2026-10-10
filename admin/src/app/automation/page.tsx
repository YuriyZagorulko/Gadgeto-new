'use client';

import { Fragment, useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import { api, qs } from '@/lib/api';
import {
  PageHeader, Button, Table, Th, Td, Badge, Input, Modal,
  Pagination, ErrorState, EmptyState, useToast, ConfirmDialog,
} from '@/components/ui';

/* Convenient presets only — the actual interval is stored in the backend
   DB settings (`catalog_sync_interval_hours`) and the scheduler reads it
   from there on every hourly tick. */
const INTERVAL_PRESETS = [1, 2, 4, 6, 8, 12, 24, 48, 72];
const MAX_INTERVAL_HOURS = 8760;

/* ── date helpers ───────────────────────────────────────────────────────────
   Backend timestamps come in TWO shapes: tz-aware UTC ISO strings from
   computed fields ("2026-09-02T04:00:00+00:00") and NAIVE strings from DB
   columns ("2026-09-02T04:00:00"), which are stored in the database session
   timezone (Europe/Kyiv) — the same convention the rest of the admin uses
   (`new Date(value)` → shown as wall-clock time).  Never blindly append
   'Z' to naive strings: that shifts them by the tz offset. */
function parseDbDate(value?: string | null): Date | null {
  if (!value) return null;
  const d = new Date(value);
  return isNaN(d.getTime()) ? null : d;
}

function fmtDateTime(d: Date | null): string {
  if (!d) return '—';
  const p = (n: number) => String(n).padStart(2, '0');
  return `${p(d.getDate())}.${p(d.getMonth() + 1)}.${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function fmtShortDateTime(value?: string | null): string {
  const d = parseDbDate(value);
  return d ? d.toLocaleString('uk-UA', {
    hour: '2-digit', minute: '2-digit', day: 'numeric', month: 'short',
  }) : '—';
}

/* ── Ukrainian pluralization for the interval label ── */
function hoursWord(h: number): string {
  const m10 = h % 10, m100 = h % 100;
  if (m10 === 1 && m100 !== 11) return 'година';
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return 'години';
  return 'годин';
}

function intervalLabel(h: number): string {
  return h === 1 ? 'Кожну годину' : `Кожні ${h} ${hoursWord(h)}`;
}

type ChannelExportResult = {
  channel: string;
  name?: string;
  status?: string;
  run_id?: number;
  error?: string;
  started_at?: string | null;
  finished_at?: string | null;
  import_id?: string | number | null;
  merchant_processing?: string | null;
  feed_url?: string | null;
};

type AutomationStatus = {
  enabled: boolean;
  interval_hours: number;
  suppliers: Array<{ code: string; name: string; enabled: boolean }>;
  channels: Array<{ code: string; name: string; enabled: boolean }>;
  current_run: {
    id: number; status: string; trigger: string;
    started_at: string | null; finished_at: string | null;
    progress_json: string | null;
    suppliers: Array<{ code: string; name: string; status?: string; error?: string; }>;
    exports: Array<ChannelExportResult>;
    logs: Array<{ level: string; message: string; created_at: string; }>;
  } | null;
  last_run: {
    id: number; status: string; trigger: string;
    started_at: string | null; finished_at: string | null;
    progress_json: string | null;
    error_details_json: string | null;
    suppliers: Array<{ code: string; name: string; status?: string; error?: string; }>;
    exports: Array<ChannelExportResult>;
  } | null;
  next_run_at: string | null;
  lock: {
    locked: boolean | null;
    ttl?: number | null;
    run_id?: string | null;
    available?: boolean;   // false → Redis unreachable (separate UI state)
    error?: string | null;
  } | null;
};

type AutomationHistoryItem = {
  id: number; status: string; trigger: string;
  started_at: string | null; finished_at: string | null;
  suppliers: Array<{ code: string; name: string; status?: string; error?: string; }>;
  exports: Array<ChannelExportResult>;
  error_details_json: string | null;
  progress_json: string | null;
};
function ErrorDetailBlock({ errorDetailsJson, progressJson }: { errorDetailsJson: string | null; progressJson: string | null }) {
  let errorDetails: any = null;
  let progress: any = null;
  try { if (errorDetailsJson) errorDetails = JSON.parse(errorDetailsJson); } catch {}
  try { if (progressJson) progress = JSON.parse(progressJson); } catch {}

  const errors: Array<{ from: string; message: string }> = [];

  // Collect from error_details_json (structured error details)
  if (errorDetails) {
    if (errorDetails.reason) {
      errors.push({ from: 'Система', message: String(errorDetails.reason) });
    }
    if (errorDetails.policy) {
      errors.push({ from: 'Політика', message: String(errorDetails.policy) });
    }
    if (errorDetails.type) {
      errors.push({ from: errorDetails.type, message: String(errorDetails.message || '') });
    }
    if (Array.isArray(errorDetails.failed_suppliers)) {
      errorDetails.failed_suppliers.forEach((f: any) => {
        errors.push({ from: `Постачальник: ${f.supplier}`, message: String(f.error || 'Помилка') });
      });
    }
  }

  // Collect from progress_json (export-level error details)
  if (progress) {
    if (progress.error_details) {
      const ed = progress.error_details;
      const fromStr = ed.last_sku ? `Товар ${ed.last_sku}` : 'Експорт';
      errors.push({ from: `${fromStr} (${ed.type || 'Помилка'})`, message: String(ed.message || '') });
    }
  }

  if (errors.length === 0) return null;

  return (
    <div className="mt-3">
      <div className="font-medium text-gray-500 mb-1">Помилки:</div>
      {errors.map((e, i) => (
        <div key={i} className="pl-4 mb-1">
          <div className="text-red-600 font-medium">{e.from}</div>
          <div className="text-red-500 break-words">{e.message}</div>
        </div>
      ))}
    </div>
  );
}

function AutomationPanel() {
  const toast = useToast();
  const [statusData, setStatusData] = useState<AutomationStatus | null>(null);
  const [error, setError] = useState('');
  const [toggling, setToggling] = useState(false);
  const [launchingSync, setLaunchingSync] = useState(false);
  const [historyItems, setHistoryItems] = useState<AutomationHistoryItem[]>([]);
  const [historyPage, setHistoryPage] = useState(1);
  const [historyTotal, setHistoryTotal] = useState(0);
  const [expandedRun, setExpandedRun] = useState<number | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<{ ids: number[]; count: number } | null>(null);
  // interval editor
  const [intervalModalOpen, setIntervalModalOpen] = useState(false);
  const [intervalDraft, setIntervalDraft] = useState(4);
  const [customMode, setCustomMode] = useState(false);
  const [customValue, setCustomValue] = useState('');
  const [savingInterval, setSavingInterval] = useState(false);
  // supplier / export-platform selection for the automated sync
  const [supplierDraft, setSupplierDraft] = useState<Record<string, boolean>>({});
  const [channelDraft, setChannelDraft] = useState<Record<string, boolean>>({});
  const [savingSuppliers, setSavingSuppliers] = useState(false);
  const [savingChannels, setSavingChannels] = useState(false);

  const loadStatus = useCallback(async () => {
    try {
      const d = await api.get<AutomationStatus>('/automation/status');
      setStatusData(d);
      setError('');
    } catch (e: unknown) {
      setError((e as Error).message);
    }
  }, []);

  const loadHistory = useCallback(async () => {
    try {
      const d = await api.get<{ items: AutomationHistoryItem[]; total: number }>(
        '/automation/history' + qs({ page: historyPage, per_page: 10 })
      );
      setHistoryItems(d.items || []);
      setHistoryTotal(d.total || 0);
    } catch { /* ignore */ }
  }, [historyPage]);

  useEffect(() => { loadStatus(); }, [loadStatus]);
  useEffect(() => { loadHistory(); }, [loadHistory]);

  // Keep the selection drafts in sync with the loaded status.  The backend
  // exposes the raw `enabled` / `is_enabled` column values, so the checkboxes
  // always mirror the single stored source of truth.
  useEffect(() => {
    if (!statusData) return;
    setSupplierDraft(Object.fromEntries(
      (statusData.suppliers || []).map((s) => [s.code, s.enabled]),
    ));
    setChannelDraft(Object.fromEntries(
      (statusData.channels || []).map((c) => [c.code, c.enabled]),
    ));
  }, [statusData]);

  const hasActive = statusData?.current_run?.status === 'RUNNING';
  useEffect(() => {
    if (!hasActive) return;
    const t = setInterval(loadStatus, 5000);
    return () => clearInterval(t);
  }, [hasActive, loadStatus]);

  const toggleAutomation = async () => {
    setToggling(true);
    try {
      if (statusData?.enabled) {
        await api.post('/automation/disable');
        toast.push('success', 'Автоматизацію вимкнено');
      } else {
        await api.post('/automation/enable');
        toast.push('success', 'Автоматизацію увімкнено');
      }
      loadStatus();
    } catch (e: unknown) {
      toast.push('error', (e as Error).message);
    } finally {
      setToggling(false);
    }
  };

  const saveSupplierSelection = async () => {
    setSavingSuppliers(true);
    try {
      const codes = Object.entries(supplierDraft)
        .filter(([, checked]) => checked)
        .map(([code]) => code);
      await api.put('/automation/suppliers', { supplier_codes: codes });
      toast.push('success', 'Постачальників для автоматичного імпорту збережено');
      loadStatus();
    } catch (e: unknown) {
      toast.push('error', (e as Error).message);
    } finally {
      setSavingSuppliers(false);
    }
  };

  const saveChannelSelection = async () => {
    setSavingChannels(true);
    try {
      const codes = Object.entries(channelDraft)
        .filter(([, checked]) => checked)
        .map(([code]) => code);
      await api.put('/automation/channels', { channel_codes: codes });
      toast.push('success', 'Платформи для автоматичного експорту збережено');
      loadStatus();
    } catch (e: unknown) {
      toast.push('error', (e as Error).message);
    } finally {
      setSavingChannels(false);
    }
  };

  const openIntervalModal = () => {
    const current = statusData?.interval_hours ?? 4;
    if (INTERVAL_PRESETS.includes(current)) {
      setCustomMode(false);
      setCustomValue('');
    } else {
      setCustomMode(true);
      setCustomValue(String(current));
    }
    setIntervalDraft(current);
    setIntervalModalOpen(true);
  };

  const parsedCustom = Number(customValue);
  const customInvalid = customMode && (
    customValue.trim() === '' || !Number.isInteger(parsedCustom)
    || parsedCustom < 1 || parsedCustom > MAX_INTERVAL_HOURS
  );

  const saveInterval = async () => {
    const value = customMode ? parsedCustom : intervalDraft;
    if (!Number.isInteger(value) || value < 1 || value > MAX_INTERVAL_HOURS) {
      toast.push('error', `Введіть додатне ціле число годин (1–${MAX_INTERVAL_HOURS})`);
      return;
    }
    setSavingInterval(true);
    try {
      await api.post('/automation/interval', { interval_hours: value });
      toast.push('success', intervalLabel(value) + ' — збережено');
      setIntervalModalOpen(false);
      loadStatus(); // refresh: status + recalculated next_run_at
    } catch (e: unknown) {
      toast.push('error', (e as Error).message);
    } finally {
      setSavingInterval(false);
    }
  };

  const startSync = async () => {
    setLaunchingSync(true);
    try {
      const res = await api.post<{ detail: string; run_id?: number }>('/automation/run');
      toast.push('success', res.detail || 'Синхронізацію запущено');
      loadStatus();
    } catch (e: unknown) {
      toast.push('error', (e as Error).message);
    } finally {
      setLaunchingSync(false);
    }
  };

  const handleDelete = async (ids: number[], count: number) => {
    try {
      if (count === 1 && ids.length === 1) {
        const res = await api.delete<{ ok: boolean; detail: string }>(`/automation/history/${ids[0]}`);
        toast.push('success', res.detail || 'Запис історії видалено');
      } else {
        const res = await api.post<{ detail: string; deleted: number; skipped: number }>(
          '/automation/history/bulk-delete',
          { ids },
        );
        toast.push('success', res.detail || 'Записи історії видалено');
      }
      setConfirmDelete(null);
      loadHistory();
    } catch (e: unknown) {
      toast.push('error', (e as Error).message);
    }
  };

  const statusLabel = statusData?.enabled ? 'Увімкнена' : 'Вимкнена';
  const statusColor = statusData?.enabled ? 'text-green-600' : 'text-gray-400';
  const intervalText = statusData?.interval_hours
    ? intervalLabel(statusData.interval_hours)
    : '—';

  // Next run comes tz-aware from the backend; parseDbDate keeps it safe.
  const nextRunStr = fmtDateTime(parseDbDate(statusData?.next_run_at));

  // Lock display: Redis unreachable is its OWN state — never shown as "Вільно".
  const lockDisplay = !statusData
    ? { label: '—', cls: 'text-gray-400' }
    : statusData.lock?.available === false
      ? { label: 'Redis недоступний', cls: 'text-red-600' }
      : statusData.lock?.locked
        ? { label: 'Зайнято', cls: 'text-amber-600' }
        : { label: 'Вільно', cls: 'text-green-600' };

  return (
    <div className="space-y-6">
      {/* ── Status card */}
      <div className="bg-white border border-gray-200 rounded-lg p-5">
        <div className="flex items-start justify-between gap-4 flex-wrap mb-4">
          <div>
            <h3 className="font-semibold text-gray-900">Автоматизація</h3>
            <p className={`text-sm font-medium ${statusColor}`}>{statusLabel}</p>
          </div>
          <div className="flex gap-2 flex-wrap">
            {statusData?.enabled ? (
              <>
                <Button variant="secondary" size="sm" onClick={openIntervalModal}>
                  Редагувати
                </Button>
                <Button variant="primary" size="sm"
                  disabled={launchingSync || hasActive} onClick={startSync}>
                  {launchingSync ? 'Запуск...' : 'Запустити зараз'}
                </Button>
                <Button variant="secondary" size="sm"
                  disabled={toggling} onClick={toggleAutomation}>
                  Вимкнути
                </Button>
              </>
            ) : (
              <>
                <Button variant="secondary" size="sm" onClick={openIntervalModal}>
                  Налаштувати
                </Button>
                <Button variant="primary" size="sm"
                  disabled={toggling} onClick={toggleAutomation}>
                  Увімкнути
                </Button>
              </>
            )}
          </div>
        </div>
        <div className="grid grid-cols-2 md:grid-cols-3 gap-4 text-sm">
          <div>
            <span className="text-gray-500">Розклад:</span>
            <span className="ml-2 font-medium">{intervalText}</span>
          </div>
          {statusData?.enabled && (
            <div>
              <span className="text-gray-500">Наступний запуск:</span>
              <span className="ml-2 font-medium">{nextRunStr}</span>
            </div>
          )}
          <div>
            <span className="text-gray-500">Статус блокування:</span>
            <span className={`ml-2 font-medium ${lockDisplay.cls}`}>{lockDisplay.label}</span>
          </div>
        </div>
      </div>

      {/* ── Supplier selection (automated import) */}
      <div className="bg-white border border-gray-200 rounded-lg p-5">
        <div className="flex items-start justify-between gap-4 flex-wrap">
          <div>
            <h3 className="font-semibold text-gray-900">Постачальники для автоматичного імпорту</h3>
            <p className="text-xs text-gray-500 mt-1">
              Автоматична синхронізація імпортуватиме товари лише з обраних постачальників.
            </p>
          </div>
          <Button variant="primary" size="sm" loading={savingSuppliers}
            onClick={saveSupplierSelection}>
            Зберегти
          </Button>
        </div>
        {statusData?.suppliers?.length ? (
          <div className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-3">
            {statusData.suppliers.map((s) => (
              <label key={s.code}
                className="flex items-center gap-3 border border-gray-200 rounded-lg p-3 cursor-pointer hover:bg-gray-50">
                <input
                  type="checkbox"
                  className="rounded border-gray-300"
                  checked={!!supplierDraft[s.code]}
                  onChange={(e) => setSupplierDraft((d) => ({ ...d, [s.code]: e.target.checked }))}
                />
                <span className="text-sm font-medium text-gray-800">{s.name}</span>
              </label>
            ))}
          </div>
        ) : (
          <p className="text-sm text-gray-400 mt-3">Постачальників не знайдено.</p>
        )}
      </div>

      {/* ── Export platform selection (automated export) */}
      <div className="bg-white border border-gray-200 rounded-lg p-5">
        <div className="flex items-start justify-between gap-4 flex-wrap">
          <div>
            <h3 className="font-semibold text-gray-900">Платформи для автоматичного експорту</h3>
            <p className="text-xs text-gray-500 mt-1">
              Після успішного імпорту товари експортуватимуться на обрані платформи.
            </p>
          </div>
          <Button variant="primary" size="sm" loading={savingChannels}
            onClick={saveChannelSelection}>
            Зберегти
          </Button>
        </div>
        {statusData?.channels?.length ? (
          <div className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-3">
            {statusData.channels.map((ch) => (
              <label key={ch.code}
                className="flex items-center gap-3 border border-gray-200 rounded-lg p-3 cursor-pointer hover:bg-gray-50">
                <input
                  type="checkbox"
                  className="rounded border-gray-300"
                  checked={!!channelDraft[ch.code]}
                  onChange={(e) => setChannelDraft((d) => ({ ...d, [ch.code]: e.target.checked }))}
                />
                <span className="text-sm font-medium text-gray-800">{ch.name}</span>
              </label>
            ))}
          </div>
        ) : (
          <p className="text-sm text-gray-400 mt-3">Платформ експорту не знайдено.</p>
        )}
      </div>

      {/* ── Interval editor */}
      <Modal open={intervalModalOpen} title="Налаштування автоматизації"
        onClose={() => setIntervalModalOpen(false)}>
        <div className="space-y-4">
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Інтервал:
            </label>
            <div className="grid grid-cols-3 gap-2">
              {INTERVAL_PRESETS.map((h) => (
                <button key={h} type="button"
                  onClick={() => { setCustomMode(false); setIntervalDraft(h); }}
                  className={`border rounded-md px-3 py-2 text-sm transition-colors ${
                    !customMode && intervalDraft === h
                      ? 'border-blue-600 bg-blue-50 text-blue-700 font-medium'
                      : 'border-gray-300 text-gray-700 hover:bg-gray-50'
                  }`}>
                  {intervalLabel(h)}
                </button>
              ))}
              <button type="button"
                onClick={() => {
                  setCustomMode(true);
                  if (!INTERVAL_PRESETS.includes(intervalDraft)) {
                    setCustomValue(String(intervalDraft));
                  }
                }}
                className={`border rounded-md px-3 py-2 text-sm transition-colors ${
                  customMode
                    ? 'border-blue-600 bg-blue-50 text-blue-700 font-medium'
                    : 'border-gray-300 text-gray-700 hover:bg-gray-50'
                }`}>
                Інше значення
              </button>
            </div>
          </div>
          {customMode && (
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                Кількість годин
              </label>
              <Input
                type="number" min={1} step={1}
                value={customValue}
                placeholder="Наприклад: 5"
                onChange={(e) => setCustomValue(e.target.value)}
              />
              {customInvalid && (
                <p className="text-xs text-red-600 mt-1">
                  Введіть додатне ціле число годин (1–{MAX_INTERVAL_HOURS})
                </p>
              )}
            </div>
          )}
          <p className="text-xs text-gray-500">
            Мінімальний інтервал між запусками синхронізації. Наступний запуск
            буде перераховано після збереження.
          </p>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" size="sm"
              onClick={() => setIntervalModalOpen(false)}>
              Скасувати
            </Button>
            <Button variant="primary" size="sm" loading={savingInterval}
              disabled={customInvalid} onClick={saveInterval}>
              Зберегти
            </Button>
          </div>
        </div>
      </Modal>

      {/* ── Current run */}
      {statusData?.current_run && (
        <div className="bg-white border border-amber-200 rounded-lg p-5">
          <h3 className="font-semibold text-gray-900 mb-3 flex items-center gap-2">
            <span className="inline-block w-2 h-2 rounded-full bg-amber-500 animate-pulse" />
            Синхронізація виконується
          </h3>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-3">
            {statusData.current_run.suppliers?.map((s) => (
              <div key={s.code} className="flex items-center gap-2 text-sm">
                <span className={
                  s.status === 'SUCCEEDED' || s.status === 'COMPLETED' ? 'text-green-600' :
                  s.status === 'FAILED' ? 'text-red-600' :
                  ['RUNNING', 'QUEUED'].includes(s.status || '') ? 'text-amber-600' : 'text-gray-400'
                }>{s.status === 'SUCCEEDED' || s.status === 'COMPLETED' ? '\u2713' :
                   s.status === 'FAILED' ? '\u2717' :
                   ['RUNNING', 'QUEUED'].includes(s.status || '') ? '\u27F3' : '\u22EF'}</span>
                <span>{s.name || s.code}</span>
                {s.status && <span className="text-xs text-gray-400">({s.status})</span>}
              </div>
            ))}
            {statusData.current_run.exports?.map((e) => (
              <div key={e.channel} className="flex items-center gap-2 text-sm">
                <span className={
                  e.status === 'SUCCEEDED' || e.status === 'COMPLETED' ? 'text-green-600' :
                  e.status === 'FAILED' ? 'text-red-600' :
                  ['RUNNING', 'QUEUED'].includes(e.status || '') ? 'text-amber-600' : 'text-gray-400'
                }>{e.status === 'SUCCEEDED' || e.status === 'COMPLETED' ? '\u2713' :
                   e.status === 'FAILED' ? '\u2717' : '\u27F3'}</span>
                <span>{e.channel}</span>
                {e.status && <span className="text-xs text-gray-400">({e.status})</span>}
              </div>
            ))}
          </div>
          {statusData.current_run.logs && statusData.current_run.logs.length > 0 && (
            <div className="bg-gray-50 rounded p-3 max-h-40 overflow-y-auto">
              {statusData.current_run.logs.slice().reverse().map((log, i) => (
                <div key={i} className="text-xs font-mono leading-5">
                  <span className={log.level === 'ERROR' ? 'text-red-600' : log.level === 'WARNING' ? 'text-amber-600' : 'text-gray-500'}>
                    [{log.level}]
                  </span>
                  {' '}{log.message}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* ── Last run result */}
      {statusData?.last_run && !hasActive && (
        <div className="bg-white border border-gray-200 rounded-lg p-5">
          <h3 className="font-semibold text-gray-900 mb-2">Останній запуск</h3>
          <div className="flex items-center gap-3 text-sm mb-2">
            <Badge tone={statusData.last_run.status === 'SUCCEEDED' ? 'green' : statusData.last_run.status === 'PARTIAL' ? 'yellow' : statusData.last_run.status === 'FAILED' ? 'red' : 'gray'}>
              {statusData.last_run.status === 'SUCCEEDED' ? 'Успіх' :
               statusData.last_run.status === 'PARTIAL' ? 'Частково' :
               statusData.last_run.status === 'FAILED' ? 'Помилка' :
               statusData.last_run.status === 'SKIPPED' ? 'Пропущено' : statusData.last_run.status}
            </Badge>
            <span className="text-gray-500">
              {fmtShortDateTime(statusData.last_run.started_at)}
            </span>
          </div>
          {statusData.last_run.exports?.length ? (
            <div className="mt-2 space-y-1">
              {statusData.last_run.exports.map((e) => (
                <div key={e.channel} className="flex flex-wrap items-center gap-2 text-xs">
                  <span className={e.status === 'SUCCEEDED' ? 'text-green-600' : e.status === 'PARTIAL' ? 'text-amber-600' : e.status === 'FAILED' ? 'text-red-600' : 'text-gray-400'}>
                    {e.status === 'SUCCEEDED' ? '\u2713' : e.status === 'FAILED' ? '\u2717' : '\u22EF'}
                  </span>
                  <span className="font-medium">{e.name || e.channel}</span>
                  {e.status && <span className="text-gray-400">({e.status})</span>}
                  {e.error && <span className="text-red-500">{String(e.error)}</span>}
                </div>
              ))}
            </div>
          ) : null}
        </div>
      )}

      {error && <ErrorState message={error} onRetry={loadStatus} />}

      {/* ── History */}
      <div>
        <div className="flex items-center justify-between mb-3">
          <h3 className="font-medium text-gray-800">Історія синхронізацій</h3>
          {historyItems.length > 0 && historyItems.some(r => r.status !== 'RUNNING') && (
            <Button
              size="sm"
              variant="danger"
              onClick={() => {
                const completed = historyItems.filter(r => r.status !== 'RUNNING').map(r => r.id);
                setConfirmDelete({ ids: completed, count: completed.length });
              }}
            >
              Очистити історію
            </Button>
          )}
        </div>
        {historyItems.length === 0 ? (
          <EmptyState title="Історії не знайдено" hint="Після запуску автоматичної синхронізації результати з'являться тут." />
        ) : (
          <Table head={<tr><Th>Дата</Th><Th>Статус</Th><Th>Тригер</Th><Th>Постачальники</Th><Th>Експорт</Th><Th></Th><Th></Th></tr>}>
            {historyItems.map((r) => (
              <Fragment key={r.id}>
                <tr className="hover:bg-gray-50 cursor-pointer" onClick={() => setExpandedRun(expandedRun === r.id ? null : r.id)}>
                  <Td className="whitespace-nowrap text-xs text-gray-500">
                    {fmtShortDateTime(r.started_at)}
                  </Td>
                  <Td>
                    <Badge tone={r.status === 'SUCCEEDED' ? 'green' : r.status === 'PARTIAL' ? 'yellow' : r.status === 'FAILED' ? 'red' : 'gray'}>
                      {r.status === 'SUCCEEDED' ? 'Успіх' : r.status === 'PARTIAL' ? 'Частково' : r.status === 'FAILED' ? 'Помилка' : r.status === 'SKIPPED' ? 'Пропущено' : r.status}
                    </Badge>
                  </Td>
                  <Td className="text-xs text-gray-500">
                    {r.trigger === 'scheduler' ? 'Розклад' : r.trigger === 'manual' ? 'Ручний' : r.trigger}
                  </Td>
                  <Td className="text-xs">{r.suppliers?.length || 0} / {r.suppliers?.filter((s) => s.status === 'SUCCEEDED' || s.status === 'COMPLETED').length || 0} успішно</Td>
                  <Td className="text-xs">{r.exports?.filter((e) => e.status === 'SUCCEEDED').length || 0} / {r.exports?.length || 0}</Td>
                  <Td><Button size="sm" variant="ghost">{expandedRun === r.id ? 'Сховати' : 'Деталі'}</Button></Td>
                  <Td>
                    <Button
                      size="sm"
                      variant="ghost"
                      className="text-red-600 hover:text-red-800"
                      disabled={r.status === 'RUNNING'}
                      title={r.status === 'RUNNING' ? 'Активну синхронізацію не можна видалити' : 'Видалити'}
                      onClick={(e) => {
                        e.stopPropagation();
                        setConfirmDelete({ ids: [r.id], count: 1 });
                      }}
                    >
                      &#x1F5D1;
                    </Button>
                  </Td>
                </tr>
                {expandedRun === r.id && (
                  <tr className="bg-gray-50/60">
                    <td colSpan={7} className="px-6 py-3">
                      <div className="text-xs space-y-2">
                        <div className="font-medium text-gray-500">Постачальники:</div>
                        {r.suppliers?.length ? r.suppliers.map((s) => (
                          <div key={s.code} className="flex gap-3 pl-4">
                            <span className={s.status === 'SUCCEEDED' || s.status === 'COMPLETED' ? 'text-green-600' : s.status === 'FAILED' ? 'text-red-600' : 'text-gray-400'}>
                              {s.status === 'SUCCEEDED' || s.status === 'COMPLETED' ? '\u2713' : s.status === 'FAILED' ? '\u2717' : '\u22EF'}
                            </span>
                            <span>{s.name || s.code}</span>
                            {s.status && <span className="text-gray-400">({s.status})</span>}
                            {s.status === 'FAILED' && s.error && <span className="text-red-500 ml-2">{String(s.error)}</span>}
                          </div>
                        )) : <div className="pl-4 text-gray-400">Немає даних</div>}
                        <div className="font-medium text-gray-500 mt-2">Експорт:</div>
                        {r.exports?.length ? r.exports.map((e) => (
                          <div key={e.channel} className="flex flex-wrap gap-3 pl-4">
                            <span className={e.status === 'SUCCEEDED' ? 'text-green-600' : e.status === 'PARTIAL' ? 'text-amber-600' : e.status === 'FAILED' ? 'text-red-600' : 'text-gray-400'}>
                              {e.status === 'SUCCEEDED' ? '\u2713' : e.status === 'FAILED' ? '\u2717' : '\u22EF'}
                            </span>
                            <span>{e.name || e.channel}</span>
                            {e.status && <span className="text-gray-400">({e.status})</span>}
                            {e.started_at && <span className="text-gray-400">{fmtShortDateTime(e.started_at)} → {fmtShortDateTime(e.finished_at)}</span>}
                            {e.import_id != null && e.import_id !== '' && (
                              <span className="text-gray-500">Prom job #{e.import_id}</span>
                            )}
                            {e.merchant_processing && e.merchant_processing !== 'fetch_accepted' && (
                              <span className="text-amber-700">Google: {e.merchant_processing}</span>
                            )}
                            {e.run_id && e.channel === 'rozetka' && (
                              <Link href={`/export/rozetka/history/${e.run_id}`} className="text-blue-600 hover:text-blue-800 ml-1" title="Переглянути звіт">
                                (run #{e.run_id})
                              </Link>
                            )}
                            {e.run_id && e.channel !== 'rozetka' && <span className="text-gray-400">(run #{e.run_id})</span>}
                            {e.error && <span className="text-red-500 ml-2">{String(e.error)}</span>}
                          </div>
                        )) : <div className="pl-4 text-gray-400">—</div>}
                        {/* Error details */}
                        {(r.status === 'FAILED' || r.status === 'PARTIAL') && r.error_details_json && (
                          <ErrorDetailBlock errorDetailsJson={r.error_details_json} progressJson={r.progress_json} />
                        )}
                      </div>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </Table>
        )}
        <div className="mt-3 flex justify-center">
          <Pagination page={historyPage} pages={Math.ceil(historyTotal / 10)} total={historyTotal} onPage={setHistoryPage} />
        </div>

        <ConfirmDialog
          open={!!confirmDelete}
          title="Видалити записи історії?"
          message={
            confirmDelete
              ? confirmDelete.count === 1
                ? `Ви впевнені, що хочете видалити запуск #${confirmDelete.ids[0]}? Це видалить лише запис історії синхронізації. Товари та інші дані залишаться незмінними.`
                : `Ви впевнені, що хочете видалити ${confirmDelete.count} записів історії синхронізацій? Активні синхронізації (RUNNING) буде пропущено.`
              : ''
          }
          confirmLabel={
            confirmDelete && confirmDelete.count === 1
              ? `Видалити запуск #${confirmDelete.ids[0]}`
              : confirmDelete
              ? `Видалити ${confirmDelete.count} записів`
              : ''
          }
          danger
          onConfirm={() => confirmDelete && handleDelete(confirmDelete.ids, confirmDelete.count)}
          onCancel={() => setConfirmDelete(null)}
        />
      </div>
    </div>
  );
}

export default function AutomationPage() {
  return (
    <div>
      <PageHeader title="Автоматизація" />
      <AutomationPanel />
    </div>
  );
}
