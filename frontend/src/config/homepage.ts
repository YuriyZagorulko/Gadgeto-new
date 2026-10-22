/**
 * Structured homepage merchandising configuration.
 *
 * These are presentation labels mapped to existing, active categories. They do
 * not rename or restructure catalog data. Keeping the mapping here avoids a
 * page-builder/CMS while making future homepage curation a small code change.
 */

/**
 * Builds a storefront category URL.
 *
 * `slug` is the single source of truth for these links. The slugs below are
 * kept in sync with `categories.slug` by the Phase 2 slug migration
 * (`scripts/migration/migrate_category_slugs.py`); the `categoryId` on each
 * entry is the stable cross-check. Keep the two consistent when a category is
 * added or renamed — `tests/homepageCategoryLinks.test.cjs` fails if the two
 * disagree, so a stale entry cannot silently ship.
 */
export function categoryPath(slug: string): string {
  return `/catalog/${slug}`;
}

/**
 * Adds a derived `href` to a literal category list, preserving the literal
 * types of every other field.
 *
 * A plain `.map(...)` assigned to a typed array widens `labelKey`/`icon` to
 * `string`, which breaks `next-intl`'s typed `t()` calls and the
 * `HomepageCategoryIcon` union in consumers. Keeping the generic parameter on
 * the *input* preserves the inferred tuple type.
 */
function withHref<T extends { slug: string }>(entries: readonly T[]) {
  return entries.map((entry) => ({ ...entry, href: categoryPath(entry.slug) }));
}

/** Same as {@link withHref} but for the hero-slide payload, which uses `url`. */
function withUrl<T extends { slug: string }>(entries: readonly T[]) {
  return entries.map((entry) => ({ ...entry, url: categoryPath(entry.slug) }));
}


export type HomepageCategoryIcon =
  | 'computer'
  | 'mobile'
  | 'network'
  | 'security'
  | 'media'
  | 'power'
  | 'office'
  | 'grid'
  | 'toys';

export interface HomepageCategoryLink {
  categoryId: number;
  href: string;
  labelKey: string;
  icon: HomepageCategoryIcon;
}

const HOMEPAGE_CATEGORY_NAV_ENTRIES = [
  {
    categoryId: 4,
    slug: 'kompyutery',
    labelKey: 'navComputers',
    icon: 'computer',
  },
  {
    categoryId: 129,
    // No combined smartphone/tablet category exists. The active Telephony root
    // is the closest existing customer-facing destination and contains both.
    slug: 'telefoniya',
    labelKey: 'navMobiles',
    icon: 'mobile',
  },
  {
    categoryId: 83,
    slug: 'merezheve-obladnannya',
    labelKey: 'navNetwork',
    icon: 'network',
  },
  {
    categoryId: 782,
    slug: 'kamery-videosposterezhennya',
    labelKey: 'navSecurity',
    icon: 'security',
  },
  {
    categoryId: 233,
    slug: 'audio-foto-video',
    labelKey: 'navMedia',
    icon: 'media',
  },
  {
    categoryId: 232,
    // UPS and portable power stations live in separate children. The active
    // power root is the only existing destination covering both groups.
    slug: 'dzherela-zhyvlennya',
    labelKey: 'navPower',
    icon: 'power',
  },
  {
    categoryId: 105,
    slug: 'ofisna-tekhnika',
    labelKey: 'navOffice',
    icon: 'office',
  },
  {
    categoryId: 238,
    slug: 'tovari-dlya-ditey',
    labelKey: 'navToys',
    icon: 'toys',
  },
  {
    categoryId: 2,
    slug: 'inshe',
    labelKey: 'navOther',
    icon: 'grid',
  },
] as const;

export const HOMEPAGE_CATEGORY_NAV = withHref(HOMEPAGE_CATEGORY_NAV_ENTRIES);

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

const POPULAR_CATEGORY_ENTRIES = [
    { categoryId: 5, slug: 'komplektuyuchi', labelKey: 'popularComponents', icon: 'computer', image: '/images/categories/category-real/components.jpg' },
    { categoryId: 40, slug: 'peryferiya', labelKey: 'popularPeripherals', icon: 'grid', image: '/images/categories/peripherals.svg' },
    { categoryId: 144, slug: 'smartfony', labelKey: 'popularSmartphones', icon: 'mobile', image: '/images/categories/category-real/smartphones.jpg' },
    { categoryId: 142, slug: 'planshety', labelKey: 'popularTablets', icon: 'mobile', image: '/images/categories/category-real/tablets.jpg' },
    { categoryId: 94, slug: 'marshrutyzatory-routery', labelKey: 'popularRouters', icon: 'network', image: '/images/categories/routers.svg' },
    { categoryId: 810, slug: 'navushnyky-ta-harnitury', labelKey: 'popularHeadphones', icon: 'media', image: '/images/categories/category-real/headphones.jpg' },
    { categoryId: 110, slug: 'bfp-ta-pryntery', labelKey: 'popularPrinters', icon: 'office', image: '/images/categories/category-real/printers.jpg' },
    { categoryId: 135, slug: 'zaryadni-prystroyi', labelKey: 'popularChargers', icon: 'power', image: '/images/categories/chargers.svg' },
] as const;

export const POPULAR_CATEGORIES: readonly PopularCategoryLink[] =
  withHref(POPULAR_CATEGORY_ENTRIES);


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

const DEFAULT_HERO_SLIDE_ENTRIES = [
  {
    id: -1,
    image: null,
    titleKey: 'slideComputersTitle',
    subtitleKey: 'slideComputersSubtitle',
    buttonTextKey: 'slideComputersCta',
    slug: 'kompyutery',
    sort_order: 0,
  },
  {
    id: -2,
    image: null,
    titleKey: 'slidePeripheralsTitle',
    subtitleKey: 'slidePeripheralsSubtitle',
    buttonTextKey: 'slidePeripheralsCta',
    slug: 'peryferiya',
    sort_order: 1,
  },
  {
    id: -3,
    image: null,
    titleKey: 'slideMobilesTitle',
    subtitleKey: 'slideMobilesSubtitle',
    buttonTextKey: 'slideMobilesCta',
    slug: 'telefoniya',
    sort_order: 2,
  },
  {
    id: -4,
    image: null,
    titleKey: 'slideNetworkTitle',
    subtitleKey: 'slideNetworkSubtitle',
    buttonTextKey: 'slideNetworkCta',
    slug: 'merezheve-obladnannya',
    sort_order: 3,
  },
  {
    id: -5,
    image: null,
    titleKey: 'slidePowerTitle',
    subtitleKey: 'slidePowerSubtitle',
    buttonTextKey: 'slidePowerCta',
    slug: 'dzherela-zhyvlennya',
    sort_order: 4,
  },
  {
    id: -6,
    image: '/images/slides/toys.svg',
    titleKey: 'slideToysTitle',
    subtitleKey: 'slideToysSubtitle',
    buttonTextKey: 'slideToysCta',
    slug: 'tovari-dlya-ditey',
    sort_order: 5,
  },
] as const;

export const DEFAULT_HERO_SLIDES = withUrl(DEFAULT_HERO_SLIDE_ENTRIES);
