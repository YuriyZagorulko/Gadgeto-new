/**
 * Global top-of-viewport navigation progress (route changes only, not API calls).
 */
import {create} from 'zustand';

const SAFETY_TIMEOUT_MS = 30_000;

export interface NavigationProgressState {
  active: boolean;
  navigationSeq: number;
  start: () => void;
  /** End the in-flight navigation if it matches `seq` (or any if seq omitted). */
  finish: (seq?: number) => void;
}

let safetyTimer: ReturnType<typeof setTimeout> | null = null;

function clearSafetyTimer() {
  if (safetyTimer !== null) {
    clearTimeout(safetyTimer);
    safetyTimer = null;
  }
}

function armSafetyTimer(finish: (seq?: number) => void) {
  clearSafetyTimer();
  safetyTimer = setTimeout(() => finish(), SAFETY_TIMEOUT_MS);
}

export const useNavigationProgressStore = create<NavigationProgressState>((set, get) => ({
  active: false,
  navigationSeq: 0,
  start: () => {
    const seq = get().navigationSeq + 1;
    set({active: true, navigationSeq: seq});
    armSafetyTimer(() => get().finish());
  },
  finish: (seq) => {
    const {active, navigationSeq} = get();
    if (!active) return;
    if (seq !== undefined && seq !== navigationSeq) return;
    clearSafetyTimer();
    set({active: false});
  },
}));

export function startNavigationProgress(): void {
  useNavigationProgressStore.getState().start();
}

export function finishNavigationProgress(seq?: number): void {
  useNavigationProgressStore.getState().finish(seq);
}
