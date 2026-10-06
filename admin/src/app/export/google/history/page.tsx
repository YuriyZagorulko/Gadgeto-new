'use client';

/**
 * Google Merchant export history.
 *
 * A thin wrapper over the EXISTING generic export-history endpoint
 * (`/export/channels/{code}/history`), so Google runs appear in exactly the
 * same list format as Rozetka/Prom.ua and need no channel-specific storage.
 */

import { useEffect, useState, useCallback } from 'react';
import Link from 'next/link';
import { api, qs } from '@/lib/api';
import { formatDateTime } from '@/lib/format';
import {
  PageHeader, Badge, Pagination, LoadingState, ErrorState, EmptyState,
} from '@/components/ui';

type Run = {
  id: number; status: string; run_type: string;
  total_count: number; processed_count: number; created_count: number;
  updated_count: number; failed_count: number; skipped_count: number;
  started_at: string | null; finished_at: string | null; duration: number | null;
};
type ListResp = { items: Run[]; total: number; page: number; per_page: number };

const TONE: Record<string, 'gray' | 'blue' | 'green' | 'yellow' | 'red'> = {
  QUEUED: 'gray', RUNNING: 'blue', SUCCEEDED: 'green',
  PARTIAL: 'yellow', FAILED: 'red', CANCELLED: 'gray',
};
const LABEL: Record<string, string> = {
  QUEUED: 'Очікує черги', RUNNING: 'Виконується', SUCCEEDED: 'Успішно',
  PARTIAL: 'Частково', FAILED: 'Помилка', CANCELLED: 'Скасовано',
};

export default function GoogleHistoryPage() {
  const [data, setData] = useState<ListResp | null>(null);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const load = useCallback(() => {
    setLoading(true);
    setError('');
    api.get<ListResp>(`/export/channels/google/history?${qs({ page, per_page: 25 })}`)
      .then(setData)
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
  }, [page]);

  useEffect(() => { load(); }, [load]);

  if (loading) return <LoadingState label="Завантаження історії..." />;
  if (error) return <ErrorState message={error} onRetry={load} />;

  return (
    <div>
      <PageHeader title="Google Merchant — історія експортів" />
      {!data || data.items.length === 0 ? (
        <EmptyState
          title="Експортів ще не було"
          hint="Увімкніть канал і згенеруйте фід — записи з'являться тут."
        />
      ) : (
        <div className="bg-white rounded-lg border border-gray-200 overflow-hidden">
          <table className="w-full text-sm">
            <thead className="bg-gray-50 border-b border-gray-200">
              <tr>
                <th className="text-left px-3 py-2">#</th>
                <th className="text-left px-3 py-2">Статус</th>
                <th className="text-left px-3 py-2">Тип</th>
                <th className="text-right px-3 py-2">Всього</th>
                <th className="text-right px-3 py-2">Експортовано</th>
                <th className="text-right px-3 py-2">Пропущено</th>
                <th className="text-left px-3 py-2">Завершено</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((r) => (
                <tr key={r.id} className="border-b border-gray-100 last:border-0">
                  <td className="px-3 py-2">
                    <Link href={`/export/prom/history/${r.id}`} className="text-blue-600 hover:underline">
                      {r.id}
                    </Link>
                  </td>
                  <td className="px-3 py-2">
                    <Badge tone={TONE[r.status] || 'gray'}>{LABEL[r.status] || r.status}</Badge>
                  </td>
                  <td className="px-3 py-2 text-gray-600">{r.run_type}</td>
                  <td className="px-3 py-2 text-right">{r.total_count}</td>
                  <td className="px-3 py-2 text-right text-green-700">{r.processed_count}</td>
                  <td className="px-3 py-2 text-right text-yellow-700">{r.skipped_count}</td>
                  <td className="px-3 py-2 text-gray-600">
                    {r.finished_at ? formatDateTime(r.finished_at) : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.total > data.per_page && (
        <div className="mt-3">
          <Pagination
            page={data.page}
            pages={Math.max(1, Math.ceil(data.total / data.per_page))}
            total={data.total}
            pageSize={data.per_page}
            onPage={setPage}
          />
        </div>
      )}
    </div>
  );
}
