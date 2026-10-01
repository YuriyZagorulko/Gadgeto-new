'use client';

import { PageHeader } from '@/components/ui';
import { DashboardInfo } from '@/components/dashboard/DashboardInfo';
import { DashboardSubNav } from '@/components/dashboard/DashboardSubNav';

/**
 * «Панель керування → Інформація».
 *
 * Hosts the ORIGINAL admin dashboard, moved here unchanged. The analytics
 * dashboard lives on the sibling route `/dashboard/analytics` and is
 * deliberately NOT rendered here.
 */
export default function DashboardInfoPage() {
  return (
    <div>
      <PageHeader title="Панель керування" />
      <DashboardSubNav />
      <DashboardInfo />
    </div>
  );
}
