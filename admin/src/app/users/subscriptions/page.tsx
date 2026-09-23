'use client';

import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import { api, qs } from '@/lib/api';
import { formatDateTime } from '@/lib/format';
import { PageHeader, Button, Input, Select, Table, Th, Td, Badge, Pagination, LoadingState, ErrorState, EmptyState, ConfirmDialog, useToast } from '@/components/ui';

type Subscription = {
  id: number;
  product_id: number;
  email: string;
  product_name: string;
  product_slug: string;
  product_sku: string;
  product_image: string;
  status: 'pending' | 'notified';
  created_at: string;
  notified_at: string | null;
};

type ListResp = {
  items: Subscription[];
  total: number;
  active_total: number;
  page: number;
  per_page: number;
};

const STATUS_OPTIONS = [
  { value: '', label: 'Усі статуси' },
  { value: 'pending', label: 'Очікує наявність' },
  { value: 'notified', label: 'Сповіщено' },
];

const PER_PAGE_OPTIONS = [15, 30, 50];

const statusLabel = (s: string): string => {
  switch (s) {
    case 'pending': return 'Очікує наявність';
    case 'notified': return 'Надіслано сповіщення';
    default: return s;
  }
};

const statusTone = (s: string): 'yellow' | 'green' | 'gray' => {
  switch (s) {
    case 'pending': return 'yellow';
    case 'notified': return 'green';
    default: return 'gray';
  }
};

export default function SubscriptionsPage() {
  const toast = useToast();
  const [items, setItems] = useState<Subscription[]>([]);
  const [total, setTotal] = useState(0);
  const [activeTotal, setActiveTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [perPage, setPerPage] = useState(15);
  const [sort, setSort] = useState('created_at');
  const [order, setOrder] = useState('desc');
  const [status, setStatus] = useState('');
  const [search, setSearch] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const [deleteId, setDeleteId] = useState<number | null>(null);
  const [deleting, setDeleting] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const data = await api.get<ListResp>('/back-in-stock' + qs({
        page,
        per_page: perPage,
        sort,
        order,
        ...(status ? { status } : {}),
        ...(search.trim() ? { q: search.trim() } : {}),
      }));
      setItems(data.items || []);
      setTotal(data.total);
      setActiveTotal(data.active_total);
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [page, perPage, sort, order, status, search]);

  useEffect(() => { load(); }, [load]);

  const handleSort = (col: string) => {
    if (sort === col) {
      setOrder((o) => (o === 'asc' ? 'desc' : 'asc'));
    } else {
      setSort(col);
      setOrder('desc');
    }
    setPage(1);
  };

  const handleDelete = async () => {
    if (deleteId === null) return;
    setDeleting(true);
    try {
      await api.delete(`/back-in-stock/${deleteId}`);
      toast.push('success', 'Підписку видалено');
      setDeleteId(null);
      load();
    } catch (e: unknown) {
      toast.push('error', (e as Error).message);
    } finally {
      setDeleting(false);
    }
  };

  const sortIcon = (col: string) => {
    if (sort !== col) return ' \u2195';
    return order === 'asc' ? ' \u2191' : ' \u2193';
  };

  return (
    <div>
      <PageHeader title="Підписка на товари" />

      <div className="mb-4 text-sm text-gray-600">
        Активних підписок (очікують): <span className="font-semibold text-blue-700">{activeTotal}</span>
        {total > 0 && (
          <span className="text-gray-400"> \u00b7 Усього: {total}</span>
        )}
      </div>

      <div className="flex flex-wrap gap-3 mb-4 items-end">
        <div className="flex-1 min-w-[200px]">
          <label className="block text-xs text-gray-500 mb-1">Пошук</label>
          <Input
            placeholder="Email, \u043d\u0430\u0437\u0432\u0430 \u0430\u0431\u043e \u0430\u0440\u0442\u0438\u043a\u0443\u043b \u0442\u043e\u0432\u0430\u0440\u0443"
            value={search}
            onChange={(e) => { setSearch(e.target.value); setPage(1); }}
          />
        </div>
        <div className="w-48">
          <label className="block text-xs text-gray-500 mb-1">Статус</label>
          <Select value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
            {STATUS_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>{o.label}</option>
            ))}
          </Select>
        </div>
        <div className="w-32">
          <label className="block text-xs text-gray-500 mb-1">На сторінці</label>
          <Select value={String(perPage)} onChange={(e) => { setPerPage(Number(e.target.value)); setPage(1); }}>
            {PER_PAGE_OPTIONS.map((n) => (
              <option key={n} value={n}>{n}</option>
            ))}
          </Select>
        </div>
      </div>

      {loading && <LoadingState label="Завантаження підписок..." />}
      {!loading && error && <ErrorState message={error} onRetry={load} />}
      {!loading && !error && items.length === 0 && (
        <EmptyState title="Немає підписок" hint="Підписок на товари поки що немає." />
      )}
      {!loading && !error && items.length > 0 && (
        <>
          <Table
            head={
              <tr>
                <Th className="p-0"><button onClick={() => handleSort('created_at')} className="w-full text-left px-3 py-2.5 font-medium cursor-pointer select-none hover:bg-gray-100">
                  Дата створення{sortIcon('created_at')}
                </button></Th>
                <Th className="p-0">
                  <button onClick={() => handleSort('email')} className="w-full text-left px-3 py-2.5 font-medium cursor-pointer select-none hover:bg-gray-100">
                    Email{sortIcon('email')}
                  </button>
                </Th>
                <Th className="p-0"><button onClick={() => handleSort('product_name')} className="w-full text-left px-3 py-2.5 font-medium cursor-pointer select-none hover:bg-gray-100">
                  Товар{sortIcon('product_name')}
                </button></Th>
                <Th className="p-0"><button onClick={() => handleSort('notified_at')} className="w-full text-left px-3 py-2.5 font-medium cursor-pointer select-none hover:bg-gray-100">
                  Статус{sortIcon('notified_at')}
                </button></Th>
                <Th>Дії</Th>
              </tr>
            }
          >
            {items.map((sub) => (
              <tr key={sub.id} className="hover:bg-gray-50">
                <Td className="whitespace-nowrap text-xs text-gray-500">
                  {formatDateTime(sub.created_at)}
                </Td>
                <Td className="text-sm">{sub.email}</Td>
                <Td>
                  <div className="flex items-center gap-2">
                    {sub.product_image && (
                      <img
                        src={sub.product_image}
                        alt=""
                        className="w-8 h-8 rounded object-cover bg-gray-100 flex-shrink-0"
                      />
                    )}
                    <div className="min-w-0">
                      {sub.product_slug ? (
                        <Link
                          href={`/products/${sub.product_id}`}
                          className="text-blue-600 hover:underline text-sm block truncate max-w-[300px]"
                        >
                          {sub.product_name || '\u2014'}
                        </Link>
                      ) : (
                        <span className="text-sm">{sub.product_name || '\u2014'}</span>
                      )}
                      {sub.product_sku && (
                        <div className="text-xs text-gray-400">{sub.product_sku}</div>
                      )}
                    </div>
                  </div>
                </Td>
                <Td>
                  <Badge tone={statusTone(sub.status)}>
                    {statusLabel(sub.status)}
                  </Badge>
                </Td>
                <Td>
                  <div className="flex gap-1">
                    {sub.status === 'pending' && (
                      <Button
                        variant="secondary"
                        className="text-xs py-1 px-2"
                        title="Позначити як сповіщено"
                        onClick={() => toast.push('info', 'Функція сповіщення ще не реалізована')}
                      >
                        ✉️
                      </Button>
                    )}
                    <Button
                      variant="danger"
                      className="text-xs py-1 px-2"
                      title="Видалити"
                      onClick={() => setDeleteId(sub.id)}
                    >
                      🗑️
                    </Button>
                  </div>
                </Td>
              </tr>
            ))}
          </Table>

          <Pagination
            page={page}
            pages={Math.max(1, Math.ceil(total / perPage))}
            onPage={(p) => setPage(p)}
          />
        </>
      )}

      <ConfirmDialog
        open={deleteId !== null}
        title="Видалити підписку"
        message="Ви впевнені, що хочете видалити цю підписку?"
        confirmLabel="Видалити"
        danger
        busy={deleting}
        onConfirm={handleDelete}
        onCancel={() => setDeleteId(null)}
      />
    </div>
  );
}
