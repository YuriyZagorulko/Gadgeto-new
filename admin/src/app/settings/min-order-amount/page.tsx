'use client';

import { useEffect, useState } from 'react';
import { api } from '@/lib/api';
import { PageHeader, Button, Input, LoadingState, ErrorState, useToast } from '@/components/ui';
import { MIN_ORDER_AMOUNT_KEY, validateMinOrderAmountInput } from '@/lib/minOrderAmount';

type SettingItem = { key: string; value: string | null; is_secret: boolean; has_value: boolean };

export default function MinOrderAmountPage() {
  const toast = useToast();
  const [value, setValue] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError('');
    api.get<{ items: SettingItem[] }>('/settings')
      .then((d) => {
        if (!cancelled) {
          const item = (d.items || []).find((s) => s.key === MIN_ORDER_AMOUNT_KEY);
          setValue(item?.value ?? null);
          setDraft(item?.value ?? '');
        }
      })
      .catch((e) => !cancelled && setError(e.message))
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, []);

  const save = async () => {
    const normalized = validateMinOrderAmountInput(draft);
    if (normalized === null) {
      toast.push('error', 'Введіть число більше або рівне 0, максимум 2 знаки після коми');
      return;
    }
    setSaving(true);
    try {
      await api.put(`/settings/${encodeURIComponent(MIN_ORDER_AMOUNT_KEY)}`, { value: normalized });
      toast.push('success', 'Мінімальну суму замовлення збережено');
      setValue(normalized);
    } catch (e: unknown) {
      toast.push('error', (e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  if (error) return <ErrorState message={error} onRetry={() => window.location.reload()} />;
  if (loading) return <LoadingState label="Завантаження налаштування..." />;

  const currentDisplay = value !== null && value !== '' ? `${value} грн` : 'не задано (обмеження вимкнено)';

  return (
    <div className="space-y-4">
      <PageHeader title="Мінімальна сума замовлення" />
      <p className="text-sm text-gray-600">
        Замовлення на суму меншу за вказану буде відхилено під час оформлення.{' '}
        <span className="font-medium">Значення 0 вимикає обмеження.</span>
      </p>

      <section className="bg-white border border-gray-200 rounded-lg p-6 max-w-md">
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Мінімальна сума замовлення, грн
        </label>
        <Input
          type="number"
          min="0"
          step="0.01"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="0"
          className="mb-3"
        />
        <p className="text-xs text-gray-500 mb-4">
          Введіть неотрицателне число з максимум двома знаками після коми.
        </p>
        <Button
          loading={saving}
          onClick={save}
          className="w-full"
        >
          Зберегти
        </Button>
      </section>

      <section className="bg-gray-50 border border-gray-200 rounded-lg p-4 max-w-md">
        <h3 className="text-sm font-semibold text-gray-700 mb-2">Поточне значення</h3>
        <p className="text-sm font-mono text-gray-800">{currentDisplay}</p>
        {value === '0' || value === null ? (
          <p className="text-xs text-gray-500 mt-1">Обмеження вимкнено — замовлення будь-якої суми приймаються.</p>
        ) : (
          <p className="text-xs text-gray-500 mt-1">Замовлення на меншу суму будуть відхилятися.</p>
        )}
      </section>
    </div>
  );
}