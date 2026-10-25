/**
 * Minimal zustand store for catalog loading state.
 *
 * Coordinates the "Завантажуємо товари…" overlay between FiltersSidebar
 * (which initiates navigation on filter change) and the catalog results area
 * (which shows the overlay while the page is re-rendering).
 *
 * Pending is cleared when the server delivers a new results payload (see
 * `contentKey` on `CatalogResultsPanel`), not when the URL alone updates.
 */
import { create } from 'zustand';

export interface CatalogLoadingState {
  pending: boolean;
  /** Monotonic id for in-flight navigations; stale completions must not clear a newer load. */
  navigationSeq: number;
  setPending: (value: boolean) => void;
  startNavigation: () => void;
  /** Clear pending only if it matches the active navigation generation. */
  finishNavigation: (seq: number) => void;
}

/** Single source of truth for catalog results loading. */
export const useCatalogLoadingStore = create<CatalogLoadingState>((set, get) => ({
  pending: false,
  navigationSeq: 0,
  setPending: (value) => {
    if (value) get().startNavigation();
    else set({ pending: false });
  },
  startNavigation: () =>
    set((state) => ({
      pending: true,
      navigationSeq: state.navigationSeq + 1,
    })),
  finishNavigation: (seq) => {
    const { navigationSeq, pending } = get();
    if (pending && seq === navigationSeq) {
      set({ pending: false });
    }
  },
}));
