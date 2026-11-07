'use client';

import { useCallback, useEffect, useState } from 'react';
import { api, qs } from '@/lib/api';
import { formatDateTime } from '@/lib/format';
import {
  PageHeader, Button, Input, Select, Table, Th, Td,
  Pagination, LoadingState, ErrorState, EmptyState, Modal,
} from '@/components/ui';

type Phrase = {
  query_normalized: string;
  query_text: string;
  search_count: number;
  last_searched_at: string | null;
  sources: string[];
};

type Report = {
  total_events: number;
  unique_phrases: number;
  period_events: number;
  items: Phrase[];
  total: number;
  page: number;
  per_page: number;
};

type EventRow = {
  id: number;
  query_text: string;
  source: string;
  created_at: string;
};

type Events = {
  items: EventRow[];
  total: number;
  page: number;
  per_page: number;
};

const SOURCE_LABELS: Record<string, string> = {
  header: 'Шапка',
  mobile: 'Мобільне меню',
  search_page: 'Сторінка пошуку',
};

function sourceLabel(source: string): string {
  return SOURCE_LABELS[source] || source;
}

export default function SearchAnalyticsPage() {
  const [period, setPeriod] = useState('7d');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [q, setQ] = useState('');
  const [appliedQ, setAppliedQ] = useState('');
  const [sort, setSort] = useState<'count' | 'last'>('count');
  const [order, setOrder] = useState<'asc' | 'desc'>('desc');
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Report | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const [selected, setSelected] = useState<Phrase | null>(null);
  const [events, setEvents] = useState<Events | null>(null);
  const [eventPage, setEventPage] = useState(1);
  const [eventsLoading, setEventsLoading] = useState(false);
  const [eventsError, setEventsError] = useState('');

  const periodParams = {
    period,
    date_from: period === 'custom' ? dateFrom : undefined,
    date_to: period === 'custom' ? dateTo : undefined,
  };

  const load = useCallback(() => {
    if (period === 'custom' && (!dateFrom || !dateTo)) {
      setLoading(false);
      setData(null);
      setError('Вкажіть початок і кінець періоду');
      return () => {};
    }
    let cancelled = false;
    setLoading(true);
    setError('');
    api.get<Report>('/search' + qs({
      ...periodParams,
      q: appliedQ || undefined,
      sort,
      order,
      page,
      per_page: 20,
    }))
      .then((d) => { if (!cancelled) setData(d); })
      .catch((e) => { if (!cancelled) setError(e.message); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [period, dateFrom, dateTo, appliedQ, sort, order, page]);

  useEffect(() => load(), [load]);

  useEffect(() => {
    if (!selected) return;
    let cancelled = false;
    setEventsLoading(true);
    setEventsError('');
    api.get<Events>('/search/events' + qs({
      normalized: selected.query_normalized,
      ...periodParams,
      page: eventPage,
      per_page: 20,
    }))
      .then((d) => { if (!cancelled) setEvents(d); })
      .catch((e) => { if (!cancelled) setEventsError(e.message); })
      .finally(() => { if (!cancelled) setEventsLoading(false); });
    return () => { cancelled = true; };
  }, [selected, eventPage, period, dateFrom, dateTo]);

  const toggleSort = (next: 'count' | 'last') => {
    if (sort === next) setOrder((o) => (o === 'desc' ? 'asc' : 'desc'));
    else {
      setSort(next);
      setOrder('desc');
    }
    setPage(1);
  };

  const sortMark = (key: 'count' | 'last') => (sort === key ? (order === 'desc' ? ' ↓' : ' ↑') : '');

  return (
    <div>
      <PageHeader title="Пошук" />

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mb-4">
        <div className="bg-white border border-gray-200 rounded-lg p-4">
          <div className="text-xs text-gray-500">Усього пошуків</div>
          <div className="text-2xl font-semibold">{data ? data.total_events : '—'}</div>
        </div>
        <div className="bg-white border border-gray-200 rounded-lg p-4">
          <div className="text-xs text-gray-500">Унікальних фраз</div>
          <div className="text-2xl font-semibold">{data ? data.unique_phrases : '—'}</div>
        </div>
        <div className="bg-white border border-gray-200 rounded-lg p-4">
          <div className="text-xs text-gray-500">За вибраний період</div>
          <div className="text-2xl font-semibold">{data ? data.period_events : '—'}</div>
        </div>
      </div>

      <form
        className="flex flex-wrap items-end gap-2 mb-4"
        onSubmit={(e) => {
          e.preventDefault();
          setPage(1);
          setAppliedQ(q.trim());
        }}
      >
        <label className="text-sm">
          <span className="block text-xs text-gray-500 mb-1">Період</span>
          <Select
            value={period}
            onChange={(e) => { setPeriod(e.target.value); setPage(1); }}
          >
            <option value="today">Сьогодні</option>
            <option value="7d">7 днів</option>
            <option value="30d">30 днів</option>
            <option value="custom">Довільний</option>
          </Select>
        </label>
        {period === 'custom' && (
          <>
            <label className="text-sm">
              <span className="block text-xs text-gray-500 mb-1">Від</span>
              <Input type="date" value={dateFrom} onChange={(e) => { setDateFrom(e.target.value); setPage(1); }} />
            </label>
            <label className="text-sm">
              <span className="block text-xs text-gray-500 mb-1">До</span>
              <Input type="date" value={dateTo} onChange={(e) => { setDateTo(e.target.value); setPage(1); }} />
            </label>
          </>
        )}
        <label className="text-sm flex-1 min-w-[200px]">
          <span className="block text-xs text-gray-500 mb-1">Фраза</span>
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Пошук за фразою" />
        </label>
        <Button type="submit">Знайти</Button>
      </form>

      {loading ? <LoadingState /> : error ? <ErrorState message={error} onRetry={load} /> : !data || data.items.length === 0 ? (
        <EmptyState title="Пошукових запитів немає" hint="За вибраний період покупці нічого не шукали." />
      ) : (
        <>
          <Table
            head={(
              <tr>
                <Th>Пошукова фраза</Th>
                <Th>
                  <button type="button" className="uppercase" onClick={() => toggleSort('count')}>
                    Кількість{sortMark('count')}
                  </button>
                </Th>
                <Th>
                  <button type="button" className="uppercase" onClick={() => toggleSort('last')}>
                    Останній пошук{sortMark('last')}
                  </button>
                </Th>
                <Th>Джерела</Th>
              </tr>
            )}
          >
            {data.items.map((row) => (
              <tr key={row.query_normalized}>
                <Td>
                  <button
                    type="button"
                    className="text-left text-blue-700 hover:underline"
                    onClick={() => { setSelected(row); setEventPage(1); setEvents(null); }}
                  >
                    {row.query_text}
                  </button>
                </Td>
                <Td>{row.search_count}</Td>
                <Td>{formatDateTime(row.last_searched_at)}</Td>
                <Td>{row.sources.map(sourceLabel).join(', ')}</Td>
              </tr>
            ))}
          </Table>
          <div className="mt-4">
            <Pagination
              page={data.page}
              pages={Math.max(1, Math.ceil(data.total / data.per_page))}
              total={data.total}
              onPage={setPage}
            />
          </div>
        </>
      )}

      <Modal
        open={!!selected}
        title={selected ? selected.query_text : 'Пошуки'}
        onClose={() => { setSelected(null); setEvents(null); }}
        wide
      >
        {eventsLoading ? <LoadingState /> : eventsError ? (
          <ErrorState message={eventsError} />
        ) : !events || events.items.length === 0 ? (
          <EmptyState title="Подій немає" />
        ) : (
          <>
            <Table
              head={(
                <tr>
                  <Th>Дата і час</Th>
                  <Th>Запит</Th>
                  <Th>Джерело</Th>
                </tr>
              )}
            >
              {events.items.map((row) => (
                <tr key={row.id}>
                  <Td>{formatDateTime(row.created_at)}</Td>
                  <Td>{row.query_text}</Td>
                  <Td>{sourceLabel(row.source)}</Td>
                </tr>
              ))}
            </Table>
            <div className="mt-4">
              <Pagination
                page={events.page}
                pages={Math.max(1, Math.ceil(events.total / events.per_page))}
                total={events.total}
                onPage={setEventPage}
              />
            </div>
          </>
        )}
      </Modal>
    </div>
  );
}
