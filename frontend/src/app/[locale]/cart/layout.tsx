import type { Metadata } from 'next';
import { getTranslations, setRequestLocale } from 'next-intl/server';
import { hasLocale } from 'next-intl';
import { notFound } from 'next/navigation';
import { routing } from '@/i18n/routing';
import { noindexMetadata } from '@/lib/seo';

/**
 * Cart is a utility route, not a landing page.
 *
 * `page.tsx` is a `'use client'` component (it only performs a client-side
 * `router.replace('/catalog')`), and a client component cannot export
 * `metadata`. The route therefore carries its SEO directives here, in a server
 * `layout.tsx`, which is the supported App Router mechanism for attaching
 * metadata to a client route.
 *
 * The route stays crawlable on purpose so the crawler can read the `noindex`
 * below; it is intentionally absent from robots.txt. See `lib/seo.ts`.
 */
export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string }>;
}): Promise<Metadata> {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) return noindexMetadata('Gadgeto');
  const t = await getTranslations({ locale, namespace: 'cart' });
  return noindexMetadata(t('title'));
}

export default async function CartLayout({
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
