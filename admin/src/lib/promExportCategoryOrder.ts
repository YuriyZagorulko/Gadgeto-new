/**
 * Display helpers for the Prom.ua export category selector.
 *
 * Ordering, counting and search are GLOBAL and therefore performed by the
 * backend in a single aggregation query over the complete product set
 * (`export_selection.list_categories_global`); pagination is applied only
 * after that aggregation.  The client must NOT re-sort or re-count a page:
 * doing so would reintroduce the bug where a category outside the current
 * page can never be seen as the largest one.
 *
 * These helpers only cover what genuinely belongs to the view layer: the
 * sortable-header affordance and the selection toggle.
 */

export type CategorySortDirection = 'asc' | 'desc';
export type CategorySortBy = 'exportable' | 'total';

export const DEFAULT_SORT_DIRECTION: CategorySortDirection = 'desc';
export const DEFAULT_SORT_BY: CategorySortBy = 'exportable';
export const DEFAULT_PAGE_SIZE = 25;

export type CategorySort = { sortBy: CategorySortBy; direction: CategorySortDirection };

/**
 * Both count columns are independently sortable. Clicking the column that is
 * already active flips its direction; clicking the other one activates it,
 * starting from the most useful direction (descending = largest first).
 */
export function nextSort(
  current: CategorySort,
  requested: CategorySortBy,
): CategorySort {
  if (current.sortBy !== requested) {
    return { sortBy: requested, direction: 'desc' };
  }
  return {
    sortBy: requested,
    direction: current.direction === 'desc' ? 'asc' : 'desc',
  };
}

/** Sortable-column label, e.g. "Товарів ↓" / "Всего товарів ↑". */
export function categorySortLabel(
  label: string,
  sort: CategorySort,
  column: CategorySortBy,
): string {
  if (sort.sortBy !== column) return label;
  return `${label} ${sort.direction === 'desc' ? '↓' : '↑'}`;
}

/**
 * Apply a toggle: selecting appends (never twice), deselecting removes.
 * The resulting order is the persisted export order.
 */
export function toggleCategory(selected: number[], id: number): number[] {
  return selected.includes(id)
    ? selected.filter((x) => x !== id)
    : [...selected, id];
}

/** Total pages for the globally paginated category table. */
export function totalPages(totalCategories: number, pageSize: number): number {
  const size = Math.max(1, pageSize);
  return Math.max(1, Math.ceil(Math.max(0, totalCategories) / size));
}
