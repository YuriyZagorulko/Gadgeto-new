/** Nova Poshta branch/postomat search on checkout (warehouse delivery). */

/** NP FindByString supports 1+ characters; checkout triggers search from here. */
export const NP_BRANCH_SEARCH_MIN_LENGTH = 1;

export function shouldRunBranchSearch(query: string): boolean {
  return query.trim().length >= NP_BRANCH_SEARCH_MIN_LENGTH;
}

/** Show «not found» only after a real search (non-empty query), not on empty input. */
export function shouldShowBranchNotFound(
  query: string,
  loading: boolean,
  optionCount: number,
): boolean {
  return shouldRunBranchSearch(query) && !loading && optionCount === 0;
}
