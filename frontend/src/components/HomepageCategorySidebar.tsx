import { Link } from '@/i18n/navigation';
import type { HomepageCategoryIcon } from '@/config/homepage';
import CategoryIcon from '@/components/HomepageCategoryIcon';

export interface HomepageCategoryNavItem {
  href: string;
  label: string;
  icon: HomepageCategoryIcon;
}

export default function HomepageCategorySidebar({
  items,
  categoriesTitle,
  allCategoriesLabel,
  mobileLabel,
}: {
  items: HomepageCategoryNavItem[];
  categoriesTitle: string;
  allCategoriesLabel: string;
  mobileLabel: string;
}) {
  if (items.length === 0) return null;

  return (
    <>
      <aside className="hidden self-stretch overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-sm lg:flex lg:max-h-[420px] lg:flex-col">
        <div className="border-b border-gray-100 px-4 py-2.5">
          <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-gray-500">{categoriesTitle}</h2>
        </div>
        <nav aria-label={categoriesTitle} className="min-h-0 flex-1 overflow-y-auto p-1">
          <ul className="space-y-0.5">
            {items.map((item) => (
              <li key={item.href}>
                <Link
                  href={item.href}
                  className="group flex items-center gap-2 rounded-xl px-2.5 py-1 text-[13px] font-medium leading-4 text-gray-700 transition hover:bg-blue-600 hover:text-white focus:outline-none focus:ring-2 focus:ring-blue-500"
                >
                  <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-gray-100 text-gray-600 transition group-hover:bg-white/20 group-hover:text-white">
                    <CategoryIcon name={item.icon} className="h-3.5 w-3.5" />
                  </span>
                  <span>{item.label}</span>
                </Link>
              </li>
            ))}
          </ul>
        </nav>
        <div className="border-t border-gray-100 p-2">
          <Link
            href="/catalog"
            className="flex items-center justify-between rounded-xl bg-blue-50 px-2.5 py-2 text-xs font-semibold text-blue-700 transition hover:bg-blue-100 focus:outline-none focus:ring-2 focus:ring-blue-500"
          >
            {allCategoriesLabel}
            <span aria-hidden="true">→</span>
          </Link>
        </div>
      </aside>

      {/* Mobile/tablet pill row: the same 8 categories as the desktop sidebar.
          The label size matches the sidebar (13px) so the menu reads identically
          on every breakpoint; the row keeps its own horizontal scroll. */}
      <nav aria-label={mobileLabel} className="-mx-4 order-2 overflow-x-auto px-4 pb-1 lg:hidden">
        <ul className="flex min-w-max gap-2">
          {items.map((item) => (
            <li key={item.href}>
              <Link
                href={item.href}
                className="flex items-center gap-2 rounded-full border border-gray-200 bg-white px-3 py-2 text-[13px] font-semibold text-gray-700 shadow-sm transition hover:border-blue-200 hover:text-blue-700 focus:outline-none focus:ring-2 focus:ring-blue-500"
              >
                <CategoryIcon name={item.icon} className="h-3.5 w-3.5 text-blue-600" />
                {item.label}
              </Link>
            </li>
          ))}
          <li>
            <Link
              href="/catalog"
              className="flex items-center rounded-full bg-blue-700 px-3 py-2 text-xs font-semibold text-white focus:outline-none focus:ring-2 focus:ring-blue-500"
            >
              {allCategoriesLabel} →
            </Link>
          </li>
        </ul>
      </nav>
    </>
  );
}
