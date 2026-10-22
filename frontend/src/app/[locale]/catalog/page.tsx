import { getTranslations, setRequestLocale } from 'next-intl/server';
import { hasLocale } from 'next-intl';
import { notFound } from 'next/navigation';
import { Link } from '@/i18n/navigation';
import { routing } from '@/i18n/routing';
import {
  absoluteSiteUrl,
  breadcrumbListJsonLd,
  ogImageUrl,
  OG_IMAGE_DIMENSIONS,
  SITE_NAME,
} from '@/lib/seo';
import { filterCatalogRootCategories } from '@/config/catalog';

// Server-only backend origin (Docker DNS in production). Prefer the internal
// URL; the public NEXT_PUBLIC_API_URL must not be used for server fetches.
const API_BASE = (
  process.env.BACKEND_INTERNAL_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  'http://backend:8000'
).replace(/\/+$/, '');

async function getCategories() {
  try {
    const res = await fetch(new URL('/api/v1/categories', API_BASE).toString(), { cache: 'no-store' });
    if (!res.ok) return { items: [] };
    return res.json();
  } catch { return { items: [] }; }
}

export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string }>;
}) {
  const { locale } = await params;
  const t = await getTranslations({
    locale: hasLocale(routing.locales, locale) ? locale : routing.defaultLocale,
    namespace: 'catalog',
  });

  // The catalogue root has no admin-managed copy of its own, so the description
  // is built from live catalogue context (the number of top-level categories).
  // Embedding the count keeps it distinct from every leaf category description
  // instead of repeating one generic sentence site-wide. `count` is a NUMBER so
  // the ICU plural in the message can select the right Ukrainian form.
  const { items: cats } = await getCategories();
  const roots = filterCatalogRootCategories(cats || []);
  const title = t('metaTitle');

  return {
    title,
    description: t('metaDescriptionRoot', { count: roots.length }),
    alternates: {
      canonical: '/catalog',
      languages: { uk: '/catalog', 'x-default': '/catalog' },
    },
    openGraph: {
      type: 'website',
      title,
      url: absoluteSiteUrl('/catalog'),
      siteName: SITE_NAME,
      // No catalogue artwork exists, so this is the site fallback declared in
      // the locale layout.
      images: [{ url: ogImageUrl(), ...OG_IMAGE_DIMENSIONS }],
    },
    twitter: {
      card: 'summary_large_image',
      title,
      images: [ogImageUrl()],
    },
  };
}

export default async function CatalogRoot({ params }: { params: Promise<{ locale: string }> }) {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) notFound();
  setRequestLocale(locale);

  const t = await getTranslations('catalog');
  const tProducts = await getTranslations('products');
  const { items: cats } = await getCategories();
  const roots = filterCatalogRootCategories(cats || []);

  // Mirrors the catalogue-root breadcrumb row rendered below the H1. The page
  // lists no products, so only a BreadcrumbList is emitted — never an ItemList.
  const catalogBreadcrumbs = breadcrumbListJsonLd([
    { name: t('homeBreadcrumb'), path: '/' },
    { name: t('title'), path: '/catalog' },
  ]);

  return (
    <>
      {catalogBreadcrumbs ? (
        <script
          type="application/ld+json"
          dangerouslySetInnerHTML={{ __html: JSON.stringify(catalogBreadcrumbs) }}
        />
      ) : null}
      <div className="max-w-7xl mx-auto px-4 py-8">
      <nav aria-label={t('title')} className="text-sm text-gray-500 mb-4">
        <ol className="flex items-center">
          <li><Link href="/" className="hover:text-blue-600">{t('homeBreadcrumb')}</Link></li>
          <li aria-hidden="true"><span className="mx-1">›</span></li>
          <li><span className="text-gray-800" aria-current="page">{t('title')}</span></li>
        </ol>
      </nav>
      <h1 className="text-3xl font-bold mb-8">{t('title')}</h1>
      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-4">
        {(roots || []).map((cat: any) => (
          <Link key={cat.slug} href={`/catalog/${cat.slug}`} className="card flex flex-col p-4 text-center hover:border-blue-300 group sm:p-5">
            {cat.image ? (
              <div className="mb-3 aspect-[4/3] w-full overflow-hidden rounded-lg bg-gray-50">
                <img
                  src={cat.image}
                  alt=""
                  className="h-full w-full object-contain p-2 transition duration-300 group-hover:scale-[1.03]"
                  loading="lazy"
                />
              </div>
            ) : (
              <div className="mb-3 flex aspect-[4/3] w-full items-center justify-center rounded-lg border border-dashed border-gray-300 text-xs text-gray-400">
                {tProducts('noImage')}
              </div>
            )}
            <div className="font-semibold text-base leading-snug sm:text-lg">{cat.name}</div>
            <div className="text-sm text-gray-500 mt-1">
              {tProducts('productsCount', { count: cat.in_stock_product_count ?? 0 })}
            </div>
            {cat.children?.length > 0 && <div className="text-xs text-gray-400 mt-1">{tProducts('subcategoriesCount', { count: cat.children.length })}</div>}
          </Link>
        ))}
      </div>
      </div>
    </>
  );
}
