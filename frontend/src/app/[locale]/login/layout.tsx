import type { Metadata } from 'next';
import { getTranslations, setRequestLocale } from 'next-intl/server';
import { hasLocale } from 'next-intl';
import { notFound } from 'next/navigation';
import { routing } from '@/i18n/routing';
import { noindexMetadata } from '@/lib/seo';

/**
 * Sign-in route — authentication UI has no SEO value and must not be indexed.
 *
 * `page.tsx` is a `'use client'` component, so `metadata` is attached in this
 * server `layout.tsx` instead. The route stays crawlable on purpose so the
 * crawler can read the `noindex`; it is intentionally absent from robots.txt.
 * See `lib/seo.ts`.
 *
 * The title reuses the same translation key as the page's own H1, so no new
 * user-facing copy is introduced.
 */
export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string }>;
}): Promise<Metadata> {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) return noindexMetadata('Gadgeto');
  const t = await getTranslations({ locale, namespace: 'auth' });
  return noindexMetadata(t('signInTitle'));
}

export default async function LoginLayout({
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
