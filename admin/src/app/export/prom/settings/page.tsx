'use client';

import { useEffect, useState, useCallback, useRef } from 'react';
import Link from 'next/link';
import { api, qs } from '@/lib/api';
import { formatPrice } from '@/lib/format';
import {
  PageHeader, Button, Select, Input, LoadingState, ErrorState, useToast, Badge,
  Table, Th, Td, Pagination,
} from '@/components/ui';
import PromPricingTab from '../components/PromPricingTab';
import PromExportSelectionTab from '../components/PromExportSelectionTab';

type Setting = { id: number; key: string; value: string | null; is_secret: boolean };
type SettingsResp = { items: Setting[] };
type TabName = 'general' | 'export' | 'products' | 'exported';

type ProductRow = { id: number; sku: string; name: string;
  category_name: string | null; price: number; stock_qty: number;
  stock_status: string; status: string; publication_status: string;
  sync_status: string; supplier_name: string; };
type ProductsResp = { items: ProductRow[]; total: number; page: number; per_page: number };
type Supplier = { id: number; code: string; name: string };
type CatOpt = { id: number; name: string; parent_id: number | null };

/* ───── Types for "Exported products" tab ───── */
type ExportedProductRow = {
  id: number; sku: string; name: string;
  category_name: string | null;
  supplier_name: string;
  export_price: number;
};
type ExportedProductsResp = { items: ExportedProductRow[]; total: number; page: number; per_page: number };
type LatestExportResp = {
  ok: boolean;
  last_export: {
    run_id: number; status: string; product_count: number;
    created_at: string | null; started_at: string | null;
    finished_at: string | null; duration_seconds: number | null;
  } | null;
  feed_url: string | null;
  feed_url_path: string | null;
  feed_exists: boolean | null;
};

const TABS: { key: TabName; label: string }[] = [
  { key: 'general', label: 'Основні' },
  { key: 'export', label: 'Експорт' },
  { key: 'products', label: 'Експорт товарів' },
  { key: 'exported', label: 'Експортовані товари' },
];

const PAGE_SIZE_OPTIONS = [25, 50, 100, 200, 500];

/* ───── Searchable Category Select ───── */

function SearchableCategorySelect({ value, options, onChange }: {
  value: string; options: CatOpt[]; onChange: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const handle = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', handle);
    return () => document.removeEventListener('mousedown', handle);
  }, [open]);

  const byId = new Map(options.map((c) => [c.id, c]));
  const selectedName = value ? byId.get(Number(value))?.name || '' : '';

  const filtered = query.trim()
    ? options.filter((c) => c.name.toLowerCase().includes(query.trim().toLowerCase()))
    : options;

  return (
    <div className="relative" ref={ref}>
      <button type="button" onClick={() => setOpen(!open)}
        className="w-full text-left rounded border border-gray-200 px-2 py-1.5 text-sm flex items-center justify-between bg-white">
        <span className={selectedName ? '' : 'text-gray-400'}>{selectedName || 'Всі'}</span>
        <span className="text-gray-500 ml-1">▾</span>
      </button>
      {open && (
        <div className="absolute left-0 top-full z-50 mt-1 w-64 bg-white border border-gray-200 rounded-lg shadow-lg max-h-72 overflow-y-auto">
          <div className="sticky top-0 p-2 border-b bg-white">
            <input autoFocus value={query} onChange={(e) => setQuery(e.target.value)}
              placeholder="Пошук категорій..."
              className="w-full rounded border border-gray-200 px-2 py-1.5 text-sm" />
          </div>
          <button onClick={() => { onChange(''); setOpen(false); setQuery(''); }}
            className={'block w-full text-left px-3 py-1.5 text-sm hover:bg-gray-50 ' + (!value ? 'bg-blue-50 font-semibold' : '')}>
            Всі категорії
          </button>
          {filtered.slice(0, 100).map((c) => (
            <button key={c.id} onClick={() => { onChange(String(c.id)); setOpen(false); setQuery(''); }}
              className={'block w-full text-left px-3 py-1.5 text-sm hover:bg-gray-50 ' + (value === String(c.id) ? 'bg-blue-50 font-semibold' : '')}>
              {c.name}
            </button>
          ))}
          {filtered.length === 0 && <div className="px-3 py-2 text-sm text-gray-400">Нічого не знайдено</div>}
        </div>
      )}
    </div>
  );
}

/* ───── Confirm dialog ───── */

function ConfirmModal({ open, title, message, confirmLabel, busy, onConfirm, onCancel }: {
  open: boolean; title: string; message: string; confirmLabel: string; busy: boolean;
  onConfirm: () => void; onCancel: () => void;
}) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center">
      <div className="absolute inset-0 bg-black/40" onClick={onCancel} />
      <div className="relative z-10 w-full max-w-sm bg-white rounded-xl shadow-2xl p-6">
        <h3 className="text-lg font-semibold mb-2">{title}</h3>
        <p className="text-sm text-gray-600 mb-6">{message}</p>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onCancel}>Скасувати</Button>
          <Button onClick={onConfirm} disabled={busy}>{busy ? 'Експорт...' : confirmLabel}</Button>
        </div>
      </div>
    </div>
  );
}

/* ───── Main page ───── */

export default function PromSettingsPage() {
  const toast = useToast();
  const [tab, setTab] = useState<TabName>('general');
  const [settings, setSettings] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [confirmAll, setConfirmAll] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportRunId, setExportRunId] = useState<number | null>(null);
  const [exportStatus, setExportStatus] = useState<any>(null);
  const [exportErr, setExportErr] = useState('');
  const [finalExportRunId, setFinalExportRunId] = useState<number | null>(null);

  /* ─── Exported products tab state ─── */
  const [latestExport, setLatestExport] = useState<LatestExportResp['last_export'] | null>(null);
  const [feedUrl, setFeedUrl] = useState<string | null>(null);
  const [feedUrlPath, setFeedUrlPath] = useState<string | null>(null);
  const [feedExists, setFeedExists] = useState<boolean | null>(null);
  const [exportedRows, setExportedRows] = useState<ExportedProductRow[]>([]);
  const [exportedTotal, setExportedTotal] = useState(0);
  const [exportedPage, setExportedPage] = useState(1);
  const [exportedPerPage, setExportedPerPage] = useState(20);
  const [exportedLoading, setExportedLoading] = useState(false);
  const [exportedError, setExportedError] = useState('');
  const [exportedQ, setExportedQ] = useState('');
  const [exportedAppliedQ, setExportedAppliedQ] = useState('');
  const [exportedSortBy, setExportedSortBy] = useState('name');
  const [exportedSortDir, setExportedSortDir] = useState('asc');
  const [urlCopied, setUrlCopied] = useState(false);
  const pollRef = useRef<ReturnType<typeof setInterval> | undefined>(undefined);


  const executeExport = async () => {
    setExportErr('');
    setExporting(true);
    try {
      // Prom is a FEED channel: the browser selection is ignored and the feed
      // re-derives its product set from the saved export configuration.
      const data = await api.post<{ run_id: number; status: string; total: number }>(
        '/export/channels/prom/export', { selection: { all_matching_filters: true } });
      setExportRunId(data.run_id);
      setConfirmAll(false);
      toast.push('success', `Експорт запущено: ${data.total} товарів (run #${data.run_id})`);
    } catch (e: any) {
      setExportErr(e.message || 'Помилка запуску експорту');
      setExporting(false);
    }
  };

  // Poll export status
  useEffect(() => {
    if (!exportRunId) {
      setExportStatus(null);
      if (pollRef.current) { clearInterval(pollRef.current); pollRef.current = undefined; }
      return;
    }
    const poll = async () => {
      try {
        const d = await api.get<any>(`/export/channels/prom/export/status/${exportRunId}`);
        setExportStatus(d);
        if (['completed', 'completed_with_errors', 'failed', 'cancelled'].includes(d.ui_status)) {
          clearInterval(pollRef.current!);
          pollRef.current = undefined;
          setFinalExportRunId(exportRunId);
          setExportRunId(null);
          setExporting(false);
          toast.push(d.ui_status === 'completed' ? 'success' : 'error',
            `Експорт завершено: ${d.progress.created} створено, ${d.progress.updated} оновлено, ${d.progress.failed} помилок`);
        }
      } catch { /* retry */ }
    };
    poll();
    pollRef.current = setInterval(poll, 2000);
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, [exportRunId, toast]);

  const load = useCallback(() => {
    setLoading(true); setError('');
    api.get<SettingsResp>('/export/channels/prom/settings')
      .then((d) => {
        const map: Record<string, string> = {};
        for (const s of d.items) map[s.key] = s.value ?? '';
        setSettings(map);
      })
      .catch((e: any) => setError(e.message || 'Не вдалось завантажити налаштування'))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => { load(); }, [load]);

  const updateSetting = async (key: string, value: string) => {
    setSaving(true);
    try {
      await api.put('/export/channels/prom/settings', { key, value, is_secret: false });
      setSettings((prev) => ({ ...prev, [key]: value }));
      toast.push('success', 'Збережено');
    } catch (e: any) {
      toast.push('error', e.message || 'Помилка збереження');
    } finally {
      setSaving(false);
    }
  };

  /* ─── Exported products tab loaders ─── */
  const loadLatestExport = useCallback(async () => {
    try {
      const d = await api.get<LatestExportResp>('/export/channels/prom/export/latest');
      setLatestExport(d.last_export);
      setFeedUrl(d.feed_url);
      setFeedUrlPath(d.feed_url_path);
      setFeedExists(d.feed_exists);
    } catch { /* ignore — empty state handles it */ }
  }, []);

  const loadExportedProducts = useCallback(async () => {
    setExportedLoading(true); setExportedError('');
    const params: Record<string, string | number> = {
      page: exportedPage, per_page: exportedPerPage,
      sort_by: exportedSortBy, sort_dir: exportedSortDir,
    };
    if (exportedAppliedQ) params.q = exportedAppliedQ;
    try {
      const d = await api.get<ExportedProductsResp>('/export/channels/prom/export/exported-products' + qs(params));
      setExportedRows(d.items);
      setExportedTotal(d.total);
    } catch (e: any) {
      setExportedError(e.message || 'Не вдалось завантажити товари');
    } finally {
      setExportedLoading(false);
    }
  }, [exportedPage, exportedPerPage, exportedSortBy, exportedSortDir, exportedAppliedQ]);

  useEffect(() => {
    if (tab === 'exported') {
      loadLatestExport();
      loadExportedProducts();
    }
  }, [tab, loadLatestExport, loadExportedProducts]);

  const handleExportSearch = useCallback(() => {
    setExportedAppliedQ(exportedQ);
    setExportedPage(1);
  }, [exportedQ]);

  const handleCopyFeedUrl = useCallback(() => {
    if (!feedUrl) return;
    navigator.clipboard.writeText(feedUrl).then(() => {
      setUrlCopied(true);
      setTimeout(() => setUrlCopied(false), 2000);
      toast.push('success', 'URL скопійовано');
    }).catch(() => toast.push('error', 'Не вдалося скопіювати'));
  }, [feedUrl, toast]);

  const handleExportSort = (col: string) => {
    if (exportedSortBy === col) {
      setExportedSortDir(exportedSortDir === 'asc' ? 'desc' : 'asc');
    } else {
      setExportedSortBy(col);
      setExportedSortDir('asc');
    }
    setExportedPage(1);
  };

  const SettingRow = ({ label, hint, skey, type = 'text' }: {
    label: string; hint?: string; skey: string; type?: 'text' | 'number' | 'select';
  }) => {
    const val = settings[skey] ?? '';
    const [draft, setDraft] = useState(val);
    const [changed, setChanged] = useState(false);
    useEffect(() => { setDraft(val); setChanged(false); }, [val]);
    const save = () => {
      if (draft === val) return;
      updateSetting(skey, draft);
      setChanged(false);
    };
    return (
      <div className="flex items-start justify-between py-4 border-b border-gray-100 last:border-0">
        <div className="flex-1 mr-4">
          <label className="block text-sm font-medium text-gray-900">{label}</label>
          {hint && <p className="text-xs text-gray-500 mt-0.5">{hint}</p>}
        </div>
        <div className="flex items-center gap-2 shrink-0">
          {type === 'select' ? (
            <Select value={draft} onChange={(e) => { setDraft(e.target.value); setChanged(true); }} className="w-40">
              <option value="percentage">Відсоток</option>
              <option value="fixed">Фіксована</option>
            </Select>
          ) : (
            <Input type={type} value={draft} onChange={(e) => { setDraft(e.target.value); setChanged(true); }} className="w-32 text-right" />
          )}
          <Button size="sm" onClick={save} disabled={!changed || saving} variant={changed ? 'primary' : 'ghost'}>
            {saving ? '…' : 'Зберегти'}
          </Button>
        </div>
      </div>
    );
  };

  if (loading) return <LoadingState label="Завантаження налаштувань..." />;
  if (error) return <ErrorState message={error} onRetry={load} />;

  const progress = exportStatus?.progress || {};
  const totalProg = progress.total || 0;
  const processedProg = progress.processed || 0;
  const pct = totalProg > 0 ? Math.round((processedProg / totalProg) * 100) : 0;

  return (
    <div>
      <PageHeader title="Налаштування Prom.ua" />

      {/* Export management */}
      <div className="bg-white rounded-lg border border-gray-200 p-6 mb-6">
        <h2 className="text-base font-semibold text-gray-900 mb-4">Управління експортом</h2>
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="primary" onClick={() => setConfirmAll(true)} disabled={!!exportRunId}>
            Експортувати всі товари
          </Button>
          {exportErr && <span className="text-sm text-red-600">{exportErr}</span>}
        </div>
        {exportRunId && (
          <div className="mt-4 p-4 bg-blue-50 border border-blue-100 rounded-lg">
            <div className="flex items-center justify-between mb-2">
              <span className="font-medium text-blue-900">Експорт виконується</span>
              <Badge tone="blue">#{exportRunId}</Badge>
            </div>
            {totalProg > 0 && (
              <>
                <div className="text-sm text-blue-800 mb-1">Оброблено: {processedProg} / {totalProg}</div>
                <div className="w-full bg-blue-200 rounded-full h-2">
                  <div className="bg-blue-600 h-2 rounded-full transition-all duration-500" style={{ width: pct + '%' }} />
                </div>
                <div className="flex gap-4 mt-2 text-xs text-blue-700">
                  <span>✓ {progress.created || 0} створено</span>
                  <span>↻ {progress.updated || 0} оновлено</span>
                  <span>— {progress.skipped || 0} пропущено</span>
                  <span>✗ {progress.failed || 0} помилок</span>
                </div>
              </>
            )}
            {exportStatus?.current_operation && (
              <div className="text-xs text-blue-600 mt-1 truncate">{exportStatus.current_operation}</div>
            )}
            <div className="mt-2 flex gap-3">
              <Link href="/export/prom/history" className="text-xs text-blue-700 hover:text-blue-900 underline">
                Переглянути історію експортів →
              </Link>
              {finalExportRunId && (
                <Link href={`/export/prom/history/${finalExportRunId}`} className="text-xs text-blue-700 hover:text-blue-900 underline">
                  Відкрити поточний експорт →
                </Link>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Tabs */}
      <div className="flex gap-1 mb-6 border-b border-gray-200">
        {TABS.map((t) => (
          <button key={t.key} onClick={() => setTab(t.key)}
            className={`px-4 py-2.5 text-sm font-medium border-b-2 transition -mb-px ${tab === t.key ? 'border-blue-600 text-blue-600' : 'border-transparent text-gray-500 hover:text-gray-700'}`}>
            {t.label}
          </button>
        ))}
      </div>

      {tab === 'general' && (
        <div className="space-y-6">
          <div className="bg-white rounded-lg border border-gray-200 p-6">
            <h2 className="text-base font-semibold text-gray-900 mb-4">Основні налаштування</h2>
            <p className="text-xs text-gray-500 mb-4">Загальні налаштування каналу Prom.ua.</p>
            {Object.keys(settings).length > 0 && (
              <div className="space-y-1">
                {Object.entries(settings).map(([k, v]) => (
                  <div key={k} className="flex items-center gap-3 text-sm">
                    <span className="font-mono text-xs text-gray-500 w-48 truncate">{k}</span>
                    <span className="text-gray-700">{v || '—'}</span>
                  </div>
                ))}
              </div>
            )}
          </div>

          <PromPricingTab />
        </div>
      )}

      {tab === 'export' && (
        <div className="bg-white rounded-lg border border-gray-200 p-6">
          <h2 className="text-base font-semibold text-gray-900 mb-4">Налаштування експорту товарів</h2>
          <p className="text-xs text-gray-500 mb-6">Ці налаштування застосовуються під час експорту товарів до Prom.ua.</p>
          <div className="divide-y divide-gray-100">
            <SettingRow skey="price_markup_type" label="Тип націнки" hint="Відсоток від ціни або фіксована сума" type="select" />
            <SettingRow skey="price_markup_value" label="Розмір націнки" hint="15 = 15% або 15 грн" type="number" />
            <SettingRow skey="price_rounding" label="Округлення ціни" hint="До найближчого X (0 = без округлення)" type="number" />
          </div>
          <div className="mt-6 pt-4 border-t border-gray-100">
            <h3 className="text-sm font-semibold text-gray-700 mb-2">Поточні значення</h3>
            <div className="grid grid-cols-2 md:grid-cols-3 gap-3 text-sm">
              <div className="bg-gray-50 rounded px-3 py-2"><span className="text-gray-500 text-xs">Тип націнки</span><div className="font-medium">{settings.price_markup_type === 'fixed' ? 'Фіксована' : 'Відсоток'}</div></div>
              <div className="bg-gray-50 rounded px-3 py-2"><span className="text-gray-500 text-xs">Розмір націнки</span><div className="font-medium">{settings.price_markup_value || '0'}{settings.price_markup_type === 'fixed' ? ' грн' : '%'}</div></div>
              <div className="bg-gray-50 rounded px-3 py-2"><span className="text-gray-500 text-xs">Округлення</span><div className="font-medium">{settings.price_rounding ? `до ${settings.price_rounding}` : '—'}</div></div>
            </div>
          </div>
        </div>
      )}

      {tab === 'products' && (
        <PromExportSelectionTab />
      )}

      {tab === 'exported' && (
        <div>
          {/* Latest export info card */}
          {latestExport ? (
            <div className="bg-white rounded-lg border border-gray-200 p-4 mb-4">
              <h3 className="text-sm font-semibold text-gray-900 mb-3">Останній експорт Prom.ua</h3>
              <div className="flex flex-wrap gap-4 text-sm mb-3">
                <div className="bg-gray-50 rounded px-3 py-1.5">
                  <span className="text-gray-500 text-xs">Створено</span>
                  <div className="font-medium">{latestExport.created_at ? new Date(latestExport.created_at).toLocaleString('uk-UA') : '—'}</div>
                </div>
                <div className="bg-gray-50 rounded px-3 py-1.5">
                  <span className="text-gray-500 text-xs">Товаров експортовано</span>
                  <div className="font-medium">{latestExport.product_count.toLocaleString('uk-UA')}</div>
                </div>
                {latestExport.duration_seconds != null && (
                  <div className="bg-gray-50 rounded px-3 py-1.5">
                    <span className="text-gray-500 text-xs">Тривалость</span>
                    <div className="font-medium">{(() => {
                      const s = latestExport.duration_seconds;
                      const h = Math.floor(s / 3600);
                      const m = Math.floor((s % 3600) / 60);
                      const sec = Math.floor(s % 60);
                      const parts: string[] = [];
                      if (h > 0) parts.push(`${h}г`);
                      if (m > 0 || h > 0) parts.push(`${m}хв`);
                      parts.push(`${sec}с`);
                      return parts.join(' ');
                    })()}</div>
                  </div>
                )}
              </div>
              {feedUrl && feedExists && (
                <div className="flex items-center gap-2 mt-2">
                  <code className="text-xs bg-gray-100 px-2 py-1 rounded max-w-full truncate">{feedUrl}</code>
                  <Button size="sm" variant="secondary" onClick={handleCopyFeedUrl}>
                    {urlCopied ? 'Скопійовано' : 'Копіювати посилання'}
                  </Button>
                  <a href={feedUrl} target="_blank" className="inline-flex items-center text-sm text-blue-600 hover:underline">
                    Завантажити
                  </a>
                </div>
              )}
              {!feedExists && feedUrl && (
                <p className="text-xs text-red-600 mt-2">Файл експорту недоступний</p>
              )}
              {!feedUrl && (
                <p className="text-xs text-yellow-700 mt-2">Посилання на файл експорту недоступно — не задан CATALOG_SYNC_PUBLIC_BASE_URL</p>
              )}
            </div>
          ) : (
            <div className="bg-white rounded-lg border border-gray-200 p-4 mb-4">
              <p className="text-sm text-gray-500">Експортів ще немає</p>
            </div>
          )}

          {/* Search bar */}
          <div className="flex gap-2 mb-4">
            <Input
              placeholder="Пошук товару за названням або кодом..."
              value={exportedQ}
              onChange={(e: any) => setExportedQ(e.target.value)}
            />
            <Button onClick={handleExportSearch}>Знайти</Button>
          </div>

          {/* Products table */}
          {exportedLoading ? (
            <LoadingState label="Завантаження товарів..." />
          ) : exportedError ? (
            <ErrorState message={exportedError} />
          ) : exportedRows.length === 0 && exportedAppliedQ ? (
            <p className="text-sm text-gray-500">За вашим запитом товарів не знайдено.</p>
          ) : exportedRows.length === 0 && !exportedAppliedQ ? (
            <p className="text-sm text-gray-500">
              {latestExport ? 'Експорт завершено, але товарів для експорту не знайдено.' : 'Список товаров буде доступен после першого експорту.'}
            </p>
          ) : (
            <div className="overflow-x-auto">
              <Table head={<tr>{[
                <Th className="cursor-pointer select-none">
                  <button type="button" onClick={() => handleExportSort('name')} className="w-full text-left bg-transparent border-0 p-0 font-medium">
                    Товар{' '}{exportedSortBy === 'name' ? (exportedSortDir === 'asc' ? '▲' : '▼') : ''}
                  </button>
                </Th>,
                <Th className="cursor-pointer select-none">
                  <button type="button" onClick={() => handleExportSort('sku')} className="w-full text-left bg-transparent border-0 p-0 font-medium">
                    Код{' '}{exportedSortBy === 'sku' ? (exportedSortDir === 'asc' ? '▲' : '▼') : ''}
                  </button>
                </Th>,
                <Th>Категорія</Th>,
                <Th>Постачальник</Th>,
                <Th className="text-right cursor-pointer select-none">
                  <button type="button" onClick={() => handleExportSort('price')} className="w-full text-left bg-transparent border-0 p-0 font-medium">
                    Ціна{' '}{exportedSortBy === 'price' ? (exportedSortDir === 'asc' ? '▲' : '▼') : ''}
                  </button>
                </Th>,
              ]}</tr>}>
                {exportedRows.map((r) => (
                  <tr key={r.id} className="border-b border-gray-100 hover:bg-gray-50">
                    <Td className="max-w-xs truncate"><span title={r.name}>{r.name || '—'}</span></Td>
                    <Td className="text-xs font-mono">{r.sku || '—'}</Td>
                    <Td className="text-xs max-w-36 truncate"><span title={r.category_name || ''}>{r.category_name || '—'}</span></Td>
                    <Td className="text-xs">{r.supplier_name || '—'}</Td>
                    <Td className="text-right text-xs font-mono">{formatPrice(r.export_price)}</Td>
                  </tr>
                ))}
              </Table>
            </div>
          )}

          {/* Pagination */}
          {exportedTotal > 0 && (
            <Pagination
              page={exportedPage}
              pages={Math.max(1, Math.ceil(exportedTotal / exportedPerPage))}
              total={exportedTotal}
              onPage={(p) => setExportedPage(p)}
              onGoToPage={(p) => setExportedPage(Math.min(Math.max(p, 1), Math.max(1, Math.ceil(exportedTotal / exportedPerPage))))}
              pageSize={exportedPerPage}
              onPageSizeChange={(n) => { setExportedPerPage(n); setExportedPage(1); }}
            />
          )}
        </div>
      )}

      <ConfirmModal
        open={confirmAll}
        title="Підтвердження експорту"
        message="Буде запущено експорт усіх доступних для експорту товарів у Prom.ua."
        confirmLabel="Експортувати"
        busy={exporting}
        onConfirm={() => executeExport()}
        onCancel={() => setConfirmAll(false)}
      />
    </div>
  );
}
