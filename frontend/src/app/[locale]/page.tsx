import type { Metadata } from 'next';
import { getTranslations, setRequestLocale } from 'next-intl/server';
import { hasLocale } from 'next-intl';
import { notFound } from 'next/navigation';
import { routing } from '@/i18n/routing';
import { API_BASE, SITE_URL } from '@/lib/site';
import {
  absoluteSiteUrl,
  ogImageUrl,
  OG_IMAGE_DIMENSIONS,
  SITE_NAME,
} from '@/lib/seo';
import {
  DEFAULT_HERO_SLIDES,
  HOMEPAGE_CATEGORY_NAV,
  POPULAR_CATEGORIES,
} from '@/config/homepage';
import HomepageSlider, { type HomepageSlide } from '@/components/HomepageSlider';
import HomepageCategorySidebar from '@/components/HomepageCategorySidebar';
import HomepageCategoryCards from '@/components/HomepageCategoryCards';
import HomepageProductSection, { type HomepageProduct } from '@/components/HomepageProductSection';
import HomepagePopularBrands, { type HomepageBrand } from '@/components/HomepagePopularBrands';
import HomepageBenefits from '@/components/HomepageBenefits';
import HomepageViewedProducts from '@/components/HomepageViewedProducts';

// Homepage content is live: admin slides/recommendations and catalog sections
// must not be frozen into a build-time HTML snapshot.
export const dynamic = 'force-dynamic';

interface HomepageData {
  slides: HomepageSlide[];
  recommended: HomepageProduct[];
  new_arrivals: HomepageProduct[];
  special_offers: HomepageProduct[];
  popular_brands: HomepageBrand[];
}

const EMPTY_HOMEPAGE: HomepageData = {
  slides: [],
  recommended: [],
  new_arrivals: [],
  special_offers: [],
  popular_brands: [],
};

const HOMEPAGE_API_TIMEOUT_MS = 5000;

async function getHomepageData(): Promise<HomepageData> {
  try {
    const response = await fetch(new URL('/api/v1/home', API_BASE).toString(), {
      cache: 'no-store',
      signal: AbortSignal.timeout(HOMEPAGE_API_TIMEOUT_MS),
    });
    if (!response.ok) return EMPTY_HOMEPAGE;
    const data = await response.json();
    return {
      slides: Array.isArray(data.slides) ? data.slides : [],
      recommended: Array.isArray(data.recommended) ? data.recommended : [],
      new_arrivals: Array.isArray(data.new_arrivals) ? data.new_arrivals : [],
      special_offers: Array.isArray(data.special_offers) ? data.special_offers : [],
      popular_brands: Array.isArray(data.popular_brands) ? data.popular_brands : [],
    };
  } catch {
    return EMPTY_HOMEPAGE;
  }
}

function SectionHeading({ id, title, description }: { id: string; title: string; description?: string }) {
  return (
    <div className="mb-5 flex flex-col justify-between gap-2 sm:flex-row sm:items-end">
      <div>
        <h2 id={id} className="text-2xl font-bold tracking-tight text-gray-900 sm:text-3xl">{title}</h2>
        {description ? <p className="mt-2 text-sm text-slate-500">{description}</p> : null}
      </div>
    </div>
  );
}

export async function generateMetadata({ params }: { params: Promise<{ locale: string }> }): Promise<Metadata> {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) return {};
  const t = await getTranslations({ locale, namespace: 'metadata' });
  const canonical = '/';
  const title = t('title');
  const description = t('description');

  // The first active hero slide is the page's most representative image, so it
  // is the natural og:image. Read from the same live endpoint the page renders
  // (no new image is generated and none is hardcoded); `ogImageUrl()` falls
  // back to the site image when the API is unreachable or no slide has artwork.
  const { slides } = await getHomepageData();
  const heroImage = ogImageUrl(
    slides
      .slice()
      .sort((a, b) => (a.sort_order ?? 0) - (b.sort_order ?? 0))
      .map((slide) => slide.image)
      .find((image) => typeof image === 'string' && image.trim() !== ''),
  );

  return {
    alternates: {
      canonical,
      languages: { uk: canonical, 'x-default': canonical },
    },
    openGraph: {
      type: 'website',
      locale: 'uk_UA',
      siteName: SITE_NAME,
      title,
      description,
      url: absoluteSiteUrl(canonical),
      images: [{ url: heroImage, ...OG_IMAGE_DIMENSIONS }],
    },
    twitter: {
      card: 'summary_large_image',
      title,
      description,
      images: [heroImage],
    },
  };
}

export default async function HomePage({ params }: { params: Promise<{ locale: string }> }) {
  const { locale } = await params;
  if (!hasLocale(routing.locales, locale)) notFound();
  setRequestLocale(locale);

  const t = await getTranslations('home');
  const data = await getHomepageData();

  const categoryItems = HOMEPAGE_CATEGORY_NAV.map((item) => ({
    href: item.href,
    label: t(item.labelKey),
    icon: item.icon,
  }));
  const popularCategoryItems = POPULAR_CATEGORIES.map((item) => ({
    categoryId: item.categoryId,
    href: item.href,
    label: t(item.labelKey),
    icon: item.icon,
    image: item.image,
  }));
  const placeholderSlides: HomepageSlide[] = DEFAULT_HERO_SLIDES.map((slide) => ({
    id: slide.id,
    image: slide.image,
    title: t(slide.titleKey),
    subtitle: t(slide.subtitleKey),
    button_text: t(slide.buttonTextKey),
    url: slide.url,
    sort_order: slide.sort_order,
  }));
  const heroSlides = data.slides.length > 0 ? data.slides : placeholderSlides;
  const viewedCandidates = Array.from(
    new Map(
      [...data.recommended, ...data.new_arrivals, ...data.special_offers]
        .map((product) => [product.id, product]),
    ).values(),
  );

  const structuredData = {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'Organization',
        '@id': `${SITE_URL}/#organization`,
        name: 'Gadgeto',
        url: `${SITE_URL}/`,
      },
      {
        '@type': 'WebSite',
        '@id': `${SITE_URL}/#website`,
        url: `${SITE_URL}/`,
        name: 'Gadgeto',
        inLanguage: 'uk-UA',
        publisher: { '@id': `${SITE_URL}/#organization` },
      },
    ],
  };

  return (
    <>
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: JSON.stringify(structuredData) }}
      />

      <section className="mx-auto max-w-7xl px-4 pt-6" aria-labelledby="homepage-title">
        <div className="mb-4 flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
          <h1 id="homepage-title" className="text-xl font-bold tracking-tight text-gray-900 sm:text-2xl">
            {t('heroTitle')}
          </h1>
          <p className="text-sm text-gray-500">{t('heroSubtitle')}</p>
        </div>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[256px_minmax(0,1fr)]">
          <HomepageCategorySidebar
            items={categoryItems}
            categoriesTitle={t('categoriesTitle')}
            allCategoriesLabel={t('allCategories')}
            mobileLabel={t('mobileCategoriesLabel')}
          />
          <div className="order-1 min-w-0 lg:order-none lg:col-start-2 lg:row-start-1">
            <HomepageSlider slides={heroSlides} />
          </div>
        </div>
      </section>

      <div className="mx-auto max-w-7xl space-y-8 px-4 py-8 sm:space-y-10 sm:py-10">
        <section aria-labelledby="popular-categories-title">
          <SectionHeading id="popular-categories-title" title={t('popularCategoriesTitle')} />
          <HomepageCategoryCards items={popularCategoryItems} />
        </section>

        <HomepageProductSection title={t('latestProductsTitle')} products={data.new_arrivals} />
        <HomepageProductSection
          title={t('specialOffersTitle')}
          eyebrow={t('dealsEyebrow')}
          products={data.special_offers}
          tone="accent"
        />
        <HomepageProductSection title={t('recommendedTitle')} products={data.recommended} />

        <HomepageViewedProducts products={viewedCandidates} />

        {data.popular_brands.length > 0 ? (
          <section aria-labelledby="popular-brands-title">
            <SectionHeading id="popular-brands-title" title={t('brandsTitle')} />
            <HomepagePopularBrands brands={data.popular_brands} />
          </section>
        ) : null}

        <section className="rounded-2xl border border-gray-200 bg-white px-5 py-8 shadow-sm sm:px-8 lg:px-10 lg:py-10" aria-labelledby="benefits-title">
          <div className="mb-6 max-w-2xl">
            <span className="text-xs font-bold uppercase tracking-[0.18em] text-blue-600">Gadgeto</span>
            <h2 id="benefits-title" className="mt-2 text-2xl font-bold tracking-tight text-gray-900 sm:text-3xl">
              {t('benefitsTitle')}
            </h2>
          </div>
          <HomepageBenefits
            benefits={[
              { title: t('benefitWarrantyTitle'), text: t('benefitWarrantyText'), icon: 'shield' },
              { title: t('benefitDeliveryTitle'), text: t('benefitDeliveryText'), icon: 'truck' },
              { title: t('benefitPaymentTitle'), text: t('benefitPaymentText'), icon: 'payment' },
              { title: t('benefitSupportTitle'), text: t('benefitSupportText'), icon: 'support' },
            ]}
          />
        </section>
      </div>
    </>
  );
}
