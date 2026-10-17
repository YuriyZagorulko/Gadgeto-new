'use client';

import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { useRouter } from '@/i18n/navigation';
import { getMe, updateMe } from '@/lib/api';

const LOADING = (
  <div className="max-w-3xl mx-auto px-4 py-8">
    <div className="text-center text-gray-500 py-8">…</div>
  </div>
);

export default function SettingsPage() {
  const t = useTranslations('settings');
  const ta = useTranslations('account');
  const router = useRouter();
  const [user, setUser] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<{ kind: 'success' | 'error'; text: string } | null>(null);

  // Local form state, initialised from the profile.
  const [fullName, setFullName] = useState('');
  const [phone, setPhone] = useState('');

  useEffect(() => {
    let cancelled = false;
    const token = localStorage.getItem('auth_token');
    if (!token) {
      router.replace('/login');
      return;
    }
    getMe()
      .then((u) => {
        if (!cancelled) {
          setUser(u);
          setFullName(u.full_name ?? '');
          setPhone(u.phone ?? '');
          setLoading(false);
        }
      })
      .catch(() => {
        if (!cancelled) {
          localStorage.removeItem('auth_token');
          router.replace('/login');
        }
      });
    return () => {
      cancelled = true;
    };
  }, [router]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setMessage(null);
    setSaving(true);
    try {
      const updated = await updateMe({
        full_name: fullName.trim() || undefined,
        phone: phone.trim() || undefined,
      });
      setUser(updated);
      setFullName(updated.full_name ?? '');
      setPhone(updated.phone ?? '');
      setMessage({ kind: 'success', text: t('saved') });
    } catch (e: any) {
      setMessage({ kind: 'error', text: e.message || t('error') });
    } finally {
      setSaving(false);
    }
  };

  if (loading) return LOADING;

  return (
    <div className="max-w-3xl mx-auto px-4 py-8">
      <h1 className="text-2xl font-bold mb-6">{t('title')}</h1>

      {message && (
        <div
          className={`card p-4 mb-6 ${
            message.kind === 'success'
              ? 'bg-green-50 border-green-200 text-green-800'
              : 'bg-red-50 border-red-200 text-red-800'
          }`}
        >
          {message.text}
        </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-4">
        <div className="card p-6">
          <h2 className="font-semibold mb-4">{ta('profile')}</h2>

          <div className="space-y-4">
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                {t('name')}
              </label>
              <input
                type="text"
                className="input-field"
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                placeholder={t('name')}
              />
            </div>

            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                {t('phone')}
              </label>
              <input
                type="tel"
                className="input-field"
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                placeholder="+380 50 123 45 67"
              />
              <p className="mt-1 text-xs text-gray-500">
                Телефон необов'язковий. Залиште порожнім, щоб видалити.
              </p>
            </div>

            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                {t('email')}
              </label>
              <input
                type="email"
                className="input-field bg-gray-100 text-gray-500"
                value={user?.email ?? ''}
                readOnly
                aria-readonly="true"
              />
              <p className="mt-1 text-xs text-gray-500">{t('emailReadOnly')}</p>
            </div>
          </div>

          <div className="mt-6 flex items-center gap-3">
            <button
              type="submit"
              disabled={saving}
              className="btn-primary disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {saving ? t('saving') : t('save')}
            </button>
          </div>
        </div>
      </form>
    </div>
  );
}
