'use client';

import { useState } from 'react';
import { useTranslations } from 'next-intl';

export default function NotifyWhenAvailable({ productId, productName }: { productId: number; productName: string }) {
  const t = useTranslations('product');
  const [email, setEmail] = useState('');
  const [sent, setSent] = useState(false);
  const [error, setError] = useState('');

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!email.trim()) return;
    setError('');
    try {
      const res = await fetch('/api/back-in-stock', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ product_id: productId, email: email.trim(), name: productName }),
      });
      if (!res.ok) throw new Error();
      setSent(true);
    } catch {
      setError(t('notifyError'));
    }
  };

  if (sent) {
    return (
      <div className="mt-3 p-3 bg-green-50 border border-green-200 rounded text-sm text-green-700">
        {t('notifySuccess')}
      </div>
    );
  }

  return (
    <form onSubmit={handleSubmit} className="mt-3">
      <p className="text-sm font-medium text-gray-700 mb-2">{t('notifyTitle')}</p>
      <div className="flex gap-2">
        <input
          type="text"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder={t('notifyPlaceholder')}
          className="flex-1 px-3 py-2 text-sm border border-gray-300 rounded-lg focus:ring-2 focus:ring-blue-500 focus:outline-none"
          required
        />
        <button
          type="submit"
          className="px-4 py-2 text-sm font-medium bg-blue-600 text-white rounded-lg hover:bg-blue-700 transition"
        >
          {t('notifyWhenAvailable')}
        </button>
      </div>
      {error && <p className="mt-1 text-xs text-red-600">{error}</p>}
    </form>
  );
}