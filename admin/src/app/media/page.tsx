'use client';

import { useCallback, useEffect, useState } from 'react';
import { api, qs } from '@/lib/api';
import { formatDateTime } from '@/lib/format';
import {
  PageHeader, Button, Input, Select, Table, Th, Td, Badge,
  Pagination, LoadingState, ErrorState, EmptyState, ConfirmDialog,
  Modal, useToast,
} from '@/components/ui';

type MediaRow = {
  id: number;
  filename: string;
  storage_path: string;
  url: string;
  mime_type: string;
  size_bytes: number;
  width: number | null;
  height: number | null;
  sha256: string | null;
  created_at: string;
  updated_at: string;
  usage_count: number;
  status: string;
};

type MediaDetail = {
  media: MediaRow;
  usage: Array<{ product_id: number; is_primary: boolean; product_name: string }>;
  /** Homepage slider references (same file may be used as a slide image). */
  slides?: Array<{ id: number; title: string | null; is_active: boolean }>;
  /** Category artwork references. */
  categories?: Array<{ id: number; name: string; slug: string }>;
};

type ListResp = { items: MediaRow[]; total: number; page: number; pages: number };
type StatsResp = {
  total: number; total_size: number; used: number; unused: number;
  category_products: number; category_other: number;
  cleanup_candidates: number; cleanup_candidates_size: number;
  orphaned: number; orphaned_size: number;
};

type CleanupPreview = { count: number; total_size: number };
type CleanupResult = {
  deleted: number; deleted_size: number; skipped: number;
  errors: string[]; message?: string;
};

function formatSize(bytes: number): string {
  if (bytes === 0) return '0 Б'; const k = 1024;
  const sizes = ['Б', 'КБ', 'МБ', 'ГБ'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
}

function mimeShort(mime: string): string {
  const map: Record<string, string> = { 'image/jpeg': 'JPEG', 'image/png': 'PNG', 'image/webp': 'WebP', 'image/gif': 'GIF' };
  return map[mime] || (mime.startsWith('image/') ? 'Зобр.' : mime.split('/').pop() || mime);
}

const TYPES = [
  { value: '', label: 'Усі типи' }, { value: 'image/jpeg', label: 'JPEG' },
  { value: 'image/png', label: 'PNG' }, { value: 'image/webp', label: 'WebP' },
  { value: 'image/gif', label: 'GIF' },
];

const CATEGORY_FILTERS = [
  { value: 'all', label: 'Усі' },
  { value: 'products', label: 'Зображення товарів' },
  { value: 'other', label: 'Інші зображення' },
];

const STATUS_FILTERS = [
  { value: 'all', label: 'Усі статуси' }, { value: 'used', label: 'Використовується' },
  { value: 'unused', label: 'Не використовується' }, { value: 'missing', label: 'Файл відсутній' },
];

const SORT_KEYS = ['created_at', 'filename', 'size_bytes', 'mime_type', 'width', 'height', 'usage_count'];
const PER_PAGE_OPTIONS = [25, 50, 100];

export default function MediaPage() {
  const toast = useToast();
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(25);
  const [search, setSearch] = useState('');
  const [appliedSearch, setAppliedSearch] = useState('');
  const [mimeFilter, setMimeFilter] = useState('');
  const [categoryFilter, setCategoryFilter] = useState('all');
  const [usageFilter, setUsageFilter] = useState('all');
  const [sort, setSort] = useState('created_at');
  const [order, setOrder] = useState<'asc' | 'desc'>('desc');
  const [data, setData] = useState<ListResp | null>(null);
  const [stats, setStats] = useState<StatsResp | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [tick, setTick] = useState(0);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [detail, setDetail] = useState<MediaDetail | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<MediaRow[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmCleanup, setConfirmCleanup] = useState(false);
  const [cleanupPreview, setCleanupPreview] = useState<CleanupPreview | null>(null);

  const fetchData = useCallback(() => {
    setLoading(true); setError('');
    api.get<ListResp>('/media' + qs({
      page, per_page: perPage, search: appliedSearch || undefined,
      mime_type: mimeFilter || undefined,
      category: categoryFilter,
      usage: usageFilter, sort, order,
    }))
      .then((d) => setData(d))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [page, perPage, appliedSearch, mimeFilter, categoryFilter, usageFilter, sort, order]);

  useEffect(() => { fetchData(); }, [fetchData, tick]);
  useEffect(() => {
    api.get<StatsResp>('/media/stats').then((d) => setStats(d)).catch(() => {});
  }, [tick]);

  const openDetail = async (mediaId: number) => {
    try { const d = await api.get<MediaDetail>('/media/' + mediaId); setDetail(d); }
    catch (e: unknown) { toast.push('error', (e as Error).message); }
  };

  const toggleSort = (key: string) => {
    if (sort === key) setOrder(order === 'asc' ? 'desc' : 'asc');
    else { setSort(key); setOrder('desc'); }
    setPage(1);
  };

  const toggleSelect = (id: number) => {
    setSelected((prev) => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  };

  const doDeleteSelected = async () => {
    if (!confirmDelete) return; setBusy(true);
    try {
      const ids = confirmDelete.map((m) => m.id);
      const res = await api.post<{ deleted: number; skipped: number; errors: string[] }>('/media/bulk-delete', { ids });
      toast.push('success', 'Видалено: ' + res.deleted + (res.skipped > 0 ? ', пропущено: ' + res.skipped : ''));
      setConfirmDelete(null); setSelected(new Set()); setTick((t) => t + 1);
    } catch (e: unknown) { toast.push('error', (e as Error).message); }
    finally { setBusy(false); }
  };

  const openCleanupDialog = async () => {
    setBusy(true);
    try {
      const p = await api.get<CleanupPreview>('/media/cleanup-unused/preview');
      if (p.count === 0) {
        toast.push('info', 'Немає медіа без привʼязки для видалення');
        return;
      }
      setCleanupPreview(p);
      setConfirmCleanup(true);
    } catch (e: unknown) { toast.push('error', (e as Error).message); }
    finally { setBusy(false); }
  };

  const doCleanup = async () => {
    setBusy(true);
    try {
      const d = await api.post<CleanupResult>('/media/cleanup-unused', {});
      if (d.message && d.deleted === 0) {
        toast.push('info', d.message);
      } else {
        const errPart = d.errors?.length ? ', помилок: ' + d.errors.length : '';
        toast.push(
          'success',
          'Видалено ' + d.deleted + ' (' + formatSize(d.deleted_size) + ')'
            + (d.skipped ? ', пропущено: ' + d.skipped : '')
            + errPart,
        );
      }
      setConfirmCleanup(false); setCleanupPreview(null); setTick((t) => t + 1);
    } catch (e: unknown) { toast.push('error', (e as Error).message); }
    finally { setBusy(false); }
  };

  const statusBadge = (s: string) => {
    const tones: Record<string, 'green' | 'gray' | 'red' | 'blue' | 'yellow'> = { used: 'green', unused: 'gray', missing: 'red' };
    const labels: Record<string, string> = { used: 'Використовується', unused: 'Не використовується', missing: 'Файл відсутній' };
    return <Badge tone={tones[s] || 'gray'}>{labels[s] || s}</Badge>;
  };

  return (
    <div>
      <PageHeader title="Медіа" actions={
        <div className="flex gap-2 items-center">
          {stats && (
            <span className="text-xs text-gray-500">
              {stats.total} файлів · {formatSize(stats.total_size)}
              {stats.unused > 0 && ' · ' + stats.unused + ' невикористаних'}
            </span>
          )}
          <Button variant="secondary" onClick={openCleanupDialog} disabled={busy}>
            Очистити медіа без привʼязки
          </Button>
          <Button variant="secondary" onClick={() => setTick((t) => t + 1)}>Оновити</Button>
        </div>
      } />

      <div className="bg-white border border-gray-200 rounded-lg p-3 mb-4 flex flex-wrap gap-3 items-end">
        <div className="w-56">
          <label className="block text-xs text-gray-500 mb-1">Пошук</label>
          <Input value={search} onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') { setPage(1); setAppliedSearch(search); } }}
            placeholder="Назва файлу..." />
        </div>
        <div className="w-36">
          <label className="block text-xs text-gray-500 mb-1">Тип</label>
          <Select value={mimeFilter} onChange={(e) => { setPage(1); setMimeFilter(e.target.value); }}>
            {TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
          </Select>
        </div>
        <div className="w-52">
          <label className="block text-xs text-gray-500 mb-1">Призначення</label>
          <Select value={categoryFilter} onChange={(e) => { setPage(1); setCategoryFilter(e.target.value); }}>
            {CATEGORY_FILTERS.map((f) => {
              const count = stats && f.value === 'products' ? stats.category_products
                : stats && f.value === 'other' ? stats.category_other
                : stats ? stats.total : null;
              const suffix = count != null && f.value !== 'all' ? ` (${count})` : '';
              return <option key={f.value} value={f.value}>{f.label}{suffix}</option>;
            })}
          </Select>
        </div>
        <div className="w-44">
          <label className="block text-xs text-gray-500 mb-1">Статус</label>
          <Select value={usageFilter} onChange={(e) => { setPage(1); setUsageFilter(e.target.value); }}>
            {STATUS_FILTERS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
          </Select>
        </div>
        <Button variant="secondary" onClick={() => { setPage(1); setAppliedSearch(search); }}>Застосувати</Button>
        <Button variant="ghost" onClick={() => {
          setSearch(''); setAppliedSearch(''); setMimeFilter('');
          setCategoryFilter('all'); setUsageFilter('all'); setPage(1);
        }}>Скинути</Button>
      </div>

      {error && <ErrorState message={error} onRetry={() => fetchData()} />}
      {!error && loading && !data && <LoadingState label="Завантаження медіа..." />}
      {!error && data && data.items.length === 0 && <EmptyState title="Медіа не знайдено" />}

      {selected.size > 0 && (
        <div className="bg-blue-50 border border-blue-200 rounded-lg px-4 py-3 mb-4 flex items-center gap-4">
          <span className="text-sm font-medium text-blue-800">Вибрано: {selected.size}</span>
          <Button size="sm" variant="danger" onClick={() => {
            const items = data?.items.filter((m) => selected.has(m.id)) || [];
            setConfirmDelete(items);
          }}>Видалити вибране</Button>
          <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>Скасувати вибір</Button>
        </div>
      )}

      {!error && data && data.items.length > 0 && (
        <div className="bg-white border border-gray-200 rounded-lg overflow-hidden">
          <table className="w-full text-sm">
            <thead>
              <tr className="bg-gray-50 border-b border-gray-200">
                <th className="px-3 py-2.5 text-left w-10">
                  <input type="checkbox" className="accent-blue-600"
                    checked={data.items.length > 0 && selected.size === data.items.length}
                    onChange={() => {
                      if (selected.size === data.items.length) setSelected(new Set());
                      else setSelected(new Set(data.items.map((m) => m.id)));
                    }} />
                </th>
                <th className="px-3 py-2.5 text-left text-xs uppercase tracking-wide text-gray-500">Превью</th>
                <th className="px-3 py-2.5 text-left text-xs uppercase tracking-wide text-gray-500 cursor-pointer hover:text-gray-900" onClick={() => toggleSort('filename')}>
                  Файл {sort === 'filename' ? (order === 'asc' ? '↑' : '↓') : ''}
                </th>
                <th className="px-3 py-2.5 text-left text-xs uppercase tracking-wide text-gray-500 cursor-pointer hover:text-gray-900" onClick={() => toggleSort('mime_type')}>
                  Тип {sort === 'mime_type' ? (order === 'asc' ? '↑' : '↓') : ''}
                </th>
                <th className="px-3 py-2.5 text-left text-xs uppercase tracking-wide text-gray-500 cursor-pointer hover:text-gray-900" onClick={() => toggleSort('size_bytes')}>
                  Розмір {sort === 'size_bytes' ? (order === 'asc' ? '↑' : '↓') : ''}
                </th>
                <th className="px-3 py-2.5 text-left text-xs uppercase tracking-wide text-gray-500 cursor-pointer hover:text-gray-900" onClick={() => toggleSort('usage_count')}>
                  Використання {sort === 'usage_count' ? (order === 'asc' ? '↑' : '↓') : ''}
                </th>
                <th className="px-3 py-2.5 text-left text-xs uppercase tracking-wide text-gray-500">Статус</th>
                <th className="px-3 py-2.5 text-left text-xs uppercase tracking-wide text-gray-500 cursor-pointer hover:text-gray-900" onClick={() => toggleSort('created_at')}>
                  Додано {sort === 'created_at' ? (order === 'asc' ? '↑' : '↓') : ''}
                </th>
                <th className="px-3 py-2.5 text-left w-16"></th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((m) => (
                <tr key={m.id} className="border-b border-gray-100 hover:bg-gray-50">
                  <td className="px-3 py-2.5"><input type="checkbox" className="accent-blue-600"
                    checked={selected.has(m.id)} onChange={() => toggleSelect(m.id)} /></td>
                  <td className="px-3 py-2.5">
                    <div className="w-10 h-10 bg-gray-100 rounded overflow-hidden">
                      {m.mime_type.startsWith('image/') ? (
                        <img src={m.url} alt={m.filename} className="w-full h-full object-cover" loading="lazy" />
                      ) : (
                        <div className="w-full h-full flex items-center justify-center text-gray-400 text-xs">?</div>
                      )}
                    </div>
                  </td>
                  <td className="px-3 py-2.5 text-sm font-medium truncate max-w-[200px]" title={m.filename}>{m.filename}</td>
                  <td className="px-3 py-2.5"><Badge tone="gray">{mimeShort(m.mime_type)}</Badge></td>
                  <td className="px-3 py-2.5 text-sm text-gray-600 tabular-nums whitespace-nowrap">{formatSize(m.size_bytes)}</td>
                  <td className="px-3 py-2.5"><Badge tone={m.usage_count > 0 ? 'green' : 'gray'}>{m.usage_count > 0 ? 'Так' : 'Ні'}</Badge></td>
                  <td className="px-3 py-2.5">{statusBadge(m.status || (m.usage_count > 0 ? 'used' : 'unused'))}</td>
                  <td className="px-3 py-2.5 text-sm text-gray-500 whitespace-nowrap">{formatDateTime(m.created_at)}</td>
                  <td className="px-3 py-2.5">
                    <button onClick={() => openDetail(m.id)} className="text-gray-400 hover:text-gray-700 text-lg" title="Деталі">⋯</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {data && (
        <div className="mt-4">
          <Pagination page={data.page} pages={data.pages} total={data.total}
            onPage={(p) => setPage(p)} pageSize={perPage}
            onPageSizeChange={(n) => { setPerPage(n); setPage(1); }}
            pageSizeOptions={PER_PAGE_OPTIONS} />
        </div>
      )}

      <Modal open={!!detail} title={detail?.media.filename || 'Деталі'} onClose={() => setDetail(null)} wide>
        {detail && (
          <div className="space-y-4">
            <div className="flex gap-4">
              {detail.media.mime_type.startsWith('image/') ? (
                <img src={detail.media.url} alt={detail.media.filename} className="w-48 h-48 object-cover rounded border" />
              ) : (
                <div className="w-48 h-48 bg-gray-100 flex items-center justify-center rounded border"><span className="text-4xl text-gray-400">📄</span></div>
              )}
              <div className="flex-1 text-sm space-y-1.5">
                <div><span className="text-gray-500">Файл:</span> {detail.media.filename}</div>
                <div><span className="text-gray-500">Тип:</span> {detail.media.mime_type}</div>
                <div><span className="text-gray-500">Розмір:</span> {formatSize(detail.media.size_bytes)}</div>
                {detail.media.width && detail.media.height && <div><span className="text-gray-500">Розміри:</span> {detail.media.width}×{detail.media.height}</div>}
                <div><span className="text-gray-500">Створено:</span> {formatDateTime(detail.media.created_at)}</div>
                <div><span className="text-gray-500">Шлях:</span> <code className="text-xs bg-gray-100 px-1 rounded">{detail.media.storage_path}</code></div>
                {detail.media.sha256 && <div><span className="text-gray-500">SHA-256:</span> <code className="text-xs bg-gray-100 px-1 rounded">{detail.media.sha256.substring(0, 16)}...</code></div>}
              </div>
            </div>
            <div><h3 className="font-medium text-sm text-gray-700 mb-2">Використання у товарах</h3>
              {detail.usage.length === 0 ? (
                <p className="text-sm text-gray-400 italic">Не використовується</p>
              ) : (
                <div className="space-y-1">
                  {detail.usage.map((u) => (
                    <div key={u.product_id} className="text-sm bg-gray-50 rounded px-3 py-1.5 flex items-center gap-2">
                      <Badge tone="green">Товар</Badge>
                      <span>{u.product_name}</span>
                      <span className="text-xs text-gray-400">(ID: {u.product_id})</span>
                      {u.is_primary && <Badge tone="blue">Осн.</Badge>}
                    </div>
                  ))}
                </div>
              )}
            </div>
            {(detail.slides?.length ?? 0) > 0 && (
              <div><h3 className="font-medium text-sm text-gray-700 mb-2">Використання у слайдері</h3>
                <div className="space-y-1">
                  {detail.slides!.map((s) => (
                    <div key={s.id} className="text-sm bg-gray-50 rounded px-3 py-1.5 flex items-center gap-2">
                      <Badge tone="blue">Слайд</Badge>
                      <span>{s.title || '(без назви)'}</span>
                      <span className="text-xs text-gray-400">(ID: {s.id})</span>
                      {!s.is_active && <Badge tone="gray">Неактивний</Badge>}
                    </div>
                  ))}
                </div>
              </div>
            )}
            {(detail.categories?.length ?? 0) > 0 && (
              <div><h3 className="font-medium text-sm text-gray-700 mb-2">Використання у категоріях</h3>
                <div className="space-y-1">
                  {detail.categories!.map((c) => (
                    <div key={c.id} className="text-sm bg-gray-50 rounded px-3 py-1.5 flex items-center gap-2">
                      <Badge tone="blue">Категорія</Badge>
                      <span>{c.name}</span>
                      <span className="text-xs text-gray-400">(ID: {c.id})</span>
                    </div>
                  ))}
                </div>
              </div>
            )}
            <div className="flex justify-end gap-2 pt-2 border-t">
              {detail.usage.length === 0 && (detail.slides?.length ?? 0) === 0 && (detail.categories?.length ?? 0) === 0 && (
                <Button variant="danger" onClick={async () => {
                  try {
                    await api.delete('/media/' + detail.media.id);
                    toast.push('success', 'Файл видалено'); setDetail(null); setTick((t) => t + 1);
                  } catch (e: unknown) { toast.push('error', (e as Error).message); }
                }}>Видалити файл</Button>
              )}
              <Button variant="secondary" onClick={() => setDetail(null)}>Закрити</Button>
            </div>
          </div>
        )}
      </Modal>

      <ConfirmDialog open={!!confirmDelete} title="Видалити файли?"
        message={confirmDelete ? (confirmDelete.length === 1 ? 'Файл буде остаточно видалено.' : 'Буде видалено ' + confirmDelete.length + ' файлів. Використовувані файли будуть пропущені.') : ''}
        confirmLabel="Видалити" danger busy={busy} onConfirm={doDeleteSelected}
        onCancel={() => setConfirmDelete(null)} />

      <ConfirmDialog open={confirmCleanup} title="Очистити медіа без привʼязки?"
        message={cleanupPreview
          ? `Буде видалено ${cleanupPreview.count} файл(ів) (~${formatSize(cleanupPreview.total_size)}). `
            + 'Залишаться файли, привʼязані до товарів або слайдера головної. Продовжити?'
          : ''}
        confirmLabel="Видалити" danger busy={busy} onConfirm={doCleanup}
        onCancel={() => { setConfirmCleanup(false); setCleanupPreview(null); }} />
    </div>
  );
}
