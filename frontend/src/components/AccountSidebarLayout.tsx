'use client';

import { useEffect, useState, useCallback } from 'react';
import { useTranslations, useLocale } from 'next-intl';
import { usePathname, useRouter, Link } from '@/i18n/navigation';

interface AccountSidebarLayoutProps {
  children: React.ReactNode;
}

interface NavItem {
  key: string;
  href: string;
  label: string;
  icon: React.ReactNode;
}

const NAV_ITEMS: NavItem[] = [
  {
    key: 'myAccount',
    href: '/account',
    label: 'myAccount',
    icon: (
      <svg xmlns="http://www.w3.org/2000/svg" className="h-5 w-5" viewBox="0 0 20 20" fill="currentColor">
        <path d="M9 9a3 3 0 11-6 0 3 3 0 016 0zM17 7a3 3 0 11-6 0 3 3 0 016 0z" />
        <path fillRule="evenodd" d="M13 5a3 3 0 00-3 3v2c0 1.105.895 2 2 2s2-.895 2-2V8a3 3 0 00-3-3zm-1 12a2 2 0 11-4 0 2 2 0 014 0zM5 5a2 2 0 114 0 2 2 0 01-4 0zm9-2a1 1 0 11-2 0 1 1 0 012 0zm-2 14a2 2 0 11-4 0 2 2 0 014 0z" clipRule="evenodd" />
      </svg>
    ),
  },
  {
    key: 'myOrders',
    href: '/account/orders',
    label: 'myOrders',
    icon: (
      <svg xmlns="http://www.w3.org/2000/svg" className="h-5 w-5" viewBox="0 0 20 20" fill="currentColor">
        <path fillRule="evenodd" d="M5 4a1 1 0 011-1h4a1 1 0 011 1v2a1 1 0 01-1 1H6a1 1 0 01-1-1V4zm0 2a1 1 0 00-1 1v3a1 1 0 001 1h12a1 1 0 001-1V6a1 1 0 00-1-1H5zm0 7a1 1 0 001-1v-3a1 1 0 112 0v3a1 1 0 00-1 1H5zm10-1a1 1 0 100 2h3a1 1 0 100-2H15z" clipRule="evenodd" />
      </svg>
    ),
  },
  {
    key: 'settings',
    href: '/account/settings',
    label: 'settings',
    icon: (
      <svg xmlns="http://www.w3.org/2000/svg" className="h-5 w-5" viewBox="0 0 20 20" fill="currentColor">
        <path fillRule="evenodd" d="M9.293 1.293a1 1 0 011.414 0l2 2a1 1 0 011.414 0l4 4a1 1 0 011.414 0l.414.414A1 1 0 0118 9.586V11a1 1 0 01-1 1h-1.414a1 1 0 01-.707-.293l-2-2a1 1 0 01-1.414-1.414L13 8.586V7a1 1 0 011-1h1a1 1 0 011 1v1.414a1 1 0 01.293.707l.414.414a1 1 0 010 1.414l-4 4a1 1 0 01-1.414 0l-.414.414A1 1 0 0110 16.586V18a1 1 0 01-1 1H9a1 1 0 01-1-1v-1.414a1 1 0 01-.293-.707L5.414 13a1 1 0 010-1.414l.414-.414A1 1 0 016 11.586V10a1 1 0 011-1H7a1 1 0 011-1V7a1 1 0 011 1v1.586l.293.293a1 1 0 011.414 1.414l2 2a1 1 0 011.414 0l2-2a1 1 0 011.414-1.414L13 5.414V4a1 1 0 011-1h1a1 1 0 011 1v1.586a1 1 0 01.293.707l.414.414a1 1 0 010 1.414l-4 4a1 1 0 01-1.414 0l-.414-.414A1 1 0 019 9.586V8a1 1 0 011-1h1a1 1 0 011 1v1.586a1 1 0 01-.293.707l.414.414a1 1 0 010 1.414l-4 4a1 1 0 01-1.414 0l-.414-.414A1 1 0 019 9.586V8a1 1 0 011-1h1a1 1 0 011 1z" clipRule="evenodd" />
      </svg>
    ),
  },
];

export default function AccountSidebarLayout({ children }: AccountSidebarLayoutProps) {
  const t = useTranslations('sidebar');
  const locale = useLocale();
  const pathname = usePathname();
  const router = useRouter();
  const [mobileOpen, setMobileOpen] = useState(false);

  const isActive = useCallback(
    (href: string) => {
      const base = `/${locale}`;
      if (href === '/account') {
        return pathname === base + '/account';
      }
      return pathname === base + href || pathname.startsWith(base + href + '/');
    },
    [pathname, locale],
  );

  const handleLogout = useCallback(() => {
    const token = typeof window !== 'undefined' ? localStorage.getItem('auth_token') : null;
    if (token) {
      fetch('/api/auth/logout', {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
      }).catch(() => {});
    }
    if (typeof window !== 'undefined') localStorage.removeItem('auth_token');
    router.push('/');
  }, [router]);

  useEffect(() => {
    setMobileOpen(false);
  }, [pathname]);

  return (
    <div className="flex min-h-screen bg-gray-50">
      {/* Desktop sidebar */}
      <aside className="hidden w-64 bg-white border-r border-gray-200 flex flex-col lg:block">
        <div className="p-5 border-b border-gray-200">
          <Link
            href="/"
            className="flex items-center gap-2 text-xl font-bold text-gray-800"
          >
            <span className="text-blue-600">G</span>adgeto
          </Link>
        </div>
        <nav className="flex-1 px-3 space-y-0.5">
          {NAV_ITEMS.map((item) => {
            const active = isActive(item.href);
            return (
              <Link
                key={item.key}
                href={item.href}
                onClick={() => setMobileOpen(false)}
                className={`flex items-center gap-3 px-4 py-3 rounded-lg text-sm font-medium transition ${
                  active
                    ? 'bg-blue-50 text-blue-700'
                    : 'text-gray-600 hover:bg-gray-100 hover:text-gray-900'
                }`}
              >
                {item.icon}
                {t(item.label as any)}
              </Link>
            );
          })}
        </nav>
        <div className="p-4 border-t border-gray-200">
          <button
            onClick={handleLogout}
            className="w-full flex items-center gap-3 px-4 py-3 rounded-lg text-sm font-medium text-red-600 hover:bg-red-50 transition"
          >
            <svg
              xmlns="http://www.w3.org/2000/svg"
              className="h-5 w-5"
              viewBox="0 0 20 20"
              fill="currentColor"
            >
              <path
                fillRule="evenodd"
                d="M5 4a1 1 0 011-1h4a1 1 0 011 1v2a1 1 0 01-1 1H6a1 1 0 01-1-1V4zm0 2a1 1 0 00-1 1v3a1 1 0 001 1h12a1 1 0 001-1V6a1 1 0 00-1-1H5zm0 7a1 1 0 001-1v-3a1 1 0 112 0v3a1 1 0 00-1 1H5zm10-1a1 1 0 100 2h3a1 1 0 100-2H15z"
                clipRule="evenodd"
              />
            </svg>
            {t('logout')}
          </button>
        </div>
      </aside>

      {/* Main content area */}
      <div className="flex-1 relative">
        <div
          className={`fixed inset-0 z-30 bg-black/50 ${mobileOpen ? 'block' : 'hidden'} lg:hidden`}
          onClick={() => setMobileOpen(false)}
          aria-hidden="true"
        />

        <main className="p-4 sm:p-6 lg:p-8">
          <div className="lg:hidden flex items-center gap-2 mb-6">
            <button
              onClick={() => setMobileOpen(true)}
              className="p-2 rounded-lg text-gray-600 hover:bg-gray-100 hover:text-gray-900 transition"
              aria-label={t('myAccount')}
            >
              <svg
                xmlns="http://www.w3.org/2000/svg"
                className="h-6 w-6"
                viewBox="0 0 20 20"
                fill="currentColor"
              >
                <path
                  fillRule="evenodd"
                  d="M3 5a1 1 0 011-1h12a1 1 0 110 2H4a1 1 0 01-1-1zM3 10a1 1 0 011-1h12a1 1 0 110 2H4a1 1 0 01-1-1zM9 15a1 1 0 011-1h6a1 1 0 110 2h-6a1 1 0 01-1-1z"
                  clipRule="evenodd"
                />
              </svg>
            </button>
          </div>

          {children}
        </main>
      </div>

      {/* Mobile sidebar panel */}
      <div
        className={`fixed inset-y-0 left-0 z-40 w-64 bg-white border-r border-gray-200 flex flex-col transform transition-transform duration-300 ${
          mobileOpen ? 'translate-x-0' : '-translate-x-full'
        } lg:hidden`}
      >
        <div className="p-5 border-b border-gray-200 flex items-center justify-between">
          <span className="font-bold text-gray-800">Gadgeto</span>
          <button
            onClick={() => setMobileOpen(false)}
            className="p-1.5 rounded-lg hover:bg-gray-100 text-gray-500"
            aria-label="Закрити меню"
          >
            <svg xmlns="http://www.w3.org/2000/svg" className="h-5 w-5" viewBox="0 0 20 20" fill="currentColor">
              <path fillRule="evenodd" d="M4.293 4.293a1 1 0 011.414 0L10 8.586l4.293-4.293a1 1 0 111.414 1.414L11.414 10l4.293 4.293a1 1 0 01-1.414 1.414L10 11.414l-4.293 4.293a1 1 0 01-1.414-1.414L8.586 10 4.293 5.707a1 1 0 010-1.414z" clipRule="evenodd" />
            </svg>
          </button>
        </div>
        <nav className="flex-1 px-3 space-y-0.5">
          {NAV_ITEMS.map((item) => {
            const active = isActive(item.href);
            return (
              <Link
                key={item.key}
                href={item.href}
                onClick={() => setMobileOpen(false)}
                className={`flex items-center gap-3 px-4 py-3 rounded-lg text-sm font-medium transition ${
                  active
                    ? 'bg-blue-50 text-blue-700'
                    : 'text-gray-600 hover:bg-gray-100 hover:text-gray-900'
                }`}
              >
                {item.icon}
                {t(item.label as any)}
              </Link>
            );
          })}
        </nav>
        <div className="p-4 border-t border-gray-200">
          <button
            onClick={() => { setMobileOpen(false); handleLogout(); }}
            className="w-full flex items-center gap-3 px-4 py-3 rounded-lg text-sm font-medium text-red-600 hover:bg-red-50 transition"
          >
            <svg
              xmlns="http://www.w3.org/2000/svg"
              className="h-5 w-5"
              viewBox="0 0 20 20"
              fill="currentColor"
            >
              <path
                fillRule="evenodd"
                d="M9.293 1.293a1 1 0 011.414 0l4 4a1 1 0 011.414 0l.414.414A1 1 0 0117 9.586V11a1 1 0 01-1 1h-1.414a1 1 0 01-.707-.293l-2-2a1 1 0 01-1.414-1.414L13 8.586V7a1 1 0 011-1h1a1 1 0 011 1v1.414a1 1 0 01.293.707l.414.414a1 1 0 010 1.414l-4 4a1 1 0 01-1.414 0l-.414.414A1 1 0 0110 16.586V18a1 1 0 01-1 1H9a1 1 0 01-1-1v-1.414a1 1 0 01-.293-.707L5.414 13a1 1 0 010-1.414l.414-.414A1 1 0 016 11.586V10a1 1 0 011-1H7a1 1 0 011-1V7a1 1 0 011 1v1.586l.293.293a1 1 0 011.414 1.414l2 2a1 1 0 011.414 0l2-2a1 1 0 011.414-1.414L13 5.414V4a1 1 0 011-1h1a1 1 0 011 1v1.586a1 1 0 01.293.707l.414.414a1 1 0 010 1.414l-4 4a1 1 0 01-1.414 0l-.414-.414A1 1 0 019 9.586V8a1 1 0 011-1h1a1 1 0 011 1z" clipRule="evenodd" />
              </svg>
            {t('logout')}
          </button>
        </div>
      </div>
    </div>
  );
}
