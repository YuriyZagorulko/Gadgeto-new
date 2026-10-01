import { redirect } from 'next/navigation';

/**
 * «Панель керування» section root.
 *
 * The section now has two children — «Інформація» and «Статистика» — so
 * `/dashboard` is no longer a page of its own. It redirects to the
 * information subpage, which is exactly what this route used to render, so any
 * bookmark, email link or history entry for `/dashboard` keeps working and
 * lands on the same content it always did.
 */
export default function DashboardIndexPage() {
  redirect('/dashboard/info');
}
