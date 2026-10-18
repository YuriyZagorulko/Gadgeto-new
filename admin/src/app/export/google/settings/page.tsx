'use client';

/**
 * Google Merchant configuration.
 *
 * Three things need configuring for the feed to be publishable: the public site
 * URL (the feed must carry absolute, crawlable links), the Google Product
 * Taxonomy file, and — outside Gadgeto — the Merchant Center data source that
 * points at the generated feed.  All are shown with their real, current values;
 * nothing is hard-coded to a domain.
 *
 * IMPORTANT: Gadgeto *generates a feed file*. It has no OAuth/API integration
 * with Google Merchant Center, so this page must never imply a connection.
 * The Generate action rewrites the file that Merchant Center fetches.
 */

import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import { api } from '@/lib/api';
import { formatDateTime } from '@/lib/format';
import {
  PageHeader, Button, LoadingState, ErrorState, useToast,
} from '@/components/ui';

const nf = new Intl.NumberFormat('uk-UA');

function bytes(n: number): string {
  if (!n) return '0 Б';
  if (n < 1024) return `${n} Б`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} КБ`;
  return `${(n / 1024 / 1024).toFixed(1)} МБ`;
}

/** One row of the shared ``sync_runs`` table, as returned by /channels/google/status. */
type RunRow = {
  id: number;
  status: string;
  total_count: number;
  processed_count: number;
  created_count: number;
  failed_count: number;
  skipped_count: number;
  started_at: string | null;
  finished_at: string | null;
  progress?: { stats?: Record<string, number> } | null;
};

type Status = {
  site_url: string | null;
  feed_url: string | null;
  feed_path: string;
  feed_exists: boolean;
  feed_size_bytes: number;
  /** True when GOOGLE_MERCHANT_* credentials enable optional datasources.fetch. */
  merchant_center_connected: boolean;
  taxonomy_file: string;
  taxonomy: { categories: number; mapped_categories: number };
  last_export: RunRow | null;
  last_successful_export: RunRow | null;
};
type Preview = {
  file: string; total: number; skipped_lines: number;
  sample: Array<{ external_id: string; name: string; path: string }>;
};
type GenerateResult = {
  ok: boolean;
  item_count: number;
  url: string;
  stats: Record<string, number>;
};

export default function GoogleSettingsPage() {
  const toast = useToast();
  const [status, setStatus] = useState<Status | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [path, setPath] = useState('');
  const [copied, setCopied] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [lastResult, setLastResult] = useState<GenerateResult | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError('');
    api.get<Status>('/channels/google/status')
      .then(setStatus)
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => { load(); }, [load]);

  /**
   * Regenerate the feed file. Calls the SAME endpoint the overview page uses
   * (POST /channels/google/generate-feed) — there is deliberately only one feed
   * generation path in the codebase.
   */
  const generate = useCallback(async () => {
    setGenerating(true);
    try {
      const res = await api.post<GenerateResult>('/channels/google/generate-feed');
      setLastResult(res);
      toast.push('success', `Фід згенеровано: ${nf.format(res.item_count)} товарів`);
      load();
    } catch (e) {
      toast.push('error', (e as Error).message);
    } finally {
      setGenerating(false);
    }
  }, [load, toast]);

  const copyUrl = useCallback(async () => {
    if (!status?.feed_url) return;
    try {
      await navigator.clipboard.writeText(status.feed_url);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      toast.push('error', 'Не вдалося скопіювати — виділіть URL вручну');
    }
  }, [status, toast]);

  const doPreview = useCallback(async () => {
    setBusy(true);
    try {
      const q = path ? `?path=${encodeURIComponent(path)}` : '';
      setPreview(await api.get<Preview>(`/channels/google/taxonomy/preview${q}`));
    } catch (e) {
      toast.push('error', (e as Error).message);
    } finally {
      setBusy(false);
    }
  }, [path, toast]);

  const doImport = useCallback(async () => {
    setBusy(true);
    try {
      const res = await api.post<{ created: number; updated: number; total: number }>(
        '/channels/google/taxonomy/import',
        path ? { path } : {},
      );
      toast.push('success', `Імпортовано: створено ${res.created}, оновлено ${res.updated}`);
      load();
    } catch (e) {
      toast.push('error', (e as Error).message);
    } finally {
      setBusy(false);
    }
  }, [path, load, toast]);

  if (loading) return <LoadingState label="Завантаження налаштувань..." />;
  if (error) return <ErrorState message={error} onRetry={load} />;
  if (!status) return null;

  return (
    <div className="space-y-4">
      <PageHeader title="Google Merchant — налаштування" />

      {/* ── Google Merchant Center: the feed URL Google actually fetches ── */}
      <div className="bg-white rounded-lg border-2 border-blue-200 p-4">
        <div className="flex items-start justify-between gap-4 mb-3">
          <div>
            <h2 className="font-semibold">Google Merchant Center — фід</h2>
            <p className="text-sm text-gray-600 mt-1">
              Це джерело даних, яке додається в Merchant Center. Google періодично
              забирає цей файл за розкладом.
            </p>
          </div>
          <Button
            onClick={generate}
            loading={generating}
            disabled={generating || !status.site_url}
            title={status.site_url ? undefined : 'Спершу задайте публічний URL сайту нижче'}
          >
            Згенерувати фід
          </Button>
        </div>

        {status.feed_url ? (
          <div className="bg-gray-50 border border-gray-200 rounded p-3">
            <div className="text-xs text-gray-500 mb-1">Публічний URL фіду</div>
            <div className="flex flex-wrap items-center gap-2">
              <code className="text-sm break-all flex-1 min-w-[260px]">
                {status.feed_url}
              </code>
              <Button size="sm" variant="secondary" onClick={copyUrl}>
                {copied ? 'Скопійовано' : 'Копіювати URL'}
              </Button>
              <a
                href={status.feed_url}
                target="_blank"
                rel="noreferrer noopener"
                className="inline-flex items-center text-sm text-blue-600 hover:underline"
              >
                Відкрити фід ↗
              </a>
            </div>
          </div>
        ) : (
          <p className="text-sm text-red-600">
            Публічний URL сайту не задано — фіди не буде. Встановіть{' '}
            <code>CATALOG_SYNC_PUBLIC_BASE_URL</code> або <code>FRONTEND_URL</code>.
          </p>
        )}

        <dl className="grid grid-cols-1 sm:grid-cols-2 gap-2 mt-3 text-sm">
          <div className="border border-gray-200 rounded p-2">
            <dt className="text-xs text-gray-500">Файл фіду згенеровано</dt>
            <dd className={status.feed_exists ? 'text-green-700 font-medium' : 'text-red-600 font-medium'}>
              {status.feed_exists ? `Так — ${bytes(status.feed_size_bytes)}` : 'Ні'}
            </dd>
          </div>
          <div className="border border-gray-200 rounded p-2">
            <dt className="text-xs text-gray-500">Merchant API (fetch URL-фіду)</dt>
            <dd className="text-gray-700 font-medium">
              {status.merchant_center_connected
                ? 'Так — налаштовано datasources.fetch'
                : 'Ні — лише Scheduled fetch за Feed URL'}
            </dd>
          </div>
        </dl>
        <p className="text-xs text-gray-500 mt-2">
          URL-фід — єдине джерело товарів у Merchant Center. Gadgeto{' '}
          <strong>не завантажує товари через Content API</strong> (немає
          products.insert / OAuth через цей інтерфейс). Якщо задано{' '}
          <code>GOOGLE_MERCHANT_ACCOUNT_ID</code>,{' '}
          <code>GOOGLE_MERCHANT_DATASOURCE_ID</code> і{' '}
          <code>GOOGLE_MERCHANT_ACCESS_TOKEN</code>, автоматичний цикл може
          викликати <code>datasources.fetch</code> для вже налаштованого
          URL-джерела. Без цих змінних Google забирає файл за власним
          розкладом — генерація файлу не є доказом обробки товарів.
        </p>
      </div>

      {/* Result of the last generation */}
      {(lastResult || status.last_export) && (
        <div className="bg-white rounded-lg border border-gray-200 p-4">
          <h2 className="font-semibold mb-2">Остання генерація фіду</h2>
          {(() => {
            // Prefer the just-completed response; fall back to the recorded run.
            const run = lastResult
              ? {
                  status: 'SUCCEEDED',
                  processed_count: lastResult.item_count,
                  skipped_count: lastResult.stats?.skipped ?? 0,
                  failed_count: 0,
                  progress: { stats: lastResult.stats ?? {} },
                }
              : status.last_export!;
            const s = run.progress?.stats ?? {};
            return (
              <div className="flex flex-wrap gap-x-6 gap-y-1 text-sm text-gray-600">
                <span>
                  Статус:{' '}
                  <strong className={run.status === 'SUCCEEDED' ? 'text-green-700' : 'text-red-600'}>
                    {run.status}
                  </strong>
                </span>
                <span>Експортовано: <strong>{nf.format(run.processed_count)}</strong></span>
                <span>Пропущено: <strong>{nf.format(run.skipped_count)}</strong></span>
                <span>Помилки: <strong>{nf.format(s.validation_errors ?? run.failed_count)}</strong></span>
                <span>Попередження: <strong>{nf.format(s.warnings ?? 0)}</strong></span>
              </div>
            );
          })()}
          {status.last_export?.finished_at && (
            <p className="text-xs text-gray-500 mt-1">
              Завершено: {formatDateTime(status.last_export.finished_at)}
            </p>
          )}
          {status.last_successful_export?.finished_at && (
            <p className="text-xs text-gray-500">
              Остання успішна генерація:{' '}
              {formatDateTime(status.last_successful_export.finished_at)}
            </p>
          )}
        </div>
      )}

      {/* How the feed is actually used by Merchant Center */}
      <div className="bg-white rounded-lg border border-gray-200 p-4">
        <h2 className="font-semibold mb-2">Як підключити в Merchant Center</h2>
        <ol className="list-decimal pl-5 space-y-1 text-sm text-gray-600">
          <li>Відкрийте Merchant Center → <strong>Products</strong> → <strong>Feeds</strong> (Дані).</li>
          <li>Додайте джерело даних і вставте наведений вище <strong>Feed URL</strong>.</li>
          <li>
            Оберіть <strong>Scheduled fetch</strong> — Google забиратиме файл за розкладом
            (щодня/щотижня), а не за запитом.
          </li>
          <li>
            Кнопка «Згенерувати фід» лише <strong>перезаписує файл</strong>. Вона
            не надсилає товари в Google і не оновлює Merchant Center напряму.
          </li>
        </ol>
        <p className="text-xs text-gray-500 mt-2">
          Товари, згенеровані після останнього забору, Google побачить наступного разу
          за розкладом. Перевірити результат:{' '}
          <Link href="/export/google/history" className="text-blue-600 hover:underline">
            «Історія експортів»
          </Link>
          .
        </p>
      </div>
      {/* Public site URL — the base the feed URL above is built from */}
      <div className="bg-white rounded-lg border border-gray-200 p-4">
        <h2 className="font-semibold mb-2">Публічний URL сайту</h2>
        {status.site_url ? (
          <>
            <code className="text-sm bg-gray-50 border border-gray-200 rounded px-2 py-1">
              {status.site_url}
            </code>
            <p className="text-xs text-gray-500 mt-2">
              Джерело: <code>CATALOG_SYNC_PUBLIC_BASE_URL</code> або{' '}
              <code>FRONTEND_URL</code>. Фід формує абсолютні{' '}
              <code>&lt;link&gt;</code> та <code>&lt;g:image_link&gt;</code> саме з нього.
              У production локальна адреса (<code>localhost</code>,{' '}
              <code>backend:8000</code>) блокує публікацію фіду.
            </p>
          </>
        ) : (
          <p className="text-sm text-red-600">
            Не задано. Експорт буде відхилено з помилкою 409 — встановіть{' '}
            <code>CATALOG_SYNC_PUBLIC_BASE_URL</code> або <code>FRONTEND_URL</code>.
          </p>
        )}
      </div>

      {/* Taxonomy */}

      <div className="bg-white rounded-lg border border-gray-200 p-4">
        <h2 className="font-semibold mb-2">Google Product Taxonomy</h2>
        <p className="text-sm text-gray-600 mb-2">
          Файл за замовчуванням: <code>{status.taxonomy_file}</code>
          {' '}— перекриття змінною <code>GOOGLE_TAXONOMY_FILE</code>.
        </p>
        <p className="text-sm text-gray-600 mb-3">
          Завантажено: <strong>{status.taxonomy.categories}</strong> категорій ·{' '}
          змаплено: <strong>{status.taxonomy.mapped_categories}</strong>
        </p>

        <label className="block text-sm text-gray-600 mb-1">
          Шлях до файлу (необов&apos;язково, за замовчуванням — вище)
        </label>
        <input
          value={path}
          onChange={(e) => setPath(e.target.value)}
          placeholder={status.taxonomy_file}
          className="w-full border border-gray-300 rounded px-2 py-1 text-sm mb-3"
        />

        <div className="flex gap-2">
          <Button onClick={doPreview} disabled={busy}>Перевірити файл</Button>
          <Button onClick={doImport} disabled={busy}>Імпортувати таксономію</Button>
          <Link href="/export/google/mapping" className="self-center text-sm text-blue-600 hover:underline ml-2">
            Мапінг категорій →
          </Link>
        </div>

        {preview && (
          <div className="mt-3 text-xs text-gray-600">
            <p>Рядків: <strong>{preview.total}</strong>, пропущено: {preview.skipped_lines}</p>
            <ul className="mt-1 space-y-0.5">
              {preview.sample.slice(0, 8).map((s) => (
                <li key={s.external_id}><code>{s.external_id}</code> — {s.path}</li>
              ))}
            </ul>
          </div>
        )}

        <div className="mt-4 bg-gray-50 border border-gray-200 rounded p-3 text-xs text-gray-600">
          <p className="font-medium mb-1">Де взяти файл</p>
          <p>
            Merchant Center → Settings (Налаштування) → Products (Товари) → Taxonomy →
            завантаження. Формат: один рядок на категорію —
            <code>числовий_id&lt;TAB&gt;Шлях &gt; Підшлях</code>.
          </p>
          <p className="mt-1">
            Після імпорту заповніть мапінг внутрішніх категорій на сторінці
            {' '}<Link href="/export/google/mapping" className="text-blue-600 hover:underline">«Мапінг категорій»</Link>.
          </p>
        </div>
      </div>

      {/* What is deliberately NOT here */}
      <div className="bg-white rounded-lg border border-gray-200 p-4">
        <h2 className="font-semibold mb-2">Що налаштовується НЕ тут</h2>
        <ul className="text-sm text-gray-600 list-disc pl-5 space-y-1">
          <li>GTIN/EAN: береться лише з <code>products.barcode</code> і лише після перевірки контрольної цифри. Немає поля — немає і GTIN.</li>
          <li>MPN: у каталозі немає колонки, тому поле не вигадується.</li>
          <li>Ціна: завжди <code>products.price / 100</code> у UAH. Націнка/комісія каналів не застосовується.</li>
          <li>
            OAuth через UI, Content API (пряме завантаження товарів) і рекламні
            кампанії — поза межами цього каналу. Опційно підтримується лише
            Merchant API <code>datasources.fetch</code> для наявного Feed URL.
          </li>
        </ul>
      </div>
    </div>
  );
}
