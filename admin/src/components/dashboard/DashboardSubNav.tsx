'use client';

/**
 * Sub-navigation for the «Панель керування» section.
 *
 * «Панель керування» is a parent section with two children:
 *   Інформація  -> /dashboard/info      (the original dashboard)
 *   Статистика  -> /dashboard/analytics (sales analytics)
 *
 * The sidebar group in AppShell already marks the parent active, but a user
 * landing on a child page still needs an obvious in-page switch. This renders
 * the same active styling the sidebar uses, so the two agree.
 *
 * Deliberately not a new navigation system: it is a plain list of Links built
 * from the same constants, with no state of its own — `usePathname()` decides
 * the active item, so a browser refresh keeps the highlight correct.
 */

import Link from 'next/link';
import { usePathname } from 'next/navigation';

export const DASHBOARD_SUBNAV = [
  { href: '/dashboard/info', label: 'Інформація' },
  { href: '/dashboard/analytics', label: 'Статистика' },
] as const;

export function DashboardSubNav() {
  const pathname = usePathname();
  return (
    <nav
      className="mb-5 border-b border-gray-200"
      aria-label="Розділи панелі керування"
    >
      <ul className="flex gap-1 -mb-px">
        {DASHBOARD_SUBNAV.map((item) => {
          // Exact match: /dashboard/info must not highlight /dashboard/analytics.
          const active = pathname === item.href;
          return (
            <li key={item.href}>
              <Link
                href={item.href}
                aria-current={active ? 'page' : undefined}
                className={`inline-block px-4 py-2.5 text-sm font-medium border-b-2 transition-colors ${
                  active
                    ? 'border-blue-600 text-blue-700'
                    : 'border-transparent text-gray-500 hover:text-gray-800 hover:border-gray-300'
                }`}
              >
                {item.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
