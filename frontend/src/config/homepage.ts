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
  /** Optional future category artwork; absent today, so neutral art is rendered. */
  image?: string;
}

export const POPULAR_CATEGORIES: readonly PopularCategoryLink[] = [
  { categoryId: 5, href: '/catalog/комплектуючі', slug: 'комплектуючі', labelKey: 'popularComponents', icon: 'computer' },
  { categoryId: 40, href: '/catalog/периферія', slug: 'периферія', labelKey: 'popularPeripherals', icon: 'grid' },
  { categoryId: 144, href: '/catalog/смартфони', slug: 'смартфони', labelKey: 'popularSmartphones', icon: 'mobile' },
  { categoryId: 142, href: '/catalog/планшети', slug: 'планшети', labelKey: 'popularTablets', icon: 'mobile' },
  { categoryId: 94, href: '/catalog/маршрутизатори-роутери', slug: 'маршрутизатори-роутери', labelKey: 'popularRouters', icon: 'network' },
  { categoryId: 810, href: '/catalog/навушники-та-гарнтури', slug: 'навушники-та-гарнтури', labelKey: 'popularHeadphones', icon: 'media' },
  { categoryId: 110, href: '/catalog/бфп-та-принтери', slug: 'бфп-та-принтери', labelKey: 'popularPrinters', icon: 'office' },
  { categoryId: 135, href: '/catalog/зарядні-пристрої', slug: 'зарядні-пристрої', labelKey: 'popularChargers', icon: 'power' },
];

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
