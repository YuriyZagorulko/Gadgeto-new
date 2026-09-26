/**
 * Structured homepage merchandising configuration.
 *
 * These are presentation labels mapped to existing, active categories. They do
 * not rename or restructure catalog data. Keeping the mapping here avoids a
 * page-builder/CMS while making future homepage curation a small code change.
 */

export type HomepageCategoryIcon =
  | 'computer'
  | 'mobile'
  | 'network'
  | 'security'
  | 'media'
  | 'power'
  | 'office'
  | 'grid';

export interface HomepageCategoryLink {
  categoryId: number;
  href: string;
  labelKey: string;
  icon: HomepageCategoryIcon;
}

export const HOMEPAGE_CATEGORY_NAV = [
  {
    categoryId: 4,
    href: '/catalog/комп-ютери',
    labelKey: 'navComputers',
    icon: 'computer',
  },
  {
    categoryId: 129,
    // No combined smartphone/tablet category exists. The active Telephony root
    // is the closest existing customer-facing destination and contains both.
    href: '/catalog/телефонія',
    labelKey: 'navMobiles',
    icon: 'mobile',
  },
  {
    categoryId: 83,
    href: '/catalog/мережеве-обладнання',
    labelKey: 'navNetwork',
    icon: 'network',
  },
  {
    categoryId: 782,
    href: '/catalog/камери-вдеоспостереження',
    labelKey: 'navSecurity',
    icon: 'security',
  },
  {
    categoryId: 233,
    href: '/catalog/audio-foto-video',
    labelKey: 'navMedia',
    icon: 'media',
  },
  {
    categoryId: 232,
    // UPS and portable power stations live in separate children. The active
    // power root is the only existing destination covering both groups.
    href: '/catalog/dzherela-zhyvlennya',
    labelKey: 'navPower',
    icon: 'power',
  },
  {
    categoryId: 105,
    href: '/catalog/офісна-техніка',
    labelKey: 'navOffice',
    icon: 'office',
  },
  {
    categoryId: 2,
    href: '/catalog/інше',
    labelKey: 'navOther',
    icon: 'grid',
  },
] as const;

export interface PopularCategoryLink extends Omit<HomepageCategoryLink, 'labelKey'> {
  labelKey:
    | 'popularComponents'
    | 'popularPeripherals'
    | 'popularSmartphones'
    | 'popularTablets'
    | 'popularRouters'
    | 'popularHeadphones'
    | 'popularPrinters'
    | 'popularChargers';
  slug: string;
  /**
   * Category artwork served from `public/images/categories/`. The card renders a
   * neutral surface when it is absent, so adding or swapping artwork never
   * requires a layout change.
   */
  image?: string;
}

export const POPULAR_CATEGORIES: readonly PopularCategoryLink[] = [
  { categoryId: 5, href: '/catalog/комплектуючі', slug: 'комплектуючі', labelKey: 'popularComponents', icon: 'computer', image: '/images/categories/category-real/components.jpg' },
  { categoryId: 40, href: '/catalog/периферія', slug: 'периферія', labelKey: 'popularPeripherals', icon: 'grid', image: '/images/categories/peripherals.svg' },
  { categoryId: 144, href: '/catalog/смартфони', slug: 'смартфони', labelKey: 'popularSmartphones', icon: 'mobile', image: '/images/categories/category-real/smartphones.jpg' },
  { categoryId: 142, href: '/catalog/планшети', slug: 'планшети', labelKey: 'popularTablets', icon: 'mobile', image: '/images/categories/category-real/tablets.jpg' },
  { categoryId: 94, href: '/catalog/маршрутизатори-роутери', slug: 'маршрутизатори-роутери', labelKey: 'popularRouters', icon: 'network', image: '/images/categories/routers.svg' },
  { categoryId: 810, href: '/catalog/навушники-та-гарнтури', slug: 'навушники-та-гарнтури', labelKey: 'popularHeadphones', icon: 'media', image: '/images/categories/category-real/headphones.jpg' },
  { categoryId: 110, href: '/catalog/бфп-та-принтери', slug: 'бфп-та-принтери', labelKey: 'popularPrinters', icon: 'office', image: '/images/categories/category-real/printers.jpg' },
  { categoryId: 135, href: '/catalog/зарядні-пристрої', slug: 'зарядні-пристрої', labelKey: 'popularChargers', icon: 'power', image: '/images/categories/chargers.svg' },
];

/**
 * Official brand logo assets for the homepage "Популярні бренди" rail.
 *
 * This mapping is intentionally frontend-only:
 * - `brands.logo` is empty for every brand in the current database, and the task
 *   forbids new tables / migrations / a logo CMS.
 * - Keys are brand SLUGS (stable, URL-safe) as stored in `brands.slug` by
 *   `GET /api/v1/home`, NOT display names.
 *
 * The popular-brands list itself is still derived automatically from active
 * product counts; this file only decorates whichever brands the API returns.
 * A brand without an entry (including any future brand) falls back to its name.
 *
 * Sources: official corporate/press assets and Wikimedia Commons copies of the
 * manufacturers' own published logos. No AI-generated artwork.
 *
 * 1stPlayer and Prologix are intentionally absent: no reachable official asset
 * was found (1stPlayer returns HTTP 403, and the top-ranked prologix.com is an
 * unrelated logistics company). Listing a path here would only produce a
 * guaranteed 404, so both brands render the name fallback like any other brand
 * without a logo.
 */
const BRAND_LOGOS: Record<string, string> = {
  asus: '/images/brands/asus.svg',
  hikvision: '/images/brands/hikvision.svg',
  dahua: '/images/brands/dahua.svg',
  samsung: '/images/brands/samsung.png',
  deepcool: '/images/brands/deepcool.svg',
  'id-cooling': '/images/brands/id-cooling.png',
  philips: '/images/brands/philips.svg',
  'tp-link': '/images/brands/tp-link.svg',
  msi: '/images/brands/msi.svg',
  ruijie: '/images/brands/ruijie.svg',
};

/** Local logo path for a brand slug, or `undefined` to use the text fallback. */
export function getBrandLogo(slug: string): string | undefined {
  return BRAND_LOGOS[slug.trim().toLowerCase()];
}

export const DEFAULT_HERO_SLIDES = [
  {
    id: -1,
    image: null,
    titleKey: 'slideComputersTitle',
    subtitleKey: 'slideComputersSubtitle',
    buttonTextKey: 'slideComputersCta',
    url: '/catalog/комп-ютери',
    sort_order: 0,
  },
  {
    id: -2,
    image: null,
    titleKey: 'slidePeripheralsTitle',
    subtitleKey: 'slidePeripheralsSubtitle',
    buttonTextKey: 'slidePeripheralsCta',
    url: '/catalog/периферія',
    sort_order: 1,
  },
  {
    id: -3,
    image: null,
    titleKey: 'slideMobilesTitle',
    subtitleKey: 'slideMobilesSubtitle',
    buttonTextKey: 'slideMobilesCta',
    url: '/catalog/телефонія',
    sort_order: 2,
  },
  {
    id: -4,
    image: null,
    titleKey: 'slideNetworkTitle',
    subtitleKey: 'slideNetworkSubtitle',
    buttonTextKey: 'slideNetworkCta',
    url: '/catalog/мережеве-обладнання',
    sort_order: 3,
  },
  {
    id: -5,
    image: null,
    titleKey: 'slidePowerTitle',
    subtitleKey: 'slidePowerSubtitle',
    buttonTextKey: 'slidePowerCta',
    url: '/catalog/dzherela-zhyvlennya',
    sort_order: 4,
  },
] as const;
