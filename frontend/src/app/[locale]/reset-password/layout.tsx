import type { Metadata } from 'next';
import { getTranslations, setRequestLocale } from 'next-intl/server';
import { hasLocale } from 'next-intl';
import { notFound } from 'next/navigation';
import { routing } from '@/i18n/routing';
import { noindexMetadata } from '@/lib/seo';

/**
 * Password reset route — contains a token in the query string, so it must never
 * be indexed (a cached/indexed reset URL would leak a credential).
 *
 * `page.tsx` is a `'use client'` component, so `metadata` is attached in this
 * server `layout.tsx`. The route stays crawlable so the crawler can read the
 * `noindex`; it is intentionally absent from robots.txt. See `lib/seo.ts`.
 */
export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string }>;
}): Promise<Metadata> {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) return noindexMetadata('Gadgeto');
  const t = await getTranslations({ locale, namespace: 'auth' });
  return noindexMetadata(t('resetPasswordTitle'));
}

export default async function ResetPasswordLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ locale: string }>;
}) {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) notFound();
  setRequestLocale(locale);

  return <>{children}</>;
}
