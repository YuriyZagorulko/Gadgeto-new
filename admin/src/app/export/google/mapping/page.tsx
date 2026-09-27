'use client';

/**
 * Internal Gadgeto category -> Google Product Category mapping.
 *
 * Reuses the project's EXISTING generic channel-mapping endpoints, so there is
 * no Google-specific mapping store and no second filter state:
 *
 *   GET  /export/channels/google/pickers/categories           (internal)
 *   GET  /export/channels/google/pickers/external-categories  (Google taxonomy)
 *   GET  /export/channels/google/mappings/categories          (current state)
 *   POST /export/channels/google/mappings/categories          (idempotent upsert)
 *
 * Mapping contexts stay independent: this page owns only "Google category"
 * state and never touches the Rozetka or Import mapping contexts.
 */

import { useCallback, useEffect, useState } from 'react';
import { api, qs } from '@/lib/api';
import {
  PageHeader, Button, Badge, LoadingState, ErrorState, useToast,
} from '@/components/ui';

const CHANNEL = 'google';

type InternalCategory = { id: number; name: string; parent_id: number | null };
type GoogleCategory = {
  id: number; external_id: string; name: string;
  parent_external_id: string | null; children_count: number;
};
type Mapping = {
  internal_category_id: number; external_category_id: string | null;
  external_category_name: string | null; status: string;
};
type Paged<T> = { items: T[]; total: number };

export default function GoogleMappingPage() {
  const toast = useToast();
  const [internal, setInternal] = useState<Paged<InternalCategory>>({ items: [], total: 0 });
  const [google, setGoogle] = useState<Paged<GoogleCategory>>({ items: [], total: 0 });
  const [mappings, setMappings] = useState<Record<number, Mapping>>({});
  const [internalQ, setInternalQ] = useState('');
  const [googleQ, setGoogleQ] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState<number | null>(null);
  const [draft, setDraft] = useState<Record<number, string>>({});

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [cat, ext, map] = await Promise.all([
        api.get<Paged<InternalCategory>>(
          `/export/channels/${CHANNEL}/pickers/categories?${qs({ per_page: 200, q: internalQ || undefined })}`,
        ),
        api.get<Paged<GoogleCategory>>(
          `/export/channels/${CHANNEL}/pickers/external-categories?${qs({ per_page: 200, q: googleQ || undefined })}`,
        ),
        api.get<Paged<Mapping>>(
          `/export/channels/${CHANNEL}/mappings/categories?${qs({ per_page: 100 })}`,
        ),
      ]);
      setInternal(cat);
      setGoogle(ext);
      const next: Record<number, Mapping> = {};
      (map.items || []).forEach((m) => { next[m.internal_category_id] = m; });
      setMappings(next);
    } catch (e) {
      setError((e as Error).message || 'Не вдалося завантажити категорії');
    } finally {
      setLoading(false);
    }
  }, [internalQ, googleQ]);

  useEffect(() => { load(); }, [load]);

  const save = useCallback(async (internalId: number) => {
    setSaving(internalId);
    try {
      const value = (draft[internalId] ?? '').trim();
      await api.post(`/export/channels/${CHANNEL}/mappings/categories`, {
        internal_id: internalId,
        external_id: value || null,
        status: value ? 'accepted' : 'proposed',
      });
      toast.push('success', value ? 'Мапінг збережено' : 'Мапінг очищено');
      await load();
    } catch (e) {
      toast.push('error', (e as Error).message);
    } finally {
      setSaving(null);
    }
  }, [draft, load, toast]);

  if (loading) return <LoadingState label="Завантаження мапінгу..." />;
  if (error) return <ErrorState message={error} onRetry={load} />;

  return (
    <div>
      <PageHeader title="Google Merchant — мапінг категорій" />

      <div className="bg-blue-50 border border-blue-200 rounded-lg p-3 mb-4 text-sm text-blue-900">
        Це опційний мапінг. Без нього поле <code>g:google_product_category</code> просто
        не потрапляє у фід, а експорт працює далі. Таксономія Google завантажується з
        офіційного файлу — ручного мапінгу тисяч категорій не потрібно.
      </div>

      {google.total === 0 && (
        <div className="bg-yellow-50 border border-yellow-200 rounded-lg p-3 mb-4 text-sm text-yellow-900">
          Таксономія Google ще не імпортована. Завантажте офіційний файл на сервер і
          натисніть «Імпортувати таксономію» на сторінці
          {' '}<a className="underline" href="/export/google/settings">налаштувань</a>.
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="bg-white rounded-lg border border-gray-200 p-4">
          <h2 className="font-semibold mb-2">
            Внутрішні категорії ({internal.total})
          </h2>
          <input
            value={internalQ}
            onChange={(e) => setInternalQ(e.target.value)}
            placeholder="Пошук внутрішньої категорії..."
            className="w-full border border-gray-300 rounded px-2 py-1 text-sm mb-2"
          />
          <div className="max-h-[540px] overflow-y-auto space-y-2">
            {internal.items.map((c) => {
              const m = mappings[c.id];
              return (
                <div key={c.id} className="border border-gray-200 rounded p-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm">{c.name}</span>
                    {m?.status === 'accepted' && m.external_category_id && (
                      <Badge tone="green">✓</Badge>
                    )}
                  </div>
                  {m?.external_category_id && (
                    <p className="text-xs text-gray-500 mt-0.5 break-all">
                      → {m.external_category_name || m.external_category_id}
                    </p>
                  )}
                  <div className="flex gap-1 mt-1">
                    <input
                      list={`google-cats-${c.id}`}
                      value={draft[c.id] ?? m?.external_category_id ?? ''}
                      onChange={(e) => setDraft((d) => ({ ...d, [c.id]: e.target.value }))}
                      placeholder="Назва категорії Google (id або шлях)..."
                      className="flex-1 border border-gray-300 rounded px-2 py-1 text-xs"
                    />
                    <datalist id={`google-cats-${c.id}`}>
                      {google.items.map((g) => (
                        <option key={g.external_id} value={g.external_id}>
                          {g.name}
                        </option>
                      ))}
                    </datalist>
                    <Button onClick={() => save(c.id)} disabled={saving === c.id}>
                      {saving === c.id ? '...' : 'OK'}
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        <div className="bg-white rounded-lg border border-gray-200 p-4">
          <h2 className="font-semibold mb-2">
            Google Product Taxonomy ({google.total})
          </h2>
          <input
            value={googleQ}
            onChange={(e) => setGoogleQ(e.target.value)}
            placeholder="Пошук у таксономії Google..."
            className="w-full border border-gray-300 rounded px-2 py-1 text-sm mb-2"
          />
          <div className="max-h-[540px] overflow-y-auto text-xs text-gray-700 space-y-0.5">
            {google.items.map((g) => (
              <div key={g.external_id} className="border-b border-gray-100 py-0.5">
                <span className="text-gray-400 mr-2">{g.external_id}</span>
                {g.name}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
