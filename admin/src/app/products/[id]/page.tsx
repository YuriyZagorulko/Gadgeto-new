'use client';

import { useCallback, useEffect, useState } from 'react';
import { useParams } from 'next/navigation';
import CategorySelect from '@/components/CategorySelect';
import ImageManager from '@/components/editor/ImageManager';
import CustomFieldsEditor from '@/components/editor/CustomFieldsEditor';
import AttributesEditor from '@/components/editor/AttributesEditor';
import VariationsEditor from '@/components/editor/VariationsEditor';
import ReviewsEditor from '@/components/editor/ReviewsEditor';
import SeoFields from '@/components/editor/SeoFields';
import { buildGeneralPayload } from '@/lib/productEditor';
import type { CustomField } from '@/components/editor/CustomFieldsEditor';
import type { AttrRow } from '@/components/editor/AttributesEditor';
import type { VariationRow } from '@/components/editor/VariationsEditor';
import type { ReviewRow } from '@/components/editor/ReviewsEditor';
import type { SeoData } from '@/components/editor/SeoFields';
import type { EditorImage } from '@/components/editor/ImageManager';

function Field({ label, children, hint }: { label: string; children: React.ReactNode; hint?: string }) {
  return (
    <label className="block">
      <span className="block text-sm font-medium text-gray-700 mb-1">{label}</span>
      {children}
      {hint && <span className="block text-xs text-gray-500 mt-1">{hint}</span>}
    </label>
  );
}

const inputCls = 'w-full rounded-lg border border-blue-200/50 bg-white/80 px-3 py-3 text-sm text-gray-900 placeholder-gray-400 focus:border-blue-400 focus:outline-none focus:ring-1 focus:ring-blue-400';

function Card({ title, children }: { title?: string; children: React.ReactNode }) {
  return (
    <div className="space-y-4 rounded-lg border border-blue-200/60 bg-blue-50/60 p-5 shadow-sm">
      {title && <h2 className="text-base font-semibold text-gray-800">{title}</h2>}
      {children}
    </div>
  );
}

// 050: protected content field wrapper — shows the source
// (Постачальник / Моє значення), the readonly supplier value and the
// "use supplier value" reset action. products.* itself stays the editable
// effective value (no separate name_my field).
function OverrideField({ label, field, value, supplierValue, isManual, onReset, children }: {
  label: string; field: string; value: string;
  supplierValue?: string | null; isManual?: boolean;
  onReset: (field: string) => void; children: React.ReactNode;
}) {
  return (
    <div className="block">
      <span className="block text-sm font-medium text-gray-700 mb-1">{label}</span>
      {children}
      <span className={`mt-1 inline-block rounded px-2 py-0.5 text-xs font-medium ${isManual ? 'bg-violet-100 text-violet-800' : 'bg-gray-100 text-gray-600'}`}>
        {`Джерело: ${isManual ? 'Моє значення' : 'Постачальник'}`}
      </span>
      {supplierValue !== undefined && supplierValue !== null && (
        <span className="block text-xs text-gray-500 mt-1">
          {`Значення постачальника: ${supplierValue === '' ? '—' : supplierValue}`}
        </span>
      )}
      {isManual && (
        <button type="button" onClick={() => onReset(field)}
          className="mt-1 text-xs font-medium text-blue-600 hover:text-blue-800 underline">
          Використати значення постачальника
        </button>
      )}
    </div>
  );
}

function ReadonlyRow({ label, value }: { label: string; value?: string | null }) {
  return (
    <div className="block">
      <span className="block text-sm font-medium text-gray-700 mb-1">{label}</span>
      <div className="w-full rounded-lg border border-gray-200 bg-gray-50 px-3 py-3 text-sm text-gray-700 whitespace-pre-wrap break-words">
        {value ?? '—'}
      </div>
    </div>
  );
}

const TABS: [string, string][] = [
  ['general', 'Моя картка'],
  ['attributes', 'Характеристики'],
  ['variations', 'Варіації'],
  ['reviews', 'Відгуки'],
  ['seo', 'SEO'],
  ['supplier', 'Постачальник'],
];
function getToken(): string {
  if (typeof window === 'undefined') return '';
  return localStorage.getItem('admin_token') || localStorage.getItem('auth_token') || '';
}

function headers(): Record<string, string> {
  const t = getToken();
  const h: Record<string, string> = { 'Content-Type': 'application/json' };
  if (t) h['Authorization'] = 'Bearer ' + t;
  return h;
}

// Money boundary: the DB and APIs store prices as integer kopiykas (minor
// units), while the editor inputs are labelled in hryvnyas (₴). Convert only
// at these two explicit points — on load (kopiykas → ₴) and on save
// (₴ → kopiykas) — mirroring components/ProductForm.tsx.
const money = (kop: number | null | undefined): number | null =>
  kop === null || kop === undefined ? null : kop / 100;
const toKop = (uah: number | string | null | undefined): number | null => {
  if (uah === null || uah === undefined || uah === '') return null;
  return Math.round(Number(String(uah).replace(',', '.')) * 100);
};

const SECTIONS = ['general', 'pricing', 'inventory', 'categories', 'images', 'attributes', 'variations', 'seo', 'custom'] as const;

export default function ProductEditorPage() {
  const params = useParams<{ id: string }>();
  const id = params?.id;
  const apiBase = id ? `/api/products/${id}` : '';

  const [data, setData] = useState<any>(null);
  const [loadErr, setLoadErr] = useState('');
  const [tab, setTab] = useState('general');
  const [saving, setSaving] = useState(false);
  const [toast, setToast] = useState<{ ok: boolean; text: string } | null>(null);
  const [dirtySections, setDirtySections] = useState<Set<string>>(new Set());

  const p = data?.product ?? {};

  const markDirty = useCallback((s: string) => {
    setDirtySections((prev) => new Set(prev).add(s));
  }, []);

  const clearDirty = useCallback((s: string) => {
    setDirtySections((prev) => { const n = new Set(prev); n.delete(s); return n; });
  }, []);

  const setP = useCallback((patch: Record<string, unknown>) => {
    setData((d: any) => ({ ...d, product: { ...d.product, ...patch } }));
    markDirty('general');
  }, [markDirty]);

  const saveSection = useCallback(async (section: string, body: unknown) => {
    const res = await fetch(`${apiBase}/${section}`, {
      method: 'PUT',
      headers: headers(),
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      throw new Error(d.detail || `HTTP ${res.status}`);
    }
    clearDirty(section);
  }, [apiBase, clearDirty]);

  const load = useCallback(async () => {
    if (!id) return;
    try {
      setLoadErr('');
      const res = await fetch(`/api/products/${id}/editor`, { headers: headers() });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || `HTTP ${res.status}`);
      }
      const d = await res.json();
      // Editor inputs are in ₴ — convert stored kopiykas to major units.
      if (d?.product) {
        d.product.price = money(d.product.price);
        d.product.sale_price = money(d.product.sale_price);
        d.product.purchase_cost = money(d.product.purchase_cost);
      }
      // Normalize raw product_attributes rows into the editor row shape so
      // every row has a stable React key (product_attributes.id) and the
      // camelCase fields AttributesEditor expects.
      d.attributesEditor = ((d?.attributes ?? []) as Array<Record<string, unknown>>).map(
        (a): AttrRow => ({
          key: 'attr-' + a.id,
          id: a.id as number | undefined,
          attributeId: (a.attribute_id as number) ?? null,
          attributeName: a.attribute_name as string | undefined,
          valueText: ((a.value_text ?? a.attribute_value ?? '') as string),
          valueId: (a.attribute_value_id as number | null) ?? null,
        }),
      );
      setData(d);
      setDirtySections(new Set());
    } catch (e: any) {
      setLoadErr(e.message || 'Помилка завантаження');
    }
  }, [id]);

  // 050: reset one manual override to the latest supplier snapshot.
  const resetOverride = useCallback(async (field: string) => {
    if (!id) return;
    try {
      const res = await fetch(`${apiBase}/overrides/${field}`, {
        method: 'DELETE',
        headers: headers(),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || `HTTP ${res.status}`);
      }
      await load();
      setToast({ ok: true, text: 'Повернуто значення постачальника.' });
    } catch (e: any) {
      setToast({ ok: false, text: e.message || 'Помилка скидання' });
    }
  }, [apiBase, id, load]);

  // Full product reset to supplier snapshot.
  const resetToSupplier = useCallback(async () => {
    if (!id || !data?.has_supplier) return;
    if (!window.confirm(
      'Це скине всі налаштовані поля картки товару до даних постачальника:\n\n' +
      '• назву, опис, короткий опис\n' +
      '• SEO-поля\n' +
      '• зображення (ручні буде видалено, порядок постачальника відновлено)\n' +
      '• приховування зображень\n\n' +
      'Цю дію не можна скасувати.'
    )) return;
    try {
      setSaving(true);
      const res = await fetch(`${apiBase}/reset-to-supplier`, {
        method: 'POST',
        headers: headers(),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || `HTTP ${res.status}`);
      }
      await load();
      setToast({ ok: true, text: 'Товар відновлено до даних постачальника.' });
    } catch (e: any) {
      setToast({ ok: false, text: e.message || 'Помилка повного скидання' });
    } finally {
      setSaving(false);
    }
  }, [apiBase, id, data, load]);

  useEffect(() => { if (id) load(); }, [id, load]);

  useEffect(() => {
    if (toast) { const t = setTimeout(() => setToast(null), 3000); return () => clearTimeout(t); }
  }, [toast]);

  const handleSave = useCallback(async () => {
    if (!id) return;
    setSaving(true);
    try {
      const dirty = [...dirtySections];
      if (dirty.length === 0) {
        setToast({ ok: true, text: 'Немає змін для збереження.' });
        setSaving(false);
        return;
      }
      for (const section of dirty) {
        let body: unknown = {};
        if (section === 'general') {
          // Slug handling (unchanged value -> no-op, new value -> 301 alias for
          // the old URL) lives in buildGeneralPayload; see lib/productEditor.ts.
          body = buildGeneralPayload(p);
        } else if (section === 'pricing') {
          body = { price: toKop(p.price), sale_price: toKop(p.sale_price), purchase_cost: toKop(p.purchase_cost), sale_start: p.sale_start_at, sale_end: p.sale_end_at };
        } else if (section === 'inventory') {
          body = { stock_qty: p.stock_qty, stock_status: p.stock_status, manage_stock: p.manage_stock, allow_backorders: p.allow_backorders, low_stock_threshold: p.low_stock_threshold, barcode: p.barcode, supplier_sku: p.supplier_sku, supplier_id: p.supplier_id, warehouse: p.warehouse };
        } else if (section === 'categories') {
          body = { category_ids: data.category_ids ?? [] };
        } else if (section === 'images') {
          body = { images: data.imagesEditor ?? data.images ?? [] };
        } else if (section === 'attributes') {
          // Backend ed_attributes expects { rows: [...] } (DELETE + re-insert).
          body = { rows: data.attributesEditor ?? data.attributes ?? [] };
        } else if (section === 'variations') {
          body = { variations: data.variationsEditor ?? data.variations ?? [] };
        } else if (section === 'seo') {
          body = data.seoEditor ?? {};
        } else if (section === 'custom') {
          const cf = data.customFieldsEditor ?? [];
          body = { custom_fields: cf };
        }
        await saveSection(section, body);
      }
      setToast({ ok: true, text: 'Збережено!' });
      await load();
    } catch (e: any) {
      setToast({ ok: false, text: e.message || 'Помилка збереження' });
    } finally {
      setSaving(false);
    }
  }, [id, data, p, dirtySections, saveSection, load]);
if (!id) return <div className="p-8 text-center text-red-400">ID товару не вказано</div>;
  if (loadErr) return <div className="p-8 text-center text-red-400">{loadErr}</div>;
  if (!data) return <div className="p-8 text-center text-gray-400">Завантаження…</div>;

  const hasDirty = dirtySections.size > 0;

  return (
    <div className="space-y-6 max-w-full">
      <div className="sticky top-0 z-30 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-blue-200/60 bg-white/90 px-4 py-3 shadow-md backdrop-blur">
        <div className="flex items-center gap-3 min-w-0">
          <h1 className="text-lg font-bold truncate text-gray-800">{p.name || 'Новий товар'}</h1>
          {hasDirty && <span className="shrink-0 rounded bg-yellow-100 px-2 py-0.5 text-xs font-medium text-yellow-800">Незбережені зміни</span>}
        </div>
        <div className="flex items-center gap-3 shrink-0">
          {data?.has_supplier === false && (
            <span className="rounded bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800">
              Без постачальника
            </span>
          )}
          {data?.has_supplier === true && (
            <button type="button" onClick={resetToSupplier} disabled={saving}
              className="rounded border border-red-300 bg-white px-3 py-2 text-sm font-medium text-red-700 hover:bg-red-50 disabled:opacity-50">
              Скинути до постачальника
            </button>
          )}
          {toast && <span className={`text-sm ${toast.ok ? 'text-green-600' : 'text-red-600'}`}>{toast.text}</span>}
          <button onClick={handleSave} disabled={saving}
            className="rounded bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50">
            {saving ? 'Збереження…' : 'Зберегти'}
          </button>
        </div>
      </div>

      <div className="flex flex-wrap gap-1 border-b border-gray-200">
        {TABS.map(([key, label]) => (
          <button key={key} onClick={() => setTab(key)}
            className={`px-4 py-2.5 text-sm font-medium rounded-t-md border-b-2 transition ${
              tab === key ? 'border-blue-500 text-blue-600 bg-blue-50/60' : 'border-transparent text-gray-600 hover:text-gray-900 hover:bg-gray-50'
            }`}>
            {label}
          </button>
        ))}
      </div>

      <div className="space-y-6">{tab === 'general' && (
          <div className="space-y-6">
            <Card title="Основна інформація">
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <OverrideField label="Назва товару *" field="name"
                  value={p.name ?? ''}
                  supplierValue={data?.supplier_snapshot?.name}
                  isManual={!!data?.manual_flags?.name}
                  onReset={resetOverride}>
                  <input className={inputCls} value={p.name ?? ''} onChange={e => setP({ name: e.target.value })} />
                </OverrideField>
                <Field label="SKU / Артикул"><input className={inputCls} value={p.sku ?? ''} onChange={e => setP({ sku: e.target.value })} /></Field>
                <Field label="Slug / URL" hint="Зміна slug створює 301-редирект зі старого URL на новий. Порожнє значення не збережеться.">
                  <input className={inputCls} value={p.slug ?? ''} onChange={e => setP({ slug: e.target.value })} />
                </Field>
                <Field label="Бренд">
                  <select className={inputCls} value={p.brand_id ?? ''} onChange={e => setP({ brand_id: e.target.value ? Number(e.target.value) : null })}>
                    <option value="">— без бренду —</option>
                    {(data?.brands ?? []).map((b: any) => <option key={b.id} value={b.id}>{b.name}</option>)}
                  </select>
                </Field>
                <Field label="Тип товару">
                  <select className={inputCls} value={p.product_type ?? 'simple'} onChange={e => setP({ product_type: e.target.value })}>
                    <option value="simple">Простий товар</option>
                    <option value="variable">Варіативний товар</option>
                  </select>
                </Field>
                <Field label="Статус публікації">
                  <select className={inputCls} value={p.status ?? 'DRAFT'} onChange={e => setP({ status: e.target.value })}>
                    <option value="DRAFT">Чернетка</option>
                    <option value="PUBLISHED">Опубліковано</option>
                    <option value="HIDDEN">Приховано</option>
                    <option value="ARCHIVED">Архівовано</option>
                  </select>
                </Field>
              </div>
            </Card>

            <Card title="Ціни та акції">
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
                <Field label="Звичайна ціна (₴)" hint="Основна ціна товару">
                  <input type="number" min={0} className={inputCls} value={p.price ?? ''} onChange={e => { setP({ price: e.target.value ? Number(e.target.value) : 0 }); markDirty('pricing'); }} />
                </Field>
                <Field label="Ціна за акцією (₴)" hint="Акційна знижкова ціна">
                  <input type="number" min={0} className={inputCls} value={p.sale_price ?? ''} onChange={e => { setP({ sale_price: e.target.value ? Number(e.target.value) : null }); markDirty('pricing'); }} />
                </Field>
                <Field label="Собівартість (₴)">
                  <input type="number" min={0} className={inputCls} value={p.purchase_cost ?? ''} onChange={e => { setP({ purchase_cost: e.target.value ? Number(e.target.value) : null }); markDirty('pricing'); }} />
                </Field>
                <Field label="Початок акції"><input type="date" className={inputCls} value={p.sale_start_at ?? ''} onChange={e => { setP({ sale_start_at: e.target.value || null }); markDirty('pricing'); }} /></Field>
                <Field label="Закінчення акції"><input type="date" className={inputCls} value={p.sale_end_at ?? ''} onChange={e => { setP({ sale_end_at: e.target.value || null }); markDirty('pricing'); }} /></Field>
              </div>
            </Card>
<Card title="Залишок та склад">
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                <Field label="Кількість на складі"><input type="number" min={0} className={inputCls} value={p.stock_qty ?? ''} onChange={e => { setP({ stock_qty: e.target.value ? Number(e.target.value) : 0 }); markDirty('inventory'); }} /></Field>
                <Field label="Статус наявності">
                  <select className={inputCls} value={p.stock_status ?? 'in_stock'} onChange={e => { setP({ stock_status: e.target.value }); markDirty('inventory'); }}>
                    <option value="in_stock">В наявності</option>
                    <option value="out_of_stock">Немає в наявності</option>
                    <option value="backorder">Під замовлення</option>
                  </select>
                </Field>
                <Field label="Поріг низького залишку"><input type="number" min={0} className={inputCls} value={p.low_stock_threshold ?? ''} onChange={e => { setP({ low_stock_threshold: e.target.value ? Number(e.target.value) : null }); markDirty('inventory'); }} /></Field>
                <Field label="Штрихкод / EAN"><input className={inputCls} value={p.barcode ?? ''} onChange={e => { setP({ barcode: e.target.value }); markDirty('inventory'); }} /></Field>
                <Field label="SKU постачальника"><input className={inputCls} value={p.supplier_sku ?? ''} onChange={e => { setP({ supplier_sku: e.target.value }); markDirty('inventory'); }} /></Field>
                <Field label="Постачальник">
                  <select className={inputCls} value={p.supplier_id ?? ''} onChange={e => { setP({ supplier_id: e.target.value ? Number(e.target.value) : null }); markDirty('inventory'); }}>
                    <option value="">—</option>
                    {(data?.suppliers ?? []).map((s: any) => <option key={s.id} value={s.id}>{s.name}</option>)}
                  </select>
                </Field>
                <Field label="Розташування на складі"><input className={inputCls} value={p.warehouse ?? ''} onChange={e => { setP({ warehouse: e.target.value }); markDirty('inventory'); }} /></Field>
              </div>
              <div className="flex flex-wrap gap-4 mt-3">
                <label className="flex items-center gap-2 text-sm text-gray-700"><input type="checkbox" checked={!!p.manage_stock} onChange={e => { setP({ manage_stock: e.target.checked }); markDirty('inventory'); }} className="rounded border-gray-300 bg-white" /> Управляти залишком</label>
                <label className="flex items-center gap-2 text-sm text-gray-700"><input type="checkbox" checked={!!p.allow_backorders} onChange={e => { setP({ allow_backorders: e.target.checked }); markDirty('inventory'); }} className="rounded border-gray-300 bg-white" /> Дозволити передзамовлення</label>
              </div>
            </Card>

            <Card title="Опис">
              <OverrideField label="Короткий опис" field="short_description"
                value={p.short_description ?? ''}
                supplierValue={data?.supplier_snapshot?.short_description}
                isManual={!!data?.manual_flags?.short_description}
                onReset={resetOverride}>
                <textarea className={inputCls + ' min-h-[60px]'} value={p.short_description ?? ''} onChange={e => setP({ short_description: e.target.value })} placeholder="Короткий опис для карток товару в категоріях" />
              </OverrideField>
              <OverrideField label="Повний опис" field="description"
                value={p.description ?? ''}
                supplierValue={data?.supplier_snapshot?.description}
                isManual={!!data?.manual_flags?.description}
                onReset={resetOverride}>
                <textarea className={inputCls + ' min-h-[150px]'} value={p.description ?? ''} onChange={e => setP({ description: e.target.value })} placeholder="Детальний опис товару. Підтримується HTML." />
              </OverrideField>
            </Card>

            <Card title="Категорії">
              <CategorySelect value={data?.category_ids ?? []}
                options={data?.categories_tree ?? data?.categories ?? []}
                onChange={(ids) => { setData((d: any) => ({ ...d, category_ids: ids })); markDirty('categories'); }} />
            </Card>

            <Card title="Зображення товару">
              <ImageManager images={(data?.imagesEditor ?? data?.images ?? []) as EditorImage[]}
                productId={Number(id)}
                onChange={(next) => { setData((d: any) => ({ ...d, imagesEditor: next })); markDirty('images'); }} />
            </Card>

            <Card title="Додаткові поля">
              <CustomFieldsEditor
                fields={(data?.customFieldsEditor ?? (() => { try { return JSON.parse(p.meta_json ?? '{}')?.custom_fields ?? []; } catch { return []; } })()) as CustomField[]}
                onChange={(next) => { setData((d: any) => ({ ...d, customFieldsEditor: next })); markDirty('custom'); }} />
            </Card>
          </div>
        )}

        {tab === 'attributes' && (
          <Card title="Характеристики">
            <AttributesEditor rows={(data?.attributesEditor ?? data?.attributes ?? []) as AttrRow[]}
              allAttributes={data?.attribute_definitions ?? []}
              attrValuesByAttribute={data?.attribute_values_by_id ?? {}}
              onChange={(rows) => { setData((d: any) => ({ ...d, attributesEditor: rows })); markDirty('attributes'); }} />
          </Card>
        )}

        {tab === 'variations' && (
          <Card title="Варіації">
            {p.product_type !== 'variable' ? (
              <p className="text-sm text-gray-400">Доступно лише для варіативних товарів. Змініть тип на «Варіативний товар» у вкладці «Загальне».</p>
            ) : (
              <VariationsEditor
                attributes={(data?.attribute_definitions ?? []).filter((a: any) => data?.variation_attr_ids?.includes(a.id)).map((a: any) => ({ name: a.name, values: a.values?.map((v: any) => typeof v === 'string' ? v : v.value) ?? [] }))}
                rows={(data?.variationsEditor ?? data?.variations ?? []) as VariationRow[]}
                onChange={(rows) => { setData((d: any) => ({ ...d, variationsEditor: rows })); markDirty('variations'); }} />
            )}
          </Card>
        )}
{tab === 'reviews' && (
          <Card title="Відгуки">
            <ReviewsEditor
              reviews={(data?.reviewsEditor ?? data?.reviews ?? []) as ReviewRow[]}
              onChange={(rows) => { setData((d: any) => ({ ...d, reviewsEditor: rows })); markDirty('reviews'); }}
              productId={Number(id)}
            />
          </Card>
        )}

        {tab === 'seo' && (
          <Card title="SEO">
            <SeoFields
              value={(data?.seoEditor ?? { seo_title: p.seo_title ?? '', seo_description: p.seo_description ?? '', focus_keyphrase: p.focus_keyphrase ?? '', seo_canonical_url: p.seo_canonical_url ?? '', og_title: p.og_title ?? '', og_description: p.og_description ?? '', og_image_url: p.og_image_url ?? '' }) as Partial<SeoData>}
              onChange={(v: SeoData) => { setData((d: any) => ({ ...d, seoEditor: v })); markDirty('seo'); }}
              manualFlags={data?.manual_flags ?? {}}
              supplierValues={data?.supplier_snapshot ?? {}}
              onReset={resetOverride} />
          </Card>
        )}

        {tab === 'supplier' && (
          <Card title="Постачальник (readonly)">
            {data?.has_supplier === false ? (
              <div className="space-y-3">
                <p className="text-sm text-gray-500">
                  Цей товар не прив'язано до постачальника.
                </p>
                <div className="rounded-lg border border-amber-200 bg-amber-50/60 px-4 py-3 text-sm text-amber-800">
                  Товар управляється повністю вручну. Імпорт постачальника не впливає на його дані.
                </div>
              </div>
            ) : !data?.supplier_snapshot?.has_snapshot ? (
              <p className="text-sm text-gray-500">
                Supplier snapshot відсутній. З&apos;явиться після першого імпорту постачальника.
              </p>
            ) : (
              <div className="space-y-4">
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-sm">
                  <div><span className="text-gray-500">Постачальник: </span><span className="font-medium">{data.supplier_snapshot.supplier_name ?? data.supplier_snapshot.supplier_code ?? '—'}</span></div>
                  <div><span className="text-gray-500">Supplier SKU: </span><span className="font-mono">{data.supplier_snapshot.supplier_sku ?? '—'}</span></div>
                  <div><span className="text-gray-500">Останній імпорт: </span><span className="font-medium">{data.supplier_snapshot.last_seen_at ?? '—'}</span></div>
                  <div><span className="text-gray-500">Import job: </span><span className="font-mono">{data.supplier_snapshot.last_import_job_id ?? '—'}</span></div>
                  <div><span className="text-gray-500">Статус feed: </span><span className="font-medium">{data.supplier_snapshot.is_removed_from_feed ? 'видалено з фіду' : 'у фіду'}</span></div>
                </div>
                <ReadonlyRow label="Назва" value={data.supplier_snapshot.name} />
                <ReadonlyRow label="Короткий опис" value={data.supplier_snapshot.short_description} />
                <ReadonlyRow label="Повний опис" value={data.supplier_snapshot.description} />
                <ReadonlyRow label="SEO title" value={data.supplier_snapshot.seo_title} />
                <ReadonlyRow label="SEO description" value={data.supplier_snapshot.seo_description} />
                <ReadonlyRow label="Focus keyphrase" value={data.supplier_snapshot.focus_keyphrase} />
                <div>
                  <p className="mb-1 text-sm font-medium text-gray-300">Зображення постачальника</p>
                  <p className="mb-2 text-xs text-gray-500">
                    Те, що реально прийшло від постачальника. Тут нічого не можна змінювати —
                    порядок і приховування налаштовуються у вкладці «Моя картка».
                  </p>
                  {(() => {
                    const supplierImages = ((data?.images ?? []) as EditorImage[])
                      .filter((im) => im.is_supplier_image)
                      .slice()
                      .sort((a, b) => (a.sort_order ?? 0) - (b.sort_order ?? 0));
                    if (!supplierImages.length) {
                      return <p className="text-sm text-gray-500">Зображень постачальника немає.</p>;
                    }
                    return (
                      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-5">
                        {supplierImages.map((im, i) => (
                          <div key={im.id ?? `${im.url}-${i}`}
                            className={`relative overflow-hidden rounded border-2 bg-gray-800 ${im.is_suppressed ? 'border-yellow-600/40 opacity-60' : 'border-transparent'}`}>
                            <img src={im.url} alt="" className="aspect-square w-full object-cover" loading="lazy" />
                            <span className="absolute left-1 bottom-1 rounded bg-black/70 px-1 text-[10px] font-semibold text-white">#{i + 1}</span>
                            {im.is_suppressed && (
                              <span className="absolute left-1 top-1 rounded bg-yellow-600/80 px-1 text-[10px] font-semibold text-white">Приховано</span>
                            )}
                          </div>
                        ))}
                      </div>
                    );
                  })()}
                </div>
              </div>
            )}
          </Card>
        )}
      </div>
    </div>
  );
}
