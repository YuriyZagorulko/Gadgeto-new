export type ProductImageStatus = 'loading' | 'loaded' | 'error';

/** Trim and reject empty/whitespace-only product image URLs. */
export function normalizeProductImageSrc(src?: string | null): string | undefined {
  const value = (src ?? '').trim();
  return value || undefined;
}

export function initialProductImageStatus(src?: string | null): ProductImageStatus {
  return normalizeProductImageSrc(src) ? 'loading' : 'error';
}
