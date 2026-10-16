/** Minimum order amount rules for the checkout (all amounts in kopiykas). */

/** True when the restriction is active and the subtotal is below the minimum. */
export function isBelowMinOrder(subtotalKop: number, minOrderKop: number): boolean {
  return minOrderKop > 0 && subtotalKop < minOrderKop;
}

/** Kopiykas still missing to reach the minimum (0 when not below minimum). */
export function missingToMinOrderKop(subtotalKop: number, minOrderKop: number): number {
  return isBelowMinOrder(subtotalKop, minOrderKop) ? minOrderKop - subtotalKop : 0;
}