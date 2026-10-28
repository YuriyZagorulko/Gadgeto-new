/** Batch product image upload helpers (admin product editor). */

export const ACCEPTED_IMAGE_ACCEPT =
  'image/jpeg,image/png,image/webp,image/gif';
export const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
export const DEFAULT_UPLOAD_CONCURRENCY = 3;

export type UploadFileStatus = 'pending' | 'uploading' | 'done' | 'error';

export interface UploadFileItem {
  key: string;
  fileName: string;
  status: UploadFileStatus;
  error?: string;
  result?: { id: number; url: string };
}

export interface UploadedImageRow {
  id: number;
  url: string;
  is_primary: boolean;
}

const ALLOWED_MIME = new Set([
  'image/jpeg',
  'image/png',
  'image/webp',
  'image/gif',
]);

export function validateImageFile(file: Pick<File, 'size' | 'type' | 'name'>): string | null {
  if (file.size > MAX_IMAGE_BYTES) {
    return 'Файл завеликий (макс. 10 MB)';
  }
  if (file.type && !ALLOWED_MIME.has(file.type)) {
    return 'Дозволено лише JPG, PNG, WEBP або GIF';
  }
  return null;
}

export function buildUploadItems(files: File[]): UploadFileItem[] {
  return files.map((file, index) => ({
    key: `${index}-${file.name}-${file.size}-${file.lastModified}`,
    fileName: file.name,
    status: 'pending' as const,
  }));
}

async function uploadOneFile(
  productId: number,
  file: File,
  getToken: () => string,
  uploadPath: (productId: number) => string,
): Promise<{ id: number; url: string }> {
  const t = getToken();
  const fd = new FormData();
  fd.append('file', file);
  const res = await fetch(uploadPath(productId), {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + t },
    body: fd,
  });
  if (!res.ok) {
    let detail = 'Помилка завантаження';
    try {
      const body = await res.json();
      if (typeof body?.detail === 'string') detail = body.detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  const data = (await res.json()) as { id: number; url: string };
  if (!data?.id || !data?.url) {
    throw new Error('Некоректна відповідь сервера');
  }
  return { id: data.id, url: data.url };
}

/** Run async tasks with a concurrency limit; results preserve input order. */
export async function runWithConcurrency<T>(
  items: T[],
  limit: number,
  worker: (item: T, index: number) => Promise<void>,
): Promise<void> {
  if (items.length === 0) return;
  const cap = Math.max(1, Math.min(limit, items.length));
  let next = 0;
  const runners = Array.from({ length: cap }, async () => {
    while (next < items.length) {
      const i = next;
      next += 1;
      await worker(items[i], i);
    }
  });
  await Promise.all(runners);
}

export interface BatchUploadParams {
  files: File[];
  productId: number;
  existingHasPrimary: boolean;
  getToken: () => string;
  uploadPath?: (productId: number) => string;
  concurrency?: number;
  onItemsChange?: (items: UploadFileItem[]) => void;
}

/**
 * Upload many files via the existing single-file endpoint.
 * Primary flag: first successful file in selection order becomes primary
 * only when the product had no primary before upload (matches backend rule).
 */
export async function uploadProductImagesBatch(
  params: BatchUploadParams,
): Promise<{ items: UploadFileItem[]; newImages: UploadedImageRow[] }> {
  const {
    files,
    productId,
    existingHasPrimary,
    getToken,
    uploadPath = (id) => '/api/products/' + id + '/images/upload',
    concurrency = DEFAULT_UPLOAD_CONCURRENCY,
    onItemsChange,
  } = params;

  const items = buildUploadItems(files);
  const fileByKey = new Map(items.map((it, i) => [it.key, files[i]]));
  const emit = () => onItemsChange?.(items.map((x) => ({ ...x })));

  emit();

  const validIndices: number[] = [];
  files.forEach((file, index) => {
    const err = validateImageFile(file);
    if (err) {
      items[index].status = 'error';
      items[index].error = err;
    } else {
      validIndices.push(index);
    }
  });
  emit();

  await runWithConcurrency(validIndices, concurrency, async (fileIndex) => {
    const item = items[fileIndex];
    const file = fileByKey.get(item.key)!;
    item.status = 'uploading';
    item.error = undefined;
    emit();
    try {
      const result = await uploadOneFile(productId, file, getToken, uploadPath);
      item.status = 'done';
      item.result = result;
    } catch (e) {
      item.status = 'error';
      item.error = e instanceof Error ? e.message : 'Помилка завантаження';
    }
    emit();
  });

  const newImages: UploadedImageRow[] = [];
  let hasPrimary = existingHasPrimary;
  for (let i = 0; i < items.length; i += 1) {
    const row = items[i];
    if (row.status !== 'done' || !row.result) continue;
    const isPrimary = !hasPrimary;
    if (isPrimary) hasPrimary = true;
    newImages.push({
      id: row.result.id,
      url: row.result.url,
      is_primary: isPrimary,
    });
  }

  return { items, newImages };
}
