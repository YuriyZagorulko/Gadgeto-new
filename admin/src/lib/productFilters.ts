export type ProductListQuery = {
  page: number;
  perPage: number;
  search: string;
  categoryId: string;
  brandId: string;
  supplierId: string;
  status: string;
  stock: string;
  noImage: boolean;
  noPrice: boolean;
  sort: string;
  order: 'asc' | 'desc';
};

export type ProductUrlUpdates = Record<
  string,
  string | number | boolean | null | undefined
>;

/** Convert committed URL state to the admin products API contract. */
export function buildProductListApiParams(query: ProductListQuery) {
  return {
    page: query.page,
    per_page: query.perPage,
    search: query.search || undefined,
    category_id: query.categoryId || undefined,
    brand_id: query.brandId || undefined,
    supplier_id: query.supplierId || undefined,
    status: query.status || undefined,
    stock: query.stock || undefined,
    no_image: query.noImage || undefined,
    no_price: query.noPrice || undefined,
    sort: query.sort || undefined,
    order: query.sort ? query.order : undefined,
  };
}

/** Update one part of the products URL while preserving all other state. */
export function buildProductListPath(
  currentQuery: string,
  updates: ProductUrlUpdates,
  resetPage = false,
): string {
  const next = new URLSearchParams(currentQuery);
  for (const [key, value] of Object.entries(updates)) {
    if (value === undefined || value === null || value === '' || value === false) {
      next.delete(key);
    } else {
      next.set(key, String(value));
    }
  }
  if (resetPage) next.delete('page');

  const query = next.toString();
  return query ? `/products?${query}` : '/products';
}
