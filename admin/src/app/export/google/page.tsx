'use client';

/**
 * Google Merchant channel overview.
 *
 * Reuses the shared channel machinery rather than a Google-only admin:
 * enable/disable goes through the common automation endpoint, the run history
 * through the common export-history endpoint.  What is channel-specific here is
 * the feed URL and the selection diagnostics, because a feed channel has a
 * public artefact to show instead of a marketplace listing count.
 */

import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import { api } from '@/lib/api';
import { formatDateTime } from '@/lib/format';
import {
  PageHeader, Button, Badge, LoadingState, ErrorState, useToast,
} from '@/components/ui';

type Status = {
  channel: { id: number; code: string; name: string; is_enabled: boolean } | null;
  has_sync: boolean;
  channel_kind: string;
  feed_path: string;
  feed_url_path: string;
  feed_url: string | null;
  site_url: string | null;
  feed_exists: boolean;
  feed_size_bytes: number;
  taxonomy: { categories: number; mapped_categories: number };
  taxonomy_file: string;
  last_export: {
    id: number; status: string; total_count: number; processed_count: number;
    skipped_count: number; started_at: string | null; finished_at: string | null;
    progress?: { stats?: Record<string, number> } | null;
  } | null;
};

type Diagnostics = {
  site_url: string;
  stats: {
    catalog_total: number; eligible: number; exported: number; skipped: number;
    validation_errors: number; warnings: number; in_stock: number;
    with_brand: number; with_gtin: number; with_identifier_exists: number;
    with_google_category: number; issues_by_code: Record<string, number>;
  };
  issues: Array<{ product_id: number; code: string; severity: string; message: string }>;
};

const nf = new Intl.NumberFormat('uk-UA');

function bytes(n: number): string {
  if (!n) return '0 Б';
  if (n < 1024) return `${n} Б`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} КБ`;
  return `${(n / 1024 / 1024).toFixed(1)} МБ`;
}

function Stat({ label, value, tone = 'gray' }: { label: string; value: string | number; tone?: string }) {
  const colors: Record<string, string> = {
    gray: 'bg-gray-50 text-gray-700 border-gray-200',
    green: 'bg-green-50 text-green-700 border-green-200',
    red: 'bg-red-50 text-red-700 border-red-200',
    blue: 'bg-blue-50 text-blue-700 border-blue-200',
    yellow: 'bg-yellow-50 text-yellow-800 border-yellow-200',
  };
  return (
    <div className={`rounded-lg border p-4 ${colors[tone] || colors.gray}`}>
      <div className="text-2xl font-bold">
        {typeof value === 'number' ? value.toLocaleString('uk-UA') : value}
      </div>
      <div className="text-sm mt-1 opacity-80">{label}</div>
    </div>
  );
}

export default function GoogleOverviewPage() {
  const toast = useToast();
  const [status, setStatus] = useState<Status | null>(null);
  const [diag, setDiag] = useState<Diagnostics | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);

  const load = useCallback(() => {
    setLoading(true);
    setError('');
    api.get<Status>('/channels/google/status')
      .then(setStatus)
      .catch((e: Error) => setError(e.message || 'Не вдалось завантажити статус'))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => { load(); }, [load]);

  const runDiagnostics = useCallback(() => {
    setBusy(true);
    api.get<Diagnostics>('/channels/google/diagnostics?limit=25')
      .then(setDiag)
      .catch((e: Error) => toast.push('error', e.message))
      .finally(() => setBusy(false));
  }, [toast]);

  const generate = useCallback(async () => {
    setBusy(true);
    try {
      const res = await api.post<{ item_count: number; url: string; stats: Diagnostics['stats'] }>(
        '/channels/google/generate-feed',
      );
      toast.push('success', `Фід згенеровано: ${nf.format(res.item_count)} товарів`);
      load();
    } catch (e) {
      toast.push('error', (e as Error).message);
    } finally {
      setBusy(false);
    }
  }, [load, toast]);

  const toggle = useCallback(async () => {
    if (!status) return;
    setBusy(true);
    try {
      const current = await api.get<{ channels: Array<{ code: string; enabled: boolean }> }>(
        '/automation/status',
      );
      const codes = current.channels
        .filter((c) => c.enabled || c.code === 'google')
        .map((c) => c.code)
        .filter((c) => c !== 'google' || !status.channel?.is_enabled);
      await api.put('/automation/channels', { channel_codes: codes });
      toast.push('success', 'Налаштування каналу збережено');
      load();
    } catch (e) {
      toast.push('error', (e as Error).message);
    } finally {
      setBusy(false);
    }
  }, [status, load, toast]);

  if (loading) return <LoadingState label="Завантаження каналу Google Merchant..." />;
  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!status) return null;

  const enabled = !!status.channel?.is_enabled;
  const last = status.last_export;
  const stats = last?.progress?.stats;

  return (
    <div>
      <PageHeader
        title="Google Merchant"
        actions={
          <div className="flex gap-2">
            <Button onClick={generate} disabled={busy}>Згенерувати фід</Button>
            <Button onClick={runDiagnostics} disabled={busy}>Діагностика</Button>
          </div>
        }
      />

      {status.channel && (
        <div className="mb-4 flex items-center gap-3">
          <Badge tone={enabled ? 'green' : 'gray'}>
            {enabled ? 'Увімкнено' : 'Вимкнено'}
          </Badge>
          <Badge tone={status.has_sync ? 'blue' : 'red'}>
            {status.channel_kind === 'feed' ? 'Feed-канал' : 'Push-канал'}
          </Badge>
          <button onClick={toggle} disabled={busy} className="text-sm text-blue-600 hover:underline">
            {enabled ? 'Вимкнути' : 'Увімкнути'}
          </button>
          <span className="text-xs text-gray-400">
            Перемикач працює через спільний механізм «Автоматизація».
          </span>
        </div>
      )}

      {/* Feed URL — the public artefact Merchant Center fetches. */}
      <div className="bg-white rounded-lg border border-gray-200 p-4 mb-4">
        <h2 className="font-semibold mb-2">URL фіду</h2>
        {status.feed_url ? (
          <div className="flex items-center gap-2 flex-wrap">
            <code className="text-sm bg-gray-50 border border-gray-200 rounded px-2 py-1 break-all">
              {status.feed_url}
            </code>
            <Button
              onClick={() => {
                navigator.clipboard?.writeText(status.feed_url || '');
                setCopied(true);
                setTimeout(() => setCopied(false), 1500);
              }}
            >
              {copied ? 'Скопійовано' : 'Копіювати'}
            </Button>
          </div>
        ) : (
          <p className="text-sm text-red-600">
            Не задано публічний URL сайту. Встановіть <code>CATALOG_SYNC_PUBLIC_BASE_URL</code>{' '}
            або <code>FRONTEND_URL</code> — фіду потрібні абсолютні посилання на сторінки товарів.
          </p>
        )}
        <p className="text-xs text-gray-500 mt-2">
          Файл: <code>{status.feed_path}</code> ·{' '}
          {status.feed_exists ? `існує (${bytes(status.feed_size_bytes)})` : 'ще не згенеровано'}
        </p>
      </div>

      {/* Last run */}
      {last && (
        <div className="bg-white rounded-lg border border-gray-200 p-4 mb-4">
          <div className="flex items-center gap-3 flex-wrap">
            <h2 className="font-semibold">Останній експорт</h2>
            <Badge tone={last.status === 'SUCCEEDED' ? 'green' : last.status === 'FAILED' ? 'red' : 'yellow'}>
              {last.status}
            </Badge>
            {last.finished_at && (
              <span className="text-sm text-gray-600">{formatDateTime(last.finished_at)}</span>
            )}
            <Link href="/export/google/history" className="text-sm text-blue-600 hover:underline ml-auto">
              Вся історія →
            </Link>
          </div>
          {stats && (
            <div className="grid grid-cols-2 md:grid-cols-6 gap-3 mt-3">
              <Stat label="У каталозі" value={stats.catalog_total} />
              <Stat label="Підходящих" value={stats.eligible} tone="blue" />
              <Stat label="Експортовано" value={stats.exported} tone="green" />
              <Stat label="Пропущено" value={stats.skipped} tone="yellow" />
              <Stat label="Помилок" value={stats.validation_errors} tone="red" />
              <Stat label="Попереджень" value={stats.warnings} />
            </div>
          )}
        </div>
      )}

      {/* Selection rules — the contract, shown to the operator. */}
      <div className="bg-white rounded-lg border border-gray-200 p-4 mb-4">
        <h2 className="font-semibold mb-2">Правила відбору товарів</h2>
        <ul className="text-sm text-gray-600 list-disc pl-5 space-y-1">
          <li>Товар активний, видимий і має статус <code>PUBLISHED</code>.</li>
          <li>Ціна <code>products.price / 100</code> у UAH — без комісій Rozetka/Prom, без націнки.</li>
          <li>Є принаймні одне дійсне зображення (<code>product_images.url</code>, не приховане).</li>
          <li>Неопубліковані товари <strong>виключаються</strong>, а не експортуються як <code>out of stock</code>.</li>
          <li>Наявність: <code>in_stock → in stock</code>, решта → <code>out of stock</code>.</li>
        </ul>
        <Button onClick={runDiagnostics} disabled={busy} className="mt-3">
          Перевірити на поточних даних
        </Button>
      </div>

      {diag && (
        <div className="bg-white rounded-lg border border-gray-200 p-4 mb-4">
          <h2 className="font-semibold mb-2">Діагностика (без запису файлу)</h2>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
            <Stat label="У каталозі" value={diag.stats.catalog_total} />
            <Stat label="Підходящих" value={diag.stats.eligible} tone="blue" />
            <Stat label="Експортувалося б" value={diag.stats.exported} tone="green" />
            <Stat label="Пропущено" value={diag.stats.skipped} tone="yellow" />
            <Stat label="В наявності" value={diag.stats.in_stock} />
            <Stat label="З брендом" value={diag.stats.with_brand} />
            <Stat label="З GTIN" value={diag.stats.with_gtin} />
            <Stat label="З identifier_exists" value={diag.stats.with_identifier_exists} />
          </div>
          {Object.keys(diag.stats.issues_by_code).length > 0 && (
            <>
              <h3 className="text-sm font-medium mt-3 mb-1">Проблеми за кодами</h3>
              <ul className="text-xs text-gray-600 space-y-0.5">
                {Object.entries(diag.stats.issues_by_code).map(([code, count]) => (
                  <li key={code}><code>{code}</code>: {count}</li>
                ))}
              </ul>
            </>
          )}
          {diag.issues.length > 0 && (
            <>
              <h3 className="text-sm font-medium mt-3 mb-1">Приклади</h3>
              <ul className="text-xs text-gray-600 space-y-0.5">
                {diag.issues.slice(0, 10).map((i, n) => (
                  <li key={n}>#{i.product_id} <code>{i.code}</code> ({i.severity})</li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}

      {/* Taxonomy */}
      <div className="bg-white rounded-lg border border-gray-200 p-4">
        <h2 className="font-semibold mb-2">Google Product Taxonomy</h2>
        <p className="text-sm text-gray-600">
          Завантажено категорій: <strong>{nf.format(status.taxonomy.categories)}</strong> ·{' '}
          Змаплено внутрішніх категорій: <strong>{nf.format(status.taxonomy.mapped_categories)}</strong>
        </p>
        <p className="text-xs text-gray-500 mt-1">
          Файл: <code>{status.taxonomy_file}</code>. Без імпорту поле{' '}
          <code>g:google_product_category</code> не експортується — це не блокує експорт.
        </p>
        <Link href="/export/google/mapping" className="text-sm text-blue-600 hover:underline">
          Мапінг категорій →
        </Link>
      </div>
    </div>
  );
}
