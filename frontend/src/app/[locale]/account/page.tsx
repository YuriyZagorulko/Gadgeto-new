'use client';

import { Suspense, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { useRouter } from '@/i18n/navigation';
import { useSearchParams } from 'next/navigation';
import { getMe } from '@/lib/api';

const API_BASE = '/api/auth';

const LOADING_FALLBACK = (
  <div className="max-w-3xl mx-auto px-4 py-8">
    <div className="text-center text-gray-500 py-8">…</div>
  </div>
);

/**
 * Reads searchParams (Google OAuth callback with access_token in query string).
 * Extracted into a separate component inside Suspense, because
 * useSearchParams() in Next.js 15 client page requires a Suspense boundary.
 */
function AccountContent() {
  const t = useTranslations('account');
  const searchParams = useSearchParams();
  const router = useRouter();
  const [user, setUser] = useState<any>(null);
  const [loading, setLoading] = useState(true);

  // The Google OAuth callback redirects here with the session token in the
  // query string. Persist it to localStorage, clean the URL, then log in.
  useEffect(() => {
    const token = searchParams.get('access_token');
    if (token) {
      localStorage.setItem('auth_token', token);
      window.history.replaceState(null, '', window.location.pathname);
    }
  }, [searchParams]);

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

  if (loading) {
    return LOADING_FALLBACK;
  }

  return (
    <div className="max-w-3xl mx-auto px-4 py-8">
      <h1 className="text-2xl font-bold mb-6">{t('title')}</h1>
      {!user ? (
        <div className="text-center text-gray-500 py-8">…</div>
      ) : (
        <div className="space-y-4">
          <div className="card p-6">
            <h2 className="font-semibold mb-3">{t('profile')}</h2>
            <div className="text-sm space-y-2 text-gray-600">
              <div>{t('name')} {user.full_name}</div>
              <div>{t('email')} {user.email}</div>
              {user.phone && <div>{t('phone')} {user.phone}</div>}
              <div className="flex items-center gap-2">
                <span className={
                  user.email_verified
                    ? 'text-green-600 bg-green-50 px-2 py-0.5 rounded text-xs font-medium'
                    : 'text-yellow-600 bg-yellow-50 px-2 py-0.5 rounded text-xs font-medium'
                }>
                  {user.email_verified ? t('emailVerified') : t('emailNotVerified')}
                </span>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default function AccountPage() {
  return (
    <Suspense fallback={LOADING_FALLBACK}>
      <AccountContent />
    </Suspense>
  );
}
