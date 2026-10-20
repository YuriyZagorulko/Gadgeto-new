'use client';

import { useCallback, useEffect, useState } from 'react';
import { api } from '@/lib/api';
import {
  PageHeader, Button, Input, LoadingState, ErrorState, useToast,
} from '@/components/ui';
import {
  type NotificationSettings,
  normalizeEmailInput,
  normalizeRecipientList,
  validateEmailInput,
} from '@/lib/notificationSettings';

const emptySettings = (): NotificationSettings => ({
  events: { new_order: { enabled: false } },
  recipients: [],
});

export default function NotificationSettingsPage() {
  const toast = useToast();
  const [settings, setSettings] = useState<NotificationSettings>(emptySettings);
  const [draft, setDraft] = useState<NotificationSettings>(emptySettings);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [newEmail, setNewEmail] = useState('');
  const [newEmailError, setNewEmailError] = useState('');
  const [editingIndex, setEditingIndex] = useState<number | null>(null);
  const [editDraft, setEditDraft] = useState('');
  const [editError, setEditError] = useState('');

  const load = useCallback(() => {
    setLoading(true);
    setError('');
    return api.get<NotificationSettings>('/notifications/settings')
      .then((data) => {
        setSettings(data);
        setDraft(data);
      })
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => { load(); }, [load]);

  const dirty =
    draft.events.new_order.enabled !== settings.events.new_order.enabled
    || JSON.stringify(draft.recipients) !== JSON.stringify(settings.recipients);

  const addRecipient = () => {
    const err = validateEmailInput(newEmail);
    if (err) {
      setNewEmailError(err);
      return;
    }
    const email = normalizeEmailInput(newEmail);
    if (draft.recipients.some((r) => r.toLowerCase() === email)) {
      setNewEmailError('Такий email уже в списку');
      return;
    }
    setDraft((d) => ({ ...d, recipients: [...d.recipients, email] }));
    setNewEmail('');
    setNewEmailError('');
  };

  const startEdit = (index: number) => {
    setEditingIndex(index);
    setEditDraft(draft.recipients[index] || '');
    setEditError('');
  };

  const saveEdit = () => {
    if (editingIndex === null) return;
    const err = validateEmailInput(editDraft);
    if (err) {
      setEditError(err);
      return;
    }
    const email = normalizeEmailInput(editDraft);
    if (draft.recipients.some((r, i) => i !== editingIndex && r.toLowerCase() === email)) {
      setEditError('Такий email уже в списку');
      return;
    }
    setDraft((d) => {
      const recipients = [...d.recipients];
      recipients[editingIndex] = email;
      return { ...d, recipients };
    });
    setEditingIndex(null);
    setEditDraft('');
    setEditError('');
  };

  const removeRecipient = (index: number) => {
    setDraft((d) => ({
      ...d,
      recipients: d.recipients.filter((_, i) => i !== index),
    }));
    if (editingIndex === index) {
      setEditingIndex(null);
      setEditDraft('');
    }
  };

  const save = async () => {
    setSaving(true);
    try {
      const recipients = normalizeRecipientList(draft.recipients);
      const payload: NotificationSettings = {
        events: { new_order: { enabled: draft.events.new_order.enabled } },
        recipients,
      };
      const saved = await api.put<NotificationSettings>('/notifications/settings', payload);
      setSettings(saved);
      setDraft(saved);
      toast.push('success', 'Налаштування сповіщень збережено');
    } catch (e: unknown) {
      toast.push('error', (e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  if (loading) return <LoadingState label="Завантаження сповіщень..." />;
  if (error) return <ErrorState message={error} onRetry={load} />;

  return (
    <div>
      <PageHeader
        title="Сповіщення"
        actions={
          dirty ? (
            <Button loading={saving} onClick={save}>Зберегти</Button>
          ) : null
        }
      />
      <p className="text-xs text-gray-400 mb-6">
        Email-сповіщення для адміністраторів. Одержувачі та події налаштовуються незалежно.
        Якщо список одержувачів порожній або подію вимкнено, листи не надсилаються.
      </p>

      <section className="bg-white border border-gray-200 rounded-lg p-4 mb-6 max-w-2xl">
        <h2 className="text-sm font-semibold text-gray-700 mb-3">Події</h2>
        <label className="flex items-start gap-3 cursor-pointer">
          <input
            type="checkbox"
            className="mt-1"
            checked={draft.events.new_order.enabled}
            onChange={(e) => setDraft((d) => ({
              ...d,
              events: { new_order: { enabled: e.target.checked } },
            }))}
          />
          <span>
            <span className="block text-sm font-medium">Нове замовлення</span>
            <span className="block text-xs text-gray-500">
              Лист після успішного оформлення замовлення на сайті (не при зміні статусу).
            </span>
          </span>
        </label>
      </section>

      <section className="bg-white border border-gray-200 rounded-lg p-4 max-w-2xl">
        <h2 className="text-sm font-semibold text-gray-700 mb-3">Одержувачі</h2>
        {draft.recipients.length === 0 && (
          <p className="text-sm text-gray-400 mb-3">Список порожній — сповіщення не надсилатимуться.</p>
        )}
        <ul className="space-y-2 mb-4">
          {draft.recipients.map((email, index) => (
            <li key={`${email}-${index}`} className="flex flex-wrap items-center gap-2 text-sm">
              {editingIndex === index ? (
                <>
                  <Input
                    value={editDraft}
                    onChange={(e) => setEditDraft(e.target.value)}
                    className="flex-1 min-w-[200px]"
                    autoFocus
                  />
                  {editError && <span className="text-xs text-red-600 w-full">{editError}</span>}
                  <Button size="sm" onClick={saveEdit}>OK</Button>
                  <Button size="sm" variant="secondary" onClick={() => setEditingIndex(null)}>Скасувати</Button>
                </>
              ) : (
                <>
                  <span className="font-mono text-gray-800">{email}</span>
                  <Button size="sm" variant="secondary" onClick={() => startEdit(index)}>Змінити</Button>
                  <Button size="sm" variant="secondary" onClick={() => removeRecipient(index)}>Видалити</Button>
                </>
              )}
            </li>
          ))}
        </ul>
        <div className="flex flex-wrap items-start gap-2 border-t border-gray-100 pt-4">
          <div className="flex-1 min-w-[200px]">
            <Input
              type="email"
              placeholder="email@example.com"
              value={newEmail}
              onChange={(e) => { setNewEmail(e.target.value); setNewEmailError(''); }}
              onKeyDown={(e) => e.key === 'Enter' && (e.preventDefault(), addRecipient())}
            />
            {newEmailError && <p className="text-xs text-red-600 mt-1">{newEmailError}</p>}
          </div>
          <Button variant="secondary" onClick={addRecipient}>Додати</Button>
        </div>
      </section>

      {dirty && (
        <div className="mt-4 flex gap-2">
          <Button loading={saving} onClick={save}>Зберегти зміни</Button>
          <Button variant="secondary" onClick={() => setDraft(settings)}>Скасувати</Button>
        </div>
      )}
    </div>
  );
}
