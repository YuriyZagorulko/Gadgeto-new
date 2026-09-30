'use client';

import { useEffect, useState, useCallback, useRef } from 'react';
import Link from 'next/link';
import { api, qs } from '@/lib/api';
import { formatPrice } from '@/lib/format';
import {
  PageHeader, Button, Select, Input, LoadingState, ErrorState, useToast, Badge,
} from '@/components/ui';
import PromPricingTab from '../components/PromPricingTab';
import PromExportSelectionTab from '../components/PromExportSelectionTab';

type Setting = { id: number; key: string; value: string | null; is_secret: boolean };
type SettingsResp = { items: Setting[] };
type TabName = 'general' | 'export' | 'products';

type ProductRow = { id: number; sku: string; name: string;
  category_name: string | null; price: number; stock_qty: number;
  stock_status: string; status: string; publication_status: string;
  sync_status: string; supplier_name: string; };
type ProductsResp = { items: ProductRow[]; total: number; page: number; per_page: number };
type Supplier = { id: number; code: string; name: string };
type CatOpt = { id: number; name: string; parent_id: number | null };

const TABS: { key: TabName; label: string }[] = [
  { key: 'general', label: 'Основні' },
  { key: 'export', label: 'Експорт' },
  { key: 'products', label: 'Експорт товарів' },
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
