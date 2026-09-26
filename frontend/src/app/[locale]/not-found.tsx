import type { Metadata } from 'next';
import { getTranslations } from 'next-intl/server';
import { hasLocale, useTranslations } from 'next-intl';
import { Link } from '@/i18n/navigation';
import { routing } from '@/i18n/routing';
import { noindexMetadata } from '@/lib/seo';

/**
 * Metadata for the 404 screen.
 *
 * This is a server component, so `metadata` can be exported directly (unlike
 * the client-side service routes, which need a `layout.tsx` for this).
 *
 * Next.js already marks 404 responses `noindex`, so indexing is not the reason
 * for this change: without an explicit title the page inherits
 * `metadata.title.default` from `[locale]/layout.tsx` — the homepage's
 * marketing title. A screen that says "Сторінку не знайдено" must not announce
 * itself to someone following a mistyped or shared link as
 * "Gadgeto — магазин комп'ютерної техніки та електроніки".
 *
 * The title reuses the same translation key as the H1 rendered below, so no new
 * user-facing copy is introduced and nothing is invented for search engines.
 */
export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string }>;
}): Promise<Metadata> {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) return noindexMetadata('Gadgeto');
  const t = await getTranslations({ locale, namespace: 'errors' });
  return noindexMetadata(t('notFoundTitle'));
}

export default function NotFound() {
  // Sync access: the request locale is set by [locale]/layout.tsx.
  const t = useTranslations('errors');

  return (
    <div className="max-w-lg mx-auto px-4 py-24 text-center">
      <div className="text-6xl mb-4">🔍</div>
      <h1 className="text-2xl font-bold mb-2">{t('notFoundTitle')}</h1>
      <p className="text-gray-500 mb-8">{t('notFoundDescription')}</p>
      <Link href="/" className="btn-primary inline-block">{t('backToHome')}</Link>
    </div>
  );
}
