'use client';

import { useState, useRef } from 'react';
import {
  ACCEPTED_IMAGE_ACCEPT,
  uploadProductImagesBatch,
  type UploadFileItem,
} from '@/lib/productImageUpload';

export interface EditorImage {
  id?: number;
  url: string;
  is_primary?: boolean;
  sort_order?: number;
  is_supplier_image?: boolean;
  is_suppressed?: boolean;
}

export default function ImageManager({
  images,
  onChange,
  productId,
}: {
  images: EditorImage[];
  onChange: (next: EditorImage[]) => void;
  productId?: number;
}) {
  const [url, setUrl] = useState('');
  const [dragIdx, setDragIdx] = useState<number | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadItems, setUploadItems] = useState<UploadFileItem[]>([]);
  const fileRef = useRef<HTMLInputElement>(null);

  const activeImages = images.filter((img) => !img.is_suppressed);
  const suppressedImages = images.filter((img) => img.is_suppressed);

  const addUrl = () => {
    const u = url.trim();
    if (!u) return;
    const hasPrimary = images.some((im) => im.is_primary && !im.is_suppressed);
    onChange([...images, { url: u, is_primary: !hasPrimary }]);
    setUrl('');
  };

  const upload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const fileList = e.target.files;
    if (!fileList?.length || !productId) return;
    const files = Array.from(fileList);
    setUploading(true);
    setUploadItems([]);
    try {
      const existingHasPrimary = images.some(
        (im) => im.is_primary && !im.is_suppressed,
      );
      const { newImages } = await uploadProductImagesBatch({
        files,
        productId,
        existingHasPrimary,
        getToken: () =>
          localStorage.getItem('admin_token') ||
          localStorage.getItem('auth_token') ||
          '',
        onItemsChange: setUploadItems,
      });
      if (newImages.length > 0) {
        onChange([
          ...images,
          ...newImages.map((row) => ({
            id: row.id,
            url: row.url,
            is_primary: row.is_primary,
          })),
        ]);
      }
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  const remove = (i: number) => {
    const next = activeImages.filter((_, idx) => idx !== i);
    if (activeImages[i]?.is_primary && next.length > 0) next[0] = { ...next[0], is_primary: true };
    onChange([...next, ...suppressedImages]);
  };

  const hide = (i: number) => {
    const img = activeImages[i];
    const suppressed = { ...img, is_suppressed: true, is_primary: false };
    const nextActive = activeImages.filter((_, idx) => idx !== i);
    if (img?.is_primary && nextActive.length > 0) nextActive[0] = { ...nextActive[0], is_primary: true };
    onChange([...nextActive, ...suppressedImages, suppressed]);
  };

  const restore = (i: number) => {
    const img = suppressedImages[i];
    const restored = { ...img, is_suppressed: false };
    const nextSuppressed = suppressedImages.filter((_, idx) => idx !== i);
    onChange([...activeImages, restored, ...nextSuppressed]);
  };

  const makePrimary = (i: number) => {
    onChange(images.map((im, idx) => ({ ...im, is_primary: idx === i && !im.is_suppressed })));
  };

  const moveTo = (from: number, to: number) => {
    if (to < 0 || to >= activeImages.length || from === to) return;
    const next = [...activeImages];
    const [item] = next.splice(from, 1);
    next.splice(to, 0, item);
    const merged = [...next, ...suppressedImages];
    onChange(merged);
    persistOrder(merged);
  };

  const persistOrder = async (next: EditorImage[]) => {
    if (!productId) return;
    const ids = next
      .filter((im) => typeof im.id === 'number')
      .map((im) => im.id as number);
    if (ids.length < 2) return;
    try {
      const t = localStorage.getItem('admin_token') || localStorage.getItem('auth_token') || '';
      await fetch('/api/products/' + productId + '/images/order', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + t },
        body: JSON.stringify({ image_ids: ids }),
      });
    } catch { /* порядок залишиться і збережеться кнопкою Зберегти */ }
  };

  const uploadDone = uploadItems.filter((u) => u.status === 'done').length;
  const uploadFailed = uploadItems.filter((u) => u.status === 'error').length;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        <input
          ref={fileRef}
          type="file"
          accept={ACCEPTED_IMAGE_ACCEPT}
          multiple
          onChange={upload}
          className="hidden"
        />
        <button
          type="button"
          onClick={() => fileRef.current?.click()}
          disabled={uploading || !productId}
          className="rounded bg-green-700 px-3 py-1.5 text-sm font-medium text-white hover:bg-green-600 disabled:opacity-50"
        >
          {uploading
            ? `Завантаження… (${uploadDone}/${uploadItems.length || '…'})`
            : "Завантажити з комп'ютера"}
        </button>
        <input
          type="url"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && (e.preventDefault(), addUrl())}
          placeholder="https://… URL зображення"
          className="flex-1 min-w-[12rem] rounded border px-2 py-1.5 text-sm text-white placeholder-gray-500"
        />
        <button
          type="button"
          onClick={addUrl}
          className="rounded bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700"
        >
          Додати URL
        </button>
      </div>

      {uploadItems.length > 0 && (
        <ul className="max-h-40 space-y-1 overflow-y-auto rounded border border-gray-700 bg-gray-900/50 p-2 text-xs">
          {uploadItems.map((item) => (
            <li key={item.key} className="flex items-center justify-between gap-2 text-gray-300">
              <span className="truncate" title={item.fileName}>
                {item.fileName}
              </span>
              <span className="shrink-0">
                {item.status === 'pending' && 'очікує'}
                {item.status === 'uploading' && 'завантажується…'}
                {item.status === 'done' && <span className="text-green-400">готово</span>}
                {item.status === 'error' && (
                  <span className="text-red-400" title={item.error}>
                    помилка
                  </span>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
      {!uploading && uploadItems.length > 0 && (uploadDone > 0 || uploadFailed > 0) && (
        <p className="text-xs text-gray-400">
          {uploadDone > 0 && `Успішно: ${uploadDone}. `}
          {uploadFailed > 0 && `Помилок: ${uploadFailed}.`}
        </p>
      )}

      {activeImages.length === 0 && suppressedImages.length === 0 ? (
        <p className="text-sm text-gray-500">Зображень немає. Завантажте файл або додайте за URL.</p>
      ) : (
        <>
          {activeImages.length > 0 && (
            <div>
              <p className="mb-2 text-sm font-medium text-gray-300">Активні зображення</p>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-5">
                {activeImages.map((img, i) => (
                  <div
                    key={img.id ?? `${img.url}-${i}`}
                    draggable
                    onDragStart={() => setDragIdx(i)}
                    onDragOver={(e) => e.preventDefault()}
                    onDrop={() => {
                      if (dragIdx !== null) moveTo(dragIdx, i);
                      setDragIdx(null);
                    }}
                    className={`group relative overflow-hidden rounded border-2 bg-gray-800 ${img.is_primary ? 'border-blue-500' : 'border-transparent'}`}
                  >
                    <img src={img.url} alt="" className="aspect-square w-full object-cover" loading="lazy" />
                    <div className="absolute inset-x-0 bottom-0 flex items-center justify-between bg-black/70 px-1 py-0.5 opacity-0 transition group-hover:opacity-100">
                      <div className="flex gap-1">
                        <button
                          type="button"
                          onClick={() => moveTo(i, i - 1)}
                          disabled={i === 0}
                          className="inline-flex items-center justify-center w-10 h-10 text-3xl leading-none text-white disabled:opacity-30"
                        >
                          {'<'}
                        </button>
                        <button
                          type="button"
                          onClick={() => moveTo(i, i + 1)}
                          disabled={i === activeImages.length - 1}
                          className="px-1 text-3xl text-white disabled:opacity-30"
                        >
                          {'>'}
                        </button>
                      </div>
                      <div className="flex gap-1">
                        {!img.is_primary && (
                          <button
                            type="button"
                            onClick={() => makePrimary(i)}
                            className="px-1 text-3xl text-yellow-300"
                            title="Головне"
                          >
                            ★
                          </button>
                        )}
                        {img.is_supplier_image ? (
                          <button
                            type="button"
                            onClick={() => hide(i)}
                            className="px-1 text-lg text-orange-400"
                            title="Приховати (постачальник)"
                          >
                            🙈
                          </button>
                        ) : (
                          <button
                            type="button"
                            onClick={() => remove(i)}
                            className="px-1 text-3xl text-red-400"
                            title="Видалити"
                          >
                            ✕
                          </button>
                        )}
                      </div>
                    </div>
                    {img.is_primary && (
                      <span className="absolute left-1 top-1 rounded bg-blue-600 px-1 text-[10px] font-semibold text-white">
                        Головне
                      </span>
                    )}
                    <span
                      className="absolute left-1 bottom-1 rounded bg-black/70 px-1 text-[10px] font-semibold text-white"
                      title={img.is_supplier_image ? 'Джерело: постачальник' : 'Джерело: моє зображення'}
                    >
                      #{i + 1}
                    </span>
                    <span
                      className={`absolute right-1 top-1 rounded px-1 text-[10px] font-semibold text-white ${img.is_supplier_image ? 'bg-slate-600' : 'bg-emerald-700'}`}
                    >
                      {img.is_supplier_image ? 'Постачальник' : 'Моє'}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {suppressedImages.length > 0 && (
            <div className="mt-4 rounded border border-dashed border-yellow-600/40 bg-yellow-900/20 p-3">
              <p className="mb-2 text-sm font-medium text-yellow-400">Приховані адміністратором</p>
              <p className="mb-2 text-xs text-yellow-500/70">
                Ці зображення є у постачальника, але приховані. Вони не показуються покупцям.
              </p>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-5">
                {suppressedImages.map((img, i) => (
                  <div
                    key={img.id ?? `${img.url}-${i}`}
                    className="relative overflow-hidden rounded border-2 border-yellow-600/40 bg-gray-800 opacity-60"
                  >
                    <img src={img.url} alt="" className="aspect-square w-full object-cover" loading="lazy" />
                    <div className="absolute inset-x-0 bottom-0 flex items-center justify-center bg-black/70 px-1 py-0.5">
                      <button
                        type="button"
                        onClick={() => restore(i)}
                        className="rounded bg-yellow-600 px-2 py-0.5 text-xs font-medium text-white hover:bg-yellow-500"
                        title="Відновити"
                      >
                        Відновити
                      </button>
                    </div>
                    <span className="absolute left-1 top-1 rounded bg-yellow-600/80 px-1 text-[10px] font-semibold text-white">
                      Приховано
                    </span>
                    <span
                      className={`absolute right-1 top-1 rounded px-1 text-[10px] font-semibold text-white ${img.is_supplier_image ? 'bg-slate-600' : 'bg-emerald-700'}`}
                    >
                      {img.is_supplier_image ? 'Постачальник' : 'Моє'}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </>
      )}
      <p className="text-xs text-gray-500">
        Можна обрати кілька файлів одразу (Ctrl/Shift). Перетягніть, щоб змінити порядок (# показує позицію на
        картці) — новий порядок зберігається одразу. ★ — головне зображення. Зображення постачальника (бейдж
        «Постачальник») можна приховати 🙈 або теж перемістити, ручні («Моє») — перемістити ✕ видалити. Приховані не
        показуються покупцям і лишаються прихованими після імпорту.
      </p>
    </div>
  );
}
