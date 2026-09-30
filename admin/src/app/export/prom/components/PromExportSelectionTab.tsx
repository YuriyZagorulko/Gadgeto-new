'use client';

/**
 * Prom.ua → Settings → "Експорт товарів"
 *
 * Export CONFIGURATION, not a second product catalogue: the actual products are
 * derived from (selected internal categories + maximum product limit + the
 * canonical export gates) by the feed generator itself.
 *
 * The allocation below mirrors `backend/app/channels/prom/export_selection.allocate`
 * exactly so the number shown before saving equals the number the server
 * computes; after saving, the server's own preview replaces these values.
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import { api, qs } from '@/lib/api';
import { Button, Input, LoadingState, ErrorState, useToast } from '@/components/ui';
import {
  DEFAULT_PAGE_SIZE, DEFAULT_SORT_BY, DEFAULT_SORT_DIRECTION, categorySortLabel,
  nextSort, toggleCategory, totalPages,
  type CategorySort, type CategorySortBy,
} from '@/lib/promExportCategoryOrder';

type PreviewCategory = {
  category_id: number;
  name: string;
  path_exists: boolean;
  is_active: boolean;
  available: number;
  export_count: number;
};
type Preview = {
  limit: number;
  total_available: number;
  total_selected: number;
  truncated: boolean;
  categories: PreviewCategory[];
};
type SelectionResp = { ok: boolean; limit: number; selected: number[]; preview: Preview };
type PickerItem = {
  id: number; parent_id: number | null; name: string;
  /** "Товарів": export-eligible (published + in stock), NOT limit-capped */
  product_count: number;
  /** "Всего товарів": all products in the category, informational only */
  total_count: number;
  /** diagnostic only — published but unavailable; never exported */
  out_of_stock_count: number;
  selected: boolean;
};
type PickerResp = {
  ok: boolean; items: PickerItem[]; selected: number[];
  total_categories: number; page: number; page_size: number;
};

const DEFAULT_LIMIT = 10000;

const nf = new Intl.NumberFormat('uk-UA');

/** Mirror of the backend allocate(): fill categories in order until the limit is spent. */
function allocate(
  available: Record<number, number>,
  categoryIds: number[],
  limit: number,
): Record<number, number> {
  let remaining = Math.max(0, limit);
  const out: Record<number, number> = {};
  for (const cid of categoryIds) {
    if (remaining <= 0) break;
    const want = available[cid] ?? 0;
    const take = Math.min(want, remaining);
    if (take <= 0) continue;
    out[cid] = take;
    remaining -= take;
  }
  return out;
}

export default function PromExportSelectionTab() {
  const toast = useToast();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  const [limitInput, setLimitInput] = useState(String(DEFAULT_LIMIT));
  const [selected, setSelected] = useState<number[]>([]);
  /** categoryId -> eligible (export-gated) product count */
  const [eligible, setEligible] = useState<Record<number, number>>({});
  /** categoryId -> display name, for rows whose category was deleted */
  const [names, setNames] = useState<Record<number, string>>({});
  /** authoritative preview from the server, used until the user edits */
  const [serverPreview, setServerPreview] = useState<Preview | null>(null);
  const [dirty, setDirty] = useState(false);

  const [search, setSearch] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [sort, setSort] = useState<CategorySort>({
    sortBy: DEFAULT_SORT_BY, direction: DEFAULT_SORT_DIRECTION,
  });
  const [page, setPage] = useState(1);
  const [pageSize] = useState(DEFAULT_PAGE_SIZE);
  const [totalCategories, setTotalCategories] = useState(0);
  const [showOutOfStock, setShowOutOfStock] = useState(false);
  const [picker, setPicker] = useState<PickerItem[]>([]);
  const [pickerLoading, setPickerLoading] = useState(false);

  const limit = (() => {
    const n = parseInt(limitInput, 10);
    return Number.isFinite(n) && n > 0 ? n : DEFAULT_LIMIT;
  })();
  const limitInvalid = !Number.isInteger(parseInt(limitInput, 10)) ||
    parseInt(limitInput, 10) <= 0 || limitInput.trim() === '';

  const loadSelection = useCallback(async () => {
    setLoading(true); setError('');
    try {
      const d = await api.get<SelectionResp>('/export/channels/prom/export/category-selection');
      setLimitInput(String(d.limit ?? DEFAULT_LIMIT));
      setSelected(d.selected ?? []);
      setServerPreview(d.preview);
      setDirty(false);
      const map: Record<number, number> = {};
      const nm: Record<number, string> = {};
      for (const c of d.preview?.categories ?? []) {
        map[c.category_id] = c.available;
        nm[c.category_id] = c.name;
      }
      setEligible(map); setNames(nm);
    } catch (e: any) {
      setError(e.message || 'Помилка завантаження налаштувань експорту');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { loadSelection(); }, [loadSelection]);

  /**
   * Load ONE page of the globally aggregated, globally sorted category table.
   * Ordering/counting/search happen in the database over the complete product
   * set; this client never re-sorts, so a category outside the current page
   * can still surface as the largest one when sorted.
   */
  const loadPicker = useCallback(async (opts?: { term?: string; dir?: CategorySort; p?: number }) => {
    const term = opts?.term ?? search;
    const srt = opts?.dir ?? sort;
    const pg = opts?.p ?? page;
    setPickerLoading(true);
    try {
      const d = await api.get<PickerResp>(
        '/export/channels/prom/export/selection-categories' + qs({
          search: term || undefined,
          sort_by: srt.sortBy,
          sort_direction: srt.direction,
          page: pg,
          page_size: pageSize,
        }));
      setPicker(d.items ?? []);
      setTotalCategories(d.total_categories ?? 0);
      setPage(d.page ?? pg);
      setEligible((prev) => {
        const next = { ...prev };
        for (const it of d.items ?? []) next[it.id] = it.product_count;
        return next;
      });
    } catch { /* the picker is optional; the selection table still works */ }
    finally { setPickerLoading(false); }
  }, [search, sort, page, pageSize]);

  useEffect(() => { if (!loading) loadPicker({ term: '', dir: { sortBy: DEFAULT_SORT_BY, direction: DEFAULT_SORT_DIRECTION }, p: 1 }); },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [loading]);

  // Preview: authoritative server numbers until the user edits, then the local
  // mirror of the identical algorithm.
  const quotas = useMemo(
    () => allocate(eligible, selected, limit),
    [eligible, selected, limit],
  );
  const totalAvailable = useMemo(
    () => selected.reduce((s, c) => s + (eligible[c] ?? 0), 0),
    [selected, eligible],
  );
  const totalSelected = useMemo(
    () => selected.reduce((s, c) => s + (quotas[c] ?? 0), 0),
    [selected, quotas],
  );

  const rows = selected.map((cid) => ({
    id: cid,
    name: names[cid] ?? `#${cid}`,
    available: eligible[cid] ?? 0,
    exportCount: quotas[cid] ?? 0,
  }));

  /**
   * Select/deselect from the picker. Deselecting is supported: the checkbox
   * stays interactive and the allocation (total, progress bar, per-category
   * rows) recalculates immediately. The list is then refetched so the
   * selected-first ordering is recomputed GLOBALLY by the backend — a
   * client-side re-sort could only ever order the current page.
   */
  const toggle = (id: number) => {
    setSelected((p) => toggleCategory(p, id));
    setDirty(true);
    loadPicker();
  };

  const removeCategory = (id: number) => {
    setSelected((p) => p.filter((x) => x !== id));
    setDirty(true);
    loadPicker();
  };

  const save = async () => {
    if (limitInvalid) return;
    setSaving(true);
    try {
      const d = await api.put<{ ok: boolean; preview: Preview }>(
        '/export/channels/prom/export/category-selection',
        { limit, selected });
      setServerPreview(d.preview);
      setSelected((d.preview.categories ?? []).map((c) => c.category_id));
      const map: Record<number, number> = {}; const nm: Record<number, string> = {};
      for (const c of d.preview.categories ?? []) { map[c.category_id] = c.available; nm[c.category_id] = c.name; }
      setEligible(map); setNames(nm);
      setDirty(false);
      toast.push('success', `Налаштування експорту збережено: ${nf.format(d.preview.total_selected)} товарів`);
      loadPicker({ p: 1 });
    } catch (e: any) {
      toast.push('error', e.message || 'Помилка збереження');
    } finally { setSaving(false); }
  };

  if (loading) return <LoadingState label="Завантаження налаштувань експорту..." />;
  if (error) return <ErrorState message={error} onRetry={loadSelection} />;

  const pct = limit > 0 ? Math.min(100, Math.round((totalSelected / limit) * 100)) : 0;
  const preview = dirty ? null : serverPreview;
  const effectiveAvailable = preview && !selected.length
    ? preview.total_available : totalAvailable;
  const effectiveSelected = preview && !selected.length
    ? preview.total_selected : totalSelected;
  const capped = effectiveSelected > limit;

  return (
    <div className="space-y-6">
      {/* ── Maximum products ── */}
      <div className="bg-white rounded-lg border border-gray-200 p-6">
        <h2 className="text-base font-semibold text-gray-900 mb-1">Максимальна кількість товарів</h2>
        <p className="text-xs text-gray-500 mb-4">
          Товари для експорту визначаються автоматично за вибраними категоріями та цим обмеженням.
        </p>
        <div className="flex flex-wrap items-end gap-4">
          <div>
            <label className="block text-xs text-gray-500 mb-1">Максимум товарів для експорту</label>
            <Input
              type="number" min={1} value={limitInput}
              onChange={(e) => { setLimitInput(e.target.value); setDirty(true); }}
              className="w-40" />
          </div>
          {limitInvalid && (
            <span className="text-xs text-red-600">Введіть додатне ціле число</span>
          )}
        </div>

        <div className="mt-5">
          <div className="flex items-center justify-between text-sm text-gray-600 mb-1">
            <span>Товарів у експорті</span>
            <span className="font-medium">
              {nf.format(Math.min(effectiveSelected, limit))} / {nf.format(limit)}
            </span>
          </div>
          <div className="w-full h-2 bg-gray-100 rounded-full overflow-hidden">
            <div className="h-full bg-blue-600 transition-all" style={{ width: `${pct}%` }} />
          </div>
          <p className="text-xs text-gray-500 mt-2">
            {selected.length === 0
              ? `Доступно до експорту ${nf.format(effectiveAvailable)} товарів (усі категорії).`
              : `Доступно у вибраних категоріях: ${nf.format(effectiveAvailable)}.`}
            {capped && ` Обмеження — у експорт потрапить лише ${nf.format(limit)} товарів.`}
          </p>
        </div>
      </div>

      {/* ── Selected categories ── */}
      <div className="bg-white rounded-lg border border-gray-200 p-6">
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-base font-semibold text-gray-900">Категорії, включені в експорт</h2>
          <Button onClick={save} disabled={saving || limitInvalid || !dirty}>
            {saving ? 'Збереження...' : 'Зберегти'}
          </Button>
        </div>

        {rows.length === 0 ? (
          <p className="text-sm text-gray-500">
            Категорії не вибрано — експортуватимуться всі доступні товари за канонічним порядком,
            але не більше за встановлений максимум.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-gray-200 text-left text-gray-500">
                  <th className="py-2">Категорія</th>
                  <th className="py-2 text-right">Доступно товарів</th>
                  <th className="py-2 text-right">Потрапить в експорт</th>
                  <th className="py-2 w-24"></th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.id} className="border-b border-gray-50">
                    <td className="py-2 font-medium">{r.name}</td>
                    <td className="py-2 text-right font-mono">{nf.format(r.available)}</td>
                    <td className="py-2 text-right font-mono">
                      {nf.format(r.exportCount)}
                      {r.exportCount < r.available && (
                        <span className="ml-1 text-xs text-amber-600">
                          (обмеження)
                        </span>
                      )}
                    </td>
                    <td className="py-2 text-right">
                      <button onClick={() => removeCategory(r.id)}
                        className="text-xs text-red-600 hover:underline">Видалити</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* ── Category picker ── */}
      <div className="bg-white rounded-lg border border-gray-200 p-6">
        <h2 className="text-base font-semibold text-gray-900 mb-3">Додати категорії</h2>
        <div className="flex flex-wrap items-end gap-2 mb-3">
          <Input
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') { setSearch(searchInput); setPage(1); loadPicker({ term: searchInput, p: 1 }); }
            }}
            placeholder="Пошук категорії..."
            className="w-64"
          />
          <Button variant="secondary" disabled={pickerLoading}
            onClick={() => { setSearch(searchInput); setPage(1); loadPicker({ term: searchInput, p: 1 }); }}>
            {pickerLoading ? 'Пошук...' : 'Знайти'}
          </Button>
          <label className="flex items-center gap-2 text-xs text-gray-600 ml-2 cursor-pointer">
            <input type="checkbox" checked={showOutOfStock}
              onChange={(e) => setShowOutOfStock(e.target.checked)} />
            Показати товари без наявності
          </label>
        </div>
        {showOutOfStock && (
          <p className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded px-3 py-2 mb-3">
            Опубліковані, але <strong>не в наявності</strong> товари показані лише
            для інформації — вони <strong>ніколи не потрапляють в експорт Prom.ua</strong>.
            Експорт містить лише опубліковані товари, що є в наявності.
          </p>
        )}

        {picker.length === 0 && !pickerLoading && (
          <p className="text-sm text-gray-500">Нічого не знайдено</p>
        )}

        <div className="max-h-80 overflow-y-auto border border-gray-100 rounded">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-gray-50 text-xs text-gray-500">
              <tr>
                <th className="text-left font-medium px-3 py-2">Категорія</th>
                <th className="text-right font-medium px-3 py-2 w-28">
                  <button type="button"
                    onClick={() => {
                      const s = nextSort(sort, 'exportable');
                      setSort(s); setPage(1); loadPicker({ dir: s, p: 1 });
                    }}
                    title="Опубліковані та в наявності — саме це потрапляє в експорт"
                    className="inline-flex items-center gap-1 hover:text-gray-700">
                    {categorySortLabel('Товарів', sort, 'exportable')}
                  </button>
                </th>
                <th className="text-right font-medium px-3 py-2 w-32">
                  <button type="button"
                    onClick={() => {
                      const s = nextSort(sort, 'total');
                      setSort(s); setPage(1); loadPicker({ dir: s, p: 1 });
                    }}
                    title="Усі товари категорії, незалежно від наявності та публікації"
                    className="inline-flex items-center gap-1 hover:text-gray-700">
                    {categorySortLabel('Всего товарів', sort, 'total')}
                  </button>
                </th>
              </tr>
            </thead>
            <tbody>
              {picker.map((c) => {
                const isSel = selected.includes(c.id);
                return (
                  <tr key={c.id}
                    className="hover:bg-gray-50 cursor-pointer"
                    onClick={() => toggle(c.id)}>
                    <td className="px-3 py-2">
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input type="checkbox" checked={isSel}
                          onChange={() => toggle(c.id)}
                          onClick={(e) => e.stopPropagation()} />
                        <span>{c.name}</span>
                      </label>
                    </td>
                    <td className="px-3 py-2 text-right font-mono text-xs">
                      <span className={c.product_count === 0 ? 'text-gray-400' : 'text-gray-700 font-semibold'}>
                        {nf.format(c.product_count)}
                      </span>
                      {showOutOfStock && c.out_of_stock_count > 0 && (
                        <div className="text-[11px] text-gray-400 font-sans">
                          +{nf.format(c.out_of_stock_count)} без наявності
                        </div>
                      )}
                    </td>
                    <td className="px-3 py-2 text-right font-mono text-xs text-gray-500">
                      {nf.format(c.total_count)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        <div className="flex items-center justify-between mt-2 text-xs text-gray-500">
          <span>
            Сторінка {page} з {totalPages(totalCategories, pageSize)} · усього категорій: {nf.format(totalCategories)}
          </span>
          <div className="flex gap-2">
            <Button variant="secondary" disabled={pickerLoading || page <= 1}
              onClick={() => { const p = page - 1; setPage(p); loadPicker({ p }); }}>
              Назад
            </Button>
            <Button variant="secondary"
              disabled={pickerLoading || page >= totalPages(totalCategories, pageSize)}
              onClick={() => { const p = page + 1; setPage(p); loadPicker({ p }); }}>
              Далі
            </Button>
          </div>
        </div>
        <p className="text-xs text-gray-500 mt-2">
          «Товарів» — опубліковані та в наявності товари, які реально потрапляють в
          експорт Prom.ua. «Всего товарів» — усі товари категорії, незалежно від
          наявності та публікації (довідкова величина, на експорт не впливає).
          Обидва лічильники рахуються по всьому каталозі, а не лише на поточній
          сторінці; сортування виконується за всіма категоріями.
          Категорії, вже обрані, завжди показуються першими.
        </p>
      </div>
    </div>
  );
}
