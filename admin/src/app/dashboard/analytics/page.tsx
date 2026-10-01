'use client';

import { Suspense } from 'react';
import { PageHeader, LoadingState } from '@/components/ui';
import AnalyticsSection from '@/components/analytics/AnalyticsSection';
import { BackfillPanel } from '@/components/analytics/BackfillPanel';
import { DashboardSubNav } from '@/components/dashboard/DashboardSubNav';

/**
 * «Панель керування → Статистика».
 *
 * The sales-analytics dashboard. It owns everything under it, including
 * «Оновити статистику» (the normal, current order sync) and the SEPARATE
 * «Історичний імпорт замовлений» backfill below the product analytics.
 *
 * `AnalyticsSection` uses `useSearchParams`, so it must sit inside Suspense —
 * without it Next.js fails the build with a missing-suspense error.
 */
export default function DashboardAnalyticsPage() {
  return (
    <div>
      <PageHeader title="Панель керування" />
      <DashboardSubNav />
      <Suspense fallback={<LoadingState label="Завантаження аналітики..." />}>
        <AnalyticsSection />
      </Suspense>

      {/* Historical backfill is deliberately its own action below the
          dashboard, never triggered by «Оновити статистику». */}
      <div className="mt-6">
        <BackfillPanel
          onImported={() => window.dispatchEvent(new Event('gadgeto:analytics-refetch'))}
        />
      </div>
    </div>
  );
}
