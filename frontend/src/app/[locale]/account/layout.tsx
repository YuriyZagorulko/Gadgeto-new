import type { Metadata } from 'next';
import { getTranslations, setRequestLocale } from 'next-intl/server';
import { hasLocale } from 'next-intl';
import { notFound } from 'next/navigation';
import { routing } from '@/i18n/routing';
import { noindexMetadata } from '@/lib/seo';
import AccountSidebarLayout from '@/components/AccountSidebarLayout';

/**
 * Customer account area — no SEO value, must stay out of the index.
 *
 * `page.tsx` is a `'use client'` component, so `metadata` cannot be exported
 * from it; a server `layout.tsx` is the supported place to attach it. The
 * route is intentionally left crawlable (absent from robots.txt) so the crawler
 * can observe the `noindex`. See `lib/seo.ts`.
 *
 * This layout also covers the whole authenticated area, so any future nested
 * account route inherits `noindex` automatically.
 */
export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string }>;
}): Promise<Metadata> {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) return noindexMetadata('Gadgeto');
  const t = await getTranslations({ locale, namespace: 'account' });
  return noindexMetadata(t('title'));
}

export default async function AccountLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ locale: string }>;
}) {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) notFound();
  setRequestLocale(locale);

  return <AccountSidebarLayout>{children}</AccountSidebarLayout>;
}
