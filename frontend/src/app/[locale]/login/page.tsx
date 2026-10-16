'use client';
import { Suspense, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { Link, useRouter } from '@/i18n/navigation';
import { useSearchParams } from 'next/navigation';

const API_BASE = '/api/auth';

const LOADING_FALLBACK = (
  <div className="max-w-md mx-auto px-4 py-12">
    <h1 className="text-2xl font-bold mb-6 text-center">...</h1>
  </div>
);

/**
 * Читает searchParams (Google OAuth callback с access_token / error в query string).
 * Вынесено в отдельный компонент внутри Suspense, так как
 * useSearchParams() в Next.js 15 клиент-странице требует границу Suspense.
 */
function LoginContent() {
  const t = useTranslations('auth');
  const router = useRouter();
  const searchParams = useSearchParams();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [emailNotVerified, setEmailNotVerified] = useState(false);
  const [resending, setResending] = useState(false);
  const [resendSent, setResendSent] = useState(false);

  // Handle the Google OAuth callback: the backend redirects here carrying the
  // session token (access_token) or an error hint in the query string.
  useEffect(() => {
    const token = searchParams.get('access_token');
    const oauthError = searchParams.get('error');
    if (token) {
      localStorage.setItem('auth_token', token);
      // Strip the token from the URL without a page reload.
      window.history.replaceState(null, '', window.location.pathname);
      router.push('/account');
      return;
    }
    if (oauthError) {
      const messages: Record<string, string> = {
        google_cancelled: t('googleCancelled'),
        google_email_exists: t('googleEmailExists'),
        google_failed: t('googleError'),
      };
      setError(messages[oauthError] || t('googleError'));
    }
  }, [searchParams, router, t]);

  useEffect(() => {
    const token = localStorage.getItem('auth_token');
    if (token) {
      fetch('/api/auth/me', { headers: { Authorization: `Bearer ${token}` } })
        .then(r => {
          if (r.ok) router.push('/account');
        })
        .catch(() => {});
    }
  }, [router]);

  const handleGoogle = () => {
    window.location.href = `${API_BASE}/google/login`;
  };

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault(); setError(''); setEmailNotVerified(false); setResendSent(false);
    setLoading(true);
    try {
      const res = await fetch(`${API_BASE}/login`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.trim().toLowerCase(), password }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (data.detail === 'EMAIL_NOT_VERIFIED') {
          setEmailNotVerified(true);
          setError(t('emailNotVerified'));
        } else {
          setError(data.detail || t('errorInvalidCredentials'));
        }
        return;
      }
      localStorage.setItem('auth_token', data.access_token);
      router.push('/account');
    } catch (err: any) {
      setError(t('errorServer'));
    } finally {
      setLoading(false);
    }
  };

  const handleResend = async () => {
    setResending(true); setError(''); setResendSent(false);
    try {
      const res = await fetch(`${API_BASE}/resend-verification`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.trim().toLowerCase() }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setError(data.detail || t('errorServer'));
        return;
      }
      setResendSent(true);
    } catch {
      setError(t('errorServer'));
    } finally {
      setResending(false);
    }
  };

  return (
    <div className="max-w-md mx-auto px-4 py-12">
      <h1 className="text-2xl font-bold mb-6 text-center">{t('signInTitle')}</h1>
      <form onSubmit={handleLogin} className="card p-6 space-y-4">
        {error && <div className="bg-red-100 text-red-700 p-3 rounded text-sm">{error}</div>}
        {resendSent && <div className="bg-green-100 text-green-700 p-3 rounded text-sm">{t('resendSuccess')}</div>}
        <div><label className="block text-sm font-medium mb-1">{t('email')}</label><input type="email" value={email} onChange={e=>setEmail(e.target.value)} className="input-field" required /></div>
        <div><label className="block text-sm font-medium mb-1">{t('password')}</label><input type="password" value={password} onChange={e=>setPassword(e.target.value)} className="input-field" required /></div>
        <div className="text-right -mt-2">
          <Link href="/forgot-password" className="text-sm text-blue-600 hover:underline">{t('forgotPasswordLink')}</Link>
        </div>
        <button type="submit" disabled={loading} className="btn-primary w-full disabled:opacity-50">{loading ? '...' : t('signIn')}</button>
        <button
          type="button"
          onClick={handleGoogle}
          disabled={loading}
          className="w-full flex items-center justify-center gap-2 mt-3 border border-gray-300 bg-white text-gray-700 px-4 py-2 rounded-lg text-sm font-medium hover:bg-gray-50 disabled:opacity-50"
          aria-label={t('signInWithGoogle')}
        >
          <svg width="18" height="18" viewBox="0 0 24 24">
            <path
              fill="#4285F4"
              d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09"
            />
            <path
              fill="#34A853"
              d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.19v2.85c3.14 1.99 6.9 3.22 11.24 3.22q1.16 0 2.28-.19v2.59z"
            />
            <path
              fill="#FBBC05"
              d="M5.84 14.09c-.22-.66-.36-1.36-.36-2.09 0-.73.14-1.43.36-2.09V7.07H2.19C1.01 9.37.23 12.11.23 15.22c0 3.11 1.33 5.89 3.58 7.83z"
            />
            <path
              fill="#EB4335"
              d="M12 23c1.99 0 3.9-.42 5.66-1.22l3.57-2.77c-1.85-1.54-2.89-3.96-2.89-6.53 0-1.48.27-2.92.78-4.27h-3.57c-.26.81-.8 1.49-1.55 1.93V23z"
            />
          </svg>
          {t('signInWithGoogle')}
        </button>
        {emailNotVerified && (
          <div className="text-center">
            <button onClick={handleResend} disabled={resending} className="text-blue-600 hover:underline text-sm disabled:opacity-50">
              {resending ? '...' : t('resendEmailPrompt')}
            </button>
          </div>
        )}
        <p className="text-sm text-gray-500 text-center">{t('noAccountPrompt')} <Link href="/register" className="text-blue-600 hover:underline">{t('registerLink')}</Link></p>
      </form>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense fallback={LOADING_FALLBACK}>
      <LoginContent />
    </Suspense>
  );
}
