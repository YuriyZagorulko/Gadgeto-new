import type { Metadata } from 'next';
import { getTranslations, setRequestLocale } from 'next-intl/server';
import { hasLocale } from 'next-intl';
import { notFound } from 'next/navigation';
import { routing } from '@/i18n/routing';
import { noindexMetadata } from '@/lib/seo';

/**
 * Order confirmation ("thank you") route.
 *
 * This is a per-order, session-dependent page: its content is derived from
 * `localStorage.last_order` on the client, so it is empty for a crawler and
 * duplicates no useful content. It is the one utility route that was neither
 * `noindex`ed nor robots-blocked before this change, i.e. fully indexable.
 *
 * The parent `checkout/layout.tsx` already provides `noindex`; this layout
 * refines the inherited title to the confirmation label so the page is not
 * presented as "Оформлення замовлення" (the checkout form). `page.tsx` is a
 * `'use client'` component, so metadata must be attached here.
 */
export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string }>;
}): Promise<Metadata> {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) return noindexMetadata('Gadgeto');
  const t = await getTranslations({ locale, namespace: 'checkoutSuccess' });
  return noindexMetadata(t('title'));
}

export default async function CheckoutSuccessLayout({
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
