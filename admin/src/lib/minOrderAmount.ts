/** Validation for the «Мінімальна сума замовлення» admin setting (UAH string). */

export const MIN_ORDER_AMOUNT_KEY = 'min_order_amount';

/** Non-negative UAH amount with at most two decimal places. */
const UAH_RE = /^\d+(\.\d{1,2})?$/;

/**
 * Validate the raw input for the min order amount setting.
 * Returns a normalized (trimmed) value, or null when the input is invalid
 * (empty / negative / non-numeric / more than two decimal places).
 */
export function validateMinOrderAmountInput(raw: string): string | null {
  const value = (raw ?? '').trim();
  if (!value || !UAH_RE.test(value)) return null;
  return value;
}