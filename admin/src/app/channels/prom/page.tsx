'use client';

import { useEffect, useState, useCallback } from 'react';
import { api } from '@/lib/api';
import { PageHeader, Button, Badge, LoadingState, useToast } from '@/components/ui';

type PromStatus = {
  configured: boolean;
  channel: { id: number; is_enabled: boolean } | null;
  last_export: {
    id: number;
    created_at?: string;
    started_at?: string | null;
    finished_at?: string | null;
    status: string;
    progress?: { import_id?: string | number; feed_url?: string } | null;
  } | null;
  feed_path: string;
  feed_url?: string | null;
};

type TestResult = { ok: boolean; shop_info?: Record<string, unknown>; detail?: string };
type FeedResult = { ok: boolean; product_count?: number; categories_count?: number; path?: string; detail?: string };

const FEED_URL = '/static/exports/prom.xml';

export default function PromChannelPage() {
  const toast = useToast();
  const [status, setStatus] = useState<PromStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [testing, setTesting] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [testResult, setTestResult] = useState<TestResult | null>(null);
  const [feedResult, setFeedResult] = useState<FeedResult | null>(null);
  const [copied, setCopied] = useState(false);

  const loadStatus = useCallback(() => {
    setLoading(true);
    setError('');
    api.get<PromStatus>('/admin/channels/prom/status')
      .then((d) => setStatus(d))
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => { loadStatus(); }, [loadStatus]);

  const handleTestConnection = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const res = await fetch('/api/v1/admin/channels/prom/test-connection', {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + (localStorage.getItem('admin_token') || '') },
      });
      const data = await res.json();
      setTestResult(data);
      if (!data.ok) toast.push('error', data.detail || 'Помилка підключення');
      else toast.push('success', 'Підключення успішне');
    } catch (e: any) {
      setTestResult({ ok: false, detail: String(e) });
      toast.push('error', String(e));
    } finally {
      setTesting(false);
    }
  };

  const handleGenerateFeed = async () => {
    setGenerating(true);
    setFeedResult(null);
    try {
      const res = await fetch('/api/v1/admin/channels/prom/generate-feed', {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + (localStorage.getItem('admin_token') || '') },
      });
      const data = await res.json();
      setFeedResult(data);
      if (data.ok) toast.push('success', `Фід згенеровано: ${data.product_count} товарів`);
      else toast.push('error', data.detail || 'Помилка генерації');
    } catch (e: any) {
      setFeedResult({ ok: false, detail: String(e) });
      toast.push('error', String(e));
    } finally {
      setGenerating(false);
    }
  };

  const handleCopyFeedUrl = () => {
    const fullUrl = status?.feed_url || (window.location.origin + FEED_URL);
    navigator.clipboard.writeText(fullUrl).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
      toast.push('success', 'URL скопійовано');
    }).catch(() => toast.push('error', 'Не вдалося скопіювати'));
  };

  if (loading) return <LoadingState label="Завантаження статусу Prom.ua..." />;
  if (error) return <div className="p-6"><div className="bg-red-50 border border-red-200 rounded-lg p-4 text-red-700">{error}</div></div>;

  const connected = status?.configured === true;

  return (
    <div className="p-6 max-w-4xl">
      <PageHeader title="Prom.ua" />

      {/* Connection status */}
      <div className="bg-white rounded-lg border border-gray-200 p-6 mb-6">
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-base font-semibold">Статус підключення</h2>
          <Badge tone={connected ? 'green' : 'red'}>
            {connected ? 'Підключено' : 'Не налаштовано'}
          </Badge>
        </div>
        <div className="flex items-center gap-2 text-sm">
          <span className="w-3 h-3 rounded-full inline-block"
                style={{ backgroundColor: connected ? '#22c55e' : '#ef4444' }} />
          <span className="text-gray-600">
            {connected ? 'PROM_TOKEN присутній' : 'PROM_TOKEN відсутній — додайте в .env'}
          </span>
        </div>
        <div className="mt-4">
          <Button onClick={handleTestConnection} loading={testing} disabled={!connected}>
            {testing ? 'Тестування...' : 'Тест підключення'}
          </Button>
          {testResult && (
            <div className={`mt-3 p-3 rounded-lg text-sm ${testResult.ok ? 'bg-green-50 text-green-700' : 'bg-red-50 text-red-700'}`}>
              {testResult.ok ? '✅ Підключення до API Prom.ua успішне' : `❌ ${testResult.detail || 'Помилка'}`}
            </div>
          )}
        </div>
      </div>

      {/* Feed */}
      <div className="bg-white rounded-lg border border-gray-200 p-6 mb-6">
        <h2 className="text-base font-semibold mb-4">XML-фід</h2>
        <p className="text-sm text-gray-600 mb-3">Фід для імпорту товарів у Prom.ua у форматі Yandex Market.</p>
        <div className="flex items-center gap-3 mb-4">
          <code className="text-sm bg-gray-50 px-3 py-1.5 rounded border border-gray-200 flex-1 truncate">
            {status?.feed_url || (window.location.origin + FEED_URL)}
          </code>
          <Button variant="secondary" onClick={handleCopyFeedUrl}>
            {copied ? 'Скопійовано' : 'Копіювати'}
          </Button>
        </div>
        <div className="flex items-center gap-3">
          <Button onClick={handleGenerateFeed} loading={generating}>
            {generating ? 'Генерація...' : 'Запустити експорт (генерація фіду)'}
          </Button>
        </div>
        {feedResult && (
          <div className={`mt-3 p-3 rounded-lg text-sm ${feedResult.ok ? 'bg-green-50 text-green-700' : 'bg-red-50 text-red-700'}`}>
            {feedResult.ok
              ? `✅ Фід згенеровано: ${feedResult.product_count} товарів, ${feedResult.categories_count} категорій`
              : `❌ ${feedResult.detail || 'Помилка генерації'}`}
          </div>
        )}
      </div>

      {/* Last export */}
      <div className="bg-white rounded-lg border border-gray-200 p-6">
        <h2 className="text-base font-semibold mb-4">Останній експорт</h2>
        {status?.last_export ? (
          <div className="text-sm space-y-1">
            <div className="flex gap-2">
              <span className="text-gray-500 w-24">Статус:</span>
              <Badge tone={status.last_export.status === 'SUCCEEDED' ? 'green' : 'yellow'}>
                {status.last_export.status}
              </Badge>
            </div>
            <div className="flex gap-2">
              <span className="text-gray-500 w-24">Дата:</span>
              <span>{status.last_export.created_at || '—'}</span>
            </div>
            <div className="flex gap-2">
              <span className="text-gray-500 w-24">ID:</span>
              <span className="font-mono">{status.last_export.id}</span>
            </div>
            {status.last_export.progress?.import_id != null && (
              <div className="flex gap-2">
                <span className="text-gray-500 w-24">Prom job:</span>
                <span className="font-mono">{String(status.last_export.progress.import_id)}</span>
              </div>
            )}
          </div>
        ) : (
          <p className="text-sm text-gray-400">Експортів ще не було</p>
        )}
      </div>
    </div>
  );
}
